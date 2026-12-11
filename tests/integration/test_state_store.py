"""The state store against a real MongoDB (P3.1)."""

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from pymongo.errors import DuplicateKeyError, PyMongoError

from issuescout.settings import Settings
from issuescout.storage.mongo import (
    COLLECTIONS,
    DELIVERIES,
    FEEDBACK,
    JOBS,
    RESPONSES,
    JobStatus,
    RepoStatus,
    StateStore,
    make_database,
)

pytestmark = pytest.mark.integration

REPO, OTHER_REPO, INSTALLATION = 101, 202, 7


@pytest.fixture
def store() -> Iterator[StateStore]:
    """A throwaway database with the real indexes."""
    settings = Settings(_env_file=None, mongodb_database=f"test_{uuid.uuid4().hex[:12]}")
    db = make_database(settings)
    try:
        db.client.admin.command("ping")
    except PyMongoError as exc:
        message = f"MongoDB not reachable at {settings.mongodb_uri}: {type(exc).__name__}"
        if os.environ.get("CI"):
            pytest.fail(message)
        pytest.skip(message)
    state = StateStore(db, settings)
    state.ensure_schema()
    yield state
    db.client.drop_database(db.name)
    db.client.close()


def test_the_same_delivery_id_cannot_be_inserted_twice(store: StateStore) -> None:
    assert store.record_delivery("guid-1", "issues") is True
    assert store.record_delivery("guid-1", "issues") is False
    # The database refuses it, not only our wrapper.
    with pytest.raises(DuplicateKeyError):
        store.db[DELIVERIES].insert_one({"_id": "guid-1"})
    assert store.db[DELIVERIES].count_documents({}) == 1


def test_a_forgotten_delivery_can_be_received_again(store: StateStore) -> None:
    store.record_delivery("guid-1", "issues")
    store.forget_delivery("guid-1")
    assert store.record_delivery("guid-1", "issues") is True


def test_the_collections_and_indexes_of_the_specification_exist(store: StateStore) -> None:
    assert set(store.db.list_collection_names()) == set(COLLECTIONS)

    def indexes(name: str) -> dict[tuple[str, ...], dict[str, object]]:
        return {
            tuple(field for field, _ in info["key"]): info
            for info in store.db[name].index_information().values()
        }

    assert indexes(DELIVERIES)[("received_at",)]["expireAfterSeconds"] == 7 * 86400
    assert indexes(JOBS)[("finished_at",)]["expireAfterSeconds"] == 30 * 86400
    assert ("repo_id", "status") in indexes(JOBS)
    assert indexes(RESPONSES)[("repo_id", "issue_number", "kind")]["unique"] is True
    assert ("response_id",) in indexes(FEEDBACK)
    assert ("installation_id",) in indexes("repositories")
    assert ("dataset", "config_hash") in indexes("eval_runs")
    store.ensure_schema()  # a second start must not fail


def test_one_response_per_issue_and_kind(store: StateStore) -> None:
    assert store.claim_response(REPO, 5, "localisation") is True
    assert store.claim_response(REPO, 5, "localisation") is False
    assert store.claim_response(REPO, 5, "answer") is True
    assert store.claim_response(OTHER_REPO, 5, "localisation") is True


def test_the_comment_count_ignores_silent_and_old_responses(store: StateStore) -> None:
    store.claim_response(REPO, 1, "localisation")
    store.save_response(REPO, 1, "localisation", {"comment_id": 900, "confidence": "high"})
    store.claim_response(REPO, 2, "localisation")  # stayed silent: no comment
    hour_ago = datetime.now(UTC) - timedelta(hours=1)
    assert store.comments_since(REPO, hour_ago) == 1
    assert store.comments_since(REPO, datetime.now(UTC) + timedelta(hours=1)) == 0
    saved = store.response(REPO, 1, "localisation")
    assert saved is not None
    assert saved["confidence"] == "high"


def test_a_repository_becomes_ready_only_when_its_index_is_activated(store: StateStore) -> None:
    store.save_repository(REPO, INSTALLATION, "owner/name", "main")
    added = store.repository(REPO)
    assert added is not None
    assert (added["status"], added["active_index_version"]) == (RepoStatus.PENDING, None)

    store.set_repository_status(REPO, RepoStatus.INDEXING)
    store.activate_index(REPO, 1, "abc123", {"files": 3, "chunks": 12})
    # A later event that only renames the repository must not reset the index.
    store.save_repository(REPO, INSTALLATION, "owner/renamed", "main")
    ready = store.repository(REPO)
    assert ready is not None
    assert ready["status"] == RepoStatus.READY
    assert ready["active_index_version"] == 1
    assert ready["full_name"] == "owner/renamed"


def test_a_job_counts_its_attempts_and_records_its_end(store: StateStore) -> None:
    assert store.create_job("job-1", "index", REPO, trace_id="guid-1") is True
    assert store.create_job("job-1", "index", REPO, trace_id="guid-1") is False
    assert store.start_job("job-1") == 1
    store.finish_job("job-1", error="boom")
    assert store.start_job("job-1") == 2
    running = store.job("job-1")
    assert running is not None
    assert running["finished_at"] is None  # a retried job must not expire while running
    store.finish_job("job-1")
    done = store.job("job-1")
    assert done is not None
    assert done["status"] == JobStatus.SUCCEEDED
    assert done["finished_at"].tzinfo is not None


def test_uninstalling_deletes_that_installation_and_nothing_else(store: StateStore) -> None:
    store.save_installation(INSTALLATION, "someone", "User")
    store.save_installation(8, "another", "Organization")
    store.save_repository(REPO, INSTALLATION, "someone/a", "main")
    store.save_repository(OTHER_REPO, 8, "another/b", "main")
    for repo in (REPO, OTHER_REPO):
        store.create_job(f"job-{repo}", "index", repo, trace_id="t")
        store.claim_response(repo, 1, "localisation")
        response = store.response(repo, 1, "localisation")
        assert response is not None
        store.db[FEEDBACK].insert_one({"response_id": response["_id"], "value": 1})

    store.delete_installation(INSTALLATION)

    assert store.installation(INSTALLATION) is None
    assert store.repository(REPO) is None
    assert store.repository(OTHER_REPO) is not None
    for name in (JOBS, RESPONSES, FEEDBACK):
        assert store.db[name].count_documents({}) == 1, name
