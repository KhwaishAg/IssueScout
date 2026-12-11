"""Retry, dead-letter, postpone and lock rules, without a broker (P3.4)."""

from typing import Any

from issuescout.logging import get_correlation_id
from issuescout.settings import Settings
from issuescout.workers.jobs import Job, JobType, new_job
from issuescout.workers.runner import Handler, JobRunner, Postpone

SETTINGS = Settings(_env_file=None)


class Store:
    def __init__(self) -> None:
        self.finished: list[str | None] = []
        self.locks: dict[str, str] = {}

    def create_job(self, *args: Any) -> bool:
        return True

    def start_job(self, job_id: str) -> int:
        return 1

    def finish_job(self, job_id: str, error: str | None = None) -> None:
        self.finished.append(error)

    def acquire_lock(self, name: str, owner: str, ttl: float) -> bool:
        return self.locks.setdefault(name, owner) == owner

    def release_lock(self, name: str, owner: str) -> None:
        self.locks.pop(name, None)


class Queue:
    def __init__(self) -> None:
        self.published: list[tuple[Job, float]] = []
        self.dead: list[tuple[Job, str]] = []

    def publish(self, job: Job, delay_seconds: float = 0) -> None:
        self.published.append((job, delay_seconds))

    def dead_letter(self, job: Job, error: str) -> None:
        self.dead.append((job, error))


def runner_with(handler: Handler, job_type: JobType) -> tuple[JobRunner, Store, Queue]:
    store, queue = Store(), Queue()
    return JobRunner(SETTINGS, store, queue, {job_type: handler}), store, queue  # type: ignore[arg-type]


def fail(job: Job) -> None:
    raise RuntimeError("boom")


def test_a_failing_job_is_retried_three_times_with_growing_waits_then_dead_lettered() -> None:
    runner, store, queue = runner_with(fail, JobType.ISSUE_RESPOND)
    job = new_job(JobType.ISSUE_RESPOND, 7, 101, {}, "d")
    runner.run(job)
    while len(queue.published) > len(store.finished) - 1 and not queue.dead:
        runner.run(queue.published[-1][0])
    assert [delay for _, delay in queue.published] == [30.0, 120.0, 600.0]
    assert [j.attempt for j, _ in queue.published] == [2, 3, 4]
    assert len(queue.dead) == 1
    assert "boom" in queue.dead[0][1]


def test_the_handler_sees_the_correlation_id_of_the_webhook() -> None:
    seen: list[str | None] = []
    runner, store, _ = runner_with(
        lambda job: seen.append(get_correlation_id()), JobType.ISSUE_RESPOND
    )
    runner.run(new_job(JobType.ISSUE_RESPOND, 7, 101, {}, "delivery-42"))
    assert seen == ["delivery-42"]
    assert store.finished == [None]


def test_a_postponed_job_is_queued_again_without_using_up_an_attempt() -> None:
    def not_yet(job: Job) -> None:
        raise Postpone(60, "repository is still indexing")

    runner, _, queue = runner_with(not_yet, JobType.ISSUE_RESPOND)
    runner.run(new_job(JobType.ISSUE_RESPOND, 7, 101, {}, "d"))
    assert [(j.attempt, delay) for j, delay in queue.published] == [(1, 60)]


def test_an_index_job_waits_while_another_holds_the_repository() -> None:
    ran: list[int] = []
    runner, store, queue = runner_with(lambda job: ran.append(job.repo_id), JobType.INDEX_SYNC)
    store.locks["repo:101"] = "someone-else"
    runner.run(new_job(JobType.INDEX_SYNC, 7, 101, {}, "d"))
    assert ran == []
    assert queue.published[0][1] == SETTINGS.lock_wait_seconds

    runner.run(new_job(JobType.INDEX_SYNC, 7, 202, {}, "d"))  # another repository is free
    assert ran == [202]
    assert "repo:202" not in store.locks  # released afterwards


def test_the_lock_is_released_when_the_job_fails() -> None:
    runner, store, _ = runner_with(fail, JobType.INDEX_FULL)
    runner.run(new_job(JobType.INDEX_FULL, 7, 101, {}, "d"))
    assert store.locks == {}
