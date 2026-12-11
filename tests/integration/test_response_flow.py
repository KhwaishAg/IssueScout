"""When the bot replies, when it stays silent, and that it replies once (P3.8)."""

from collections.abc import Mapping
from typing import Any

import pytest

from issuescout.storage.mongo import RepoStatus
from issuescout.workers.jobs import Job, JobType
from issuescout.workers.repositories import index_full
from issuescout.workers.respond import KIND, comment_command, issue_respond
from issuescout.workers.runner import Postpone
from tests.integration.app_fixtures import World, world

__all__ = ["world"]
pytestmark = pytest.mark.integration

REPO, NAME = 101, "owner/name"
BODY = "The compute_backoff function ignores max_delay and the retry waits for ever."
FILES = {
    "retry.py": "def compute_backoff(attempt, max_delay):\n    return 2 ** attempt\n",
    "session.py": "def send_request(url):\n    return url\n",
}


@pytest.fixture
def ready(world: World) -> World:
    """An indexed repository, with thresholds that make the fake models confident."""
    world.create_repository(NAME, FILES)
    index_full(world.services, world.job(JobType.INDEX_FULL, REPO, repo=NAME))
    configure(world, conf_high=0.5, conf_medium=0.1, dry_run=False)
    return world


def configure(world: World, **changes: Any) -> None:
    settings = world.services.settings.model_copy(update=changes)
    world.services.settings = settings
    world.services.github.settings = settings


def issue(world: World, number: int = 3, **changes: Any) -> Job:
    payload: dict[str, Any] = {
        "repo": NAME,
        "issue_number": number,
        "title": "compute_backoff ignores max_delay",
        "body": BODY,
        "labels": [],
        "author_type": "User",
        "reason": "opened",
        **changes,
    }
    return world.job(JobType.ISSUE_RESPOND, REPO, **payload)


def locate_command(world: World, number: int = 3) -> Job:
    return issue(world, number, comment="/issuescout locate", commenter="someone")


def response(world: World, number: int = 3) -> Mapping[str, Any]:
    stored = world.services.store.response(REPO, number, KIND)
    assert stored is not None
    return stored


def test_an_issue_gets_one_comment_naming_the_file(ready: World) -> None:
    issue_respond(ready.services, issue(ready))
    (comment,) = ready.github.comments.values()
    assert comment["issue"] == 3
    assert "retry.py" in comment["body"]
    saved = response(ready)
    assert (saved["status"], saved["abstained"]) == ("posted", False)
    assert saved["ranked_files"][0]["path"] == "retry.py"
    assert saved["latency_ms"]["retrieval"] >= 0


def test_tc12_low_confidence_posts_nothing_and_records_an_abstention(ready: World) -> None:
    configure(ready, conf_high=100.0, conf_medium=99.0)  # nothing is confident enough
    issue_respond(ready.services, issue(ready))
    assert ready.github.comments == {}
    saved = response(ready)
    assert (saved["status"], saved["abstained"], saved["confidence"]) == ("abstained", True, "low")


def test_tc16_the_same_issue_processed_twice_gets_exactly_one_comment(ready: World) -> None:
    issue_respond(ready.services, issue(ready))
    issue_respond(ready.services, issue(ready))
    assert len(ready.github.comments) == 1


def test_tc16_a_crash_after_posting_does_not_cause_a_second_comment(ready: World) -> None:
    issue_respond(ready.services, issue(ready))
    # As if the worker died before it could store the comment's ID.
    ready.services.store.db["responses"].update_one(
        {"repo_id": REPO, "issue_number": 3}, {"$set": {"comment_id": None, "status": None}}
    )
    issue_respond(ready.services, issue(ready))
    assert len(ready.github.comments) == 1
    assert response(ready)["comment_id"] in ready.github.comments


def test_tc23_locate_works_with_automatic_comments_off_and_edits_on_rerun(ready: World) -> None:
    ready.services.store.db["repositories"].update_one(
        {"_id": REPO}, {"$set": {"config": {"auto_comment": False}}}
    )
    issue_respond(ready.services, issue(ready))
    assert ready.github.comments == {}
    assert response(ready)["reason"] == "auto_comment_off"

    comment_command(ready.services, locate_command(ready))
    (comment_id,) = ready.github.comments
    ready.github.comments[comment_id]["body"] += "\nstale text"
    comment_command(ready.services, locate_command(ready))
    assert list(ready.github.comments) == [comment_id]  # edited, not posted again
    assert "stale text" not in ready.github.comments[comment_id]["body"]
    assert response(ready)["locate_runs"] == 2


def test_locate_is_limited_per_issue(ready: World) -> None:
    for _ in range(5):
        comment_command(ready.services, locate_command(ready))
    assert response(ready)["locate_runs"] == 3


@pytest.mark.parametrize(
    ("changes", "config", "reason"),
    [
        ({"body": "broken"}, {}, "body_too_short"),
        ({"author_type": "Bot"}, {}, "bot_author"),
        ({"labels": ["Question"]}, {"exclude_labels": ["question"]}, "excluded_label"),
        ({}, {"enabled": False}, "paused"),
    ],
)
def test_the_gates_keep_the_bot_silent_and_say_why(
    ready: World, changes: dict[str, Any], config: dict[str, Any], reason: str
) -> None:
    ready.services.store.db["repositories"].update_one({"_id": REPO}, {"$set": {"config": config}})
    issue_respond(ready.services, issue(ready, **changes))
    assert ready.github.comments == {}
    assert (response(ready)["status"], response(ready)["reason"]) == ("skipped", reason)


def test_the_daily_cap_stops_further_comments(ready: World) -> None:
    configure(ready, max_comments_per_repo_per_day=1)
    issue_respond(ready.services, issue(ready, number=1))
    issue_respond(ready.services, issue(ready, number=2))
    assert len(ready.github.comments) == 1
    assert response(ready, 2)["reason"] == "daily_cap"


def test_dry_run_decides_everything_but_posts_nothing(ready: World) -> None:
    configure(ready, dry_run=True)
    issue_respond(ready.services, issue(ready))
    assert ready.github.comments == {}
    saved = response(ready)
    assert saved["status"] == "dry_run"
    assert "retry.py" in saved["body"]


def test_an_edit_gets_a_second_chance_only_after_silence(ready: World) -> None:
    issue_respond(ready.services, issue(ready, body="broken"))
    issue_respond(ready.services, issue(ready, reason="edited"))
    assert len(ready.github.comments) == 1
    issue_respond(ready.services, issue(ready, number=4, reason="edited"))  # never seen
    assert len(ready.github.comments) == 1


def test_an_issue_opened_during_the_first_index_waits(ready: World) -> None:
    ready.services.store.set_repository_status(REPO, RepoStatus.INDEXING)
    with pytest.raises(Postpone):
        issue_respond(ready.services, issue(ready))
