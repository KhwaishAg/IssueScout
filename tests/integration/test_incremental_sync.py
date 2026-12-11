"""Syncing the index after a push (P3.6; TC-07, TC-08, TC-09)."""

import pytest

from issuescout.storage.qdrant import fetch_repo_points, search_code
from issuescout.workers.jobs import JobType
from issuescout.workers.queue import CeleryQueue
from issuescout.workers.repositories import index_full, index_sync
from tests.fakes import FakeEncoder
from tests.integration.app_fixtures import World, world
from tests.integration.git_helpers import git

__all__ = ["world"]
pytestmark = pytest.mark.integration

REPO, NAME = 101, "owner/name"
MATHS = (
    "def add(a, b):\n    return a + b\n\n\n"
    "def multiply(a, b):\n    return a * b\n\n\n"
    "def negate(a):\n    return -a\n"
)
OTHER = "def greet(name):\n    return 'hello ' + name\n"


@pytest.fixture
def installed(world: World) -> World:
    world.create_repository(NAME, {"maths.py": MATHS, "greet.py": OTHER})
    index_full(world.services, world.job(JobType.INDEX_FULL, REPO, repo=NAME))
    return world


def sync(world: World) -> None:
    index_sync(world.services, world.job(JobType.INDEX_SYNC, REPO, repo=NAME))


def texts(world: World) -> list[str]:
    points = fetch_repo_points(
        world.services.qdrant,
        repo_id=REPO,
        index_version=1,
        collection=world.services.settings.qdrant_collection,
    )
    return sorted(p.text for p in points)


def lines_of(world: World, symbol_ending: str) -> tuple[int, int]:
    hits = search_code(
        world.services.qdrant,
        repo_id=REPO,
        index_version=1,
        dense=FakeEncoder().encode(["x"])[0].tolist(),
        collection=world.services.settings.qdrant_collection,
    )
    hit = next(h for h in hits if h.symbol.endswith(symbol_ending))
    return hit.start_line, hit.end_line


def test_tc07_changing_one_function_embeds_only_that_chunk(installed: World) -> None:
    before = len(installed.encoder.encoded)
    count = len(texts(installed))
    head = installed.push(NAME, {"maths.py": MATHS.replace("a * b", "b * a")})
    sync(installed)

    new = installed.encoder.encoded[before:]
    assert len(new) == 1, new
    assert "b * a" in new[0]
    assert len(texts(installed)) == count
    assert any("b * a" in t for t in texts(installed))
    assert not any("a * b" in t for t in texts(installed))
    record = installed.services.store.repository(REPO)
    assert record is not None
    assert record["indexed_sha"] == head


def test_a_function_that_moved_gets_its_new_line_numbers(installed: World) -> None:
    assert lines_of(installed, "negate") == (9, 10)
    installed.push(NAME, {"maths.py": "# a comment\n# another\n" + MATHS})
    sync(installed)
    assert lines_of(installed, "negate") == (11, 12)


def test_tc08_deleting_a_file_removes_all_its_points(installed: World) -> None:
    assert any(t.startswith("greet.py") or "greet" in t for t in texts(installed))
    installed.push(NAME, {"greet.py": None})
    sync(installed)
    assert not any("greet" in t for t in texts(installed))
    assert any("def add" in t for t in texts(installed))


def test_tc09_a_force_push_schedules_a_full_index(installed: World) -> None:
    before = texts(installed)
    origin = installed.origin(NAME)
    (origin / "maths.py").write_text("def rewritten():\n    return 0\n")
    git(origin, "add", "-A")
    git(origin, "commit", "-q", "--amend", "-m", "history rewritten")

    installed.scheduled.clear()  # installing queued the history job
    sync(installed)

    assert [j.type for j in installed.scheduled] == [JobType.INDEX_FULL]
    assert texts(installed) == before  # the live index is not patched with a wrong diff
    index_full(installed.services, installed.scheduled[0])
    record = installed.services.store.repository(REPO)
    assert record is not None
    assert record["active_index_version"] == 2


def test_a_second_job_for_the_same_pushes_does_nothing(installed: World) -> None:
    installed.push(NAME, {"greet.py": OTHER.replace("hello", "hi")})
    installed.push(NAME, {"extra.py": "def extra():\n    return 1\n"})
    sync(installed)
    encoded = len(installed.encoder.encoded)
    sync(installed)
    assert len(installed.encoder.encoded) == encoded


def test_sync_jobs_are_delayed_so_rapid_pushes_merge(world: World) -> None:
    sent: list[dict[str, object]] = []

    class App:
        def send_task(self, name: str, args: list[object], **options: object) -> None:
            sent.append(options)

    queue = CeleryQueue(App(), world.services.settings)
    queue.publish(world.job(JobType.INDEX_SYNC, REPO))
    queue.publish(world.job(JobType.ISSUE_RESPOND, REPO))
    assert sent[0]["countdown"] == 60
    assert "countdown" not in sent[1]
