"""Installing, re-indexing and uninstalling (P3.5; TC-17, TC-24)."""

import pytest

from issuescout.storage.mongo import RepoStatus
from issuescout.storage.qdrant import count_points, search_code
from issuescout.workers.jobs import JobType
from issuescout.workers.repositories import data_delete, index_full, index_sync, mirror_path
from tests.fakes import FakeEncoder
from tests.integration.app_fixtures import World, world
from tests.integration.git_helpers import git

__all__ = ["world"]
pytestmark = pytest.mark.integration

REPO, OTHER = 101, 202
FILES = {
    "retry.py": "def compute_backoff(attempt):\n    return 2 ** attempt\n",
    "session.py": "def send_request(url):\n    return url\n\n\ndef close():\n    pass\n",
    "config.py": "TIMEOUT = 30\n",
    "uv.lock": "ignored\n",
}


def install(world: World, repo_id: int, full_name: str, installation_id: int = 7) -> None:
    world.create_repository(full_name, FILES)
    index_full(
        world.services,
        world.job(
            JobType.INDEX_FULL,
            repo_id,
            installation_id,
            repo=full_name,
            account="owner",
            account_type="User",
        ),
    )


def reindex(world: World, repo_id: int, full_name: str) -> None:
    index_full(world.services, world.job(JobType.INDEX_FULL, repo_id, repo=full_name))


def points(world: World, repo_id: int, version: int | None = None) -> int:
    return count_points(
        world.services.qdrant,
        repo_id=repo_id,
        index_version=version,
        collection=world.services.settings.qdrant_collection,
    )


def found_paths(world: World, repo_id: int, version: int) -> set[str]:
    vector = FakeEncoder().encode(["anything"])[0].tolist()  # not the one made to fail
    hits = search_code(
        world.services.qdrant,
        repo_id=repo_id,
        index_version=version,
        dense=vector,
        collection=world.services.settings.qdrant_collection,
    )
    return {h.path for h in hits}


def test_installing_indexes_the_repository_and_marks_it_ready(world: World) -> None:
    install(world, REPO, "owner/name")
    record = world.services.store.repository(REPO)
    assert record is not None
    assert (record["status"], record["active_index_version"]) == (RepoStatus.READY, 1)
    assert record["counts"]["files"] == 3  # the lock file is skipped
    assert points(world, REPO, 1) == record["counts"]["chunks"] > 0
    assert found_paths(world, REPO, 1) == {"retry.py", "session.py", "config.py"}
    assert world.services.store.installation(7) is not None


def test_tc24_a_failed_reindex_leaves_the_previous_index_in_use(world: World) -> None:
    install(world, REPO, "owner/name")
    before = points(world, REPO, 1)
    world.push(
        "owner/name",
        {
            "new_a.py": "def first_new():\n    return 1\n",
            "new_b.py": "def second_new():\n    return 2\n",
            "new_c.py": "def third_new():\n    return 3\n",
        },
    )
    world.encoder.fail_after = len(world.encoder.encoded) + 1  # dies after one new chunk
    with pytest.raises(RuntimeError):
        reindex(world, REPO, "owner/name")

    record = world.services.store.repository(REPO)
    assert record is not None
    assert (record["status"], record["active_index_version"]) == (RepoStatus.READY, 1)
    assert points(world, REPO, 1) == before
    assert found_paths(world, REPO, 1) == {"retry.py", "session.py", "config.py"}
    written_before_crash = points(world, REPO, 2)
    assert written_before_crash > 0  # a half-built version exists but is not searched

    world.encoder.fail_after = None
    encoded = len(world.encoder.encoded)
    reindex(world, REPO, "owner/name")  # resumes
    record = world.services.store.repository(REPO)
    assert record is not None
    assert record["active_index_version"] == 2
    assert "new_c.py" in found_paths(world, REPO, 2)
    # Unchanged and already written chunks come from the cache: only new ones are encoded.
    assert len(world.encoder.encoded) - encoded < points(world, REPO, 2)


def test_a_repository_over_the_limit_is_marked_failed_with_the_reason(world: World) -> None:
    world.services.settings = world.services.settings.model_copy(update={"max_repo_files": 2})
    install(world, REPO, "owner/name")  # does not raise: retrying could not help
    record = world.services.store.repository(REPO)
    assert record is not None
    assert record["status"] == RepoStatus.FAILED
    assert "limit is 2" in record["last_error"]


def test_tc17_uninstalling_deletes_points_records_and_the_mirror(world: World) -> None:
    install(world, REPO, "owner/name")
    install(world, OTHER, "another/repo", installation_id=8)
    assert mirror_path(world.services, REPO).exists()

    data_delete(world.services, world.job(JobType.DATA_DELETE, 0, scope="installation"))

    assert points(world, REPO) == 0
    assert world.services.store.repository(REPO) is None
    assert world.services.store.installation(7) is None
    assert not mirror_path(world.services, REPO).exists()
    # The other installation is untouched.
    assert points(world, OTHER) > 0
    assert world.services.store.repository(OTHER) is not None
    assert mirror_path(world.services, OTHER).exists()


def test_removing_one_repository_keeps_the_installation(world: World) -> None:
    install(world, REPO, "owner/name")
    data_delete(world.services, world.job(JobType.DATA_DELETE, REPO, scope="repository"))
    assert points(world, REPO) == 0
    assert world.services.store.repository(REPO) is None
    assert world.services.store.installation(7) is not None


def test_an_empty_repository_is_indexed_once_code_is_pushed(world: World) -> None:
    origin = world.origin("owner/name")
    origin.mkdir(parents=True)
    git(origin, "init", "-q", "-b", "main")
    reindex(world, REPO, "owner/name")  # does not raise: retrying could not help
    record = world.services.store.repository(REPO)
    assert record is not None
    assert record["status"] == RepoStatus.FAILED
    assert "no commits" in record["last_error"]

    world.push("owner/name", FILES)
    index_sync(world.services, world.job(JobType.INDEX_SYNC, REPO, repo="owner/name"))
    (full,) = world.scheduled
    index_full(world.services, full)
    record = world.services.store.repository(REPO)
    assert record is not None
    assert record["status"] == RepoStatus.READY
