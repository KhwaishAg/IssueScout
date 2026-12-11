"""Past issues and the files that fixed them (P3.7)."""

import pytest

from issuescout.storage.qdrant import IssueHit, issues_collection, search_issues
from issuescout.workers.history import history_add
from issuescout.workers.jobs import JobType
from issuescout.workers.repositories import data_delete, index_full
from tests.fakes import FakeEncoder
from tests.graphql import issue_node, issue_page, one_issue
from tests.integration.app_fixtures import World, world

__all__ = ["world"]
pytestmark = pytest.mark.integration

REPO, NAME = 101, "owner/name"
BODY = "The retry delay keeps growing past the configured maximum value."


@pytest.fixture
def installed(world: World) -> World:
    world.create_repository(NAME, {"retry.py": "def backoff():\n    return 1\n"})
    index_full(world.services, world.job(JobType.INDEX_FULL, REPO, repo=NAME))
    return world


def stored(world: World, repo_id: int = REPO, exclude: int = 0) -> dict[int, IssueHit]:
    hits = search_issues(
        world.services.qdrant,
        repo_id=repo_id,
        dense=FakeEncoder().encode(["x"])[0].tolist(),
        limit=50,
        exclude_number=exclude,
        collection=issues_collection(world.services.settings.qdrant_collection),
    )
    return {h.number: h for h in hits}


def test_installing_asks_for_the_history(installed: World) -> None:
    assert [(j.type, j.payload["all"]) for j in installed.scheduled] == [
        (JobType.HISTORY_ADD, True)
    ]


def test_closed_issues_are_stored_with_the_files_that_fixed_them(installed: World) -> None:
    installed.github.graphql_responses += [
        issue_page(
            [
                issue_node(1, "Retry delay too long", BODY, ["retry.py"]),
                issue_node(2, "Closed without a fix", BODY),
                issue_node(3, "Fix was never merged", BODY, ["retry.py"], merged=False),
                issue_node(4, "Opened by a bot", BODY, ["retry.py"], author="Bot"),
                issue_node(5, "Too short", "broken", ["retry.py"]),
            ],
            next_cursor="page-2",
        ),
        issue_page([issue_node(6, "Timeout ignored", BODY, ["session.py", "retry.py"])]),
    ]
    history_add(installed.services, installed.scheduled[0])

    found = stored(installed)
    assert set(found) == {1, 6}  # only issues with a merged fix are offered as history
    assert found[1].fixed_files == ("retry.py",)
    assert found[1].fix_pr_number == 101
    assert found[6].fixed_files == ("session.py", "retry.py")
    assert installed.github.graphql_requests[1]["variables"]["cursor"] == "page-2"


def test_an_issue_closed_later_is_added_once(installed: World) -> None:
    job = installed.job(JobType.HISTORY_ADD, REPO, repo=NAME, issue_number=9)
    node = issue_node(9, "Retry delay too long", BODY, ["retry.py"])
    installed.github.graphql_responses += [one_issue(node), one_issue(node)]
    history_add(installed.services, job)
    history_add(installed.services, job)  # a retried job must not duplicate it
    assert list(stored(installed)) == [9]
    assert stored(installed, exclude=9) == {}  # an issue is never its own history


def test_history_stays_inside_its_repository_and_is_deleted_with_it(installed: World) -> None:
    installed.github.graphql_responses.append(
        issue_page([issue_node(1, "Retry delay too long", BODY, ["retry.py"])])
    )
    history_add(installed.services, installed.scheduled[0])
    assert stored(installed, repo_id=999) == {}

    data_delete(installed.services, installed.job(JobType.DATA_DELETE, REPO, scope="repository"))
    assert stored(installed) == {}
