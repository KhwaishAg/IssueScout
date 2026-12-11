"""Run one job: record it, lock the repository, retry on failure, give up in the end.

This holds all the rules and knows nothing about Celery, so they are tested without a
broker. Celery only delivers messages to ``JobRunner.run``.
"""

import threading
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Protocol

import structlog

from issuescout.logging import correlation_id
from issuescout.settings import Settings
from issuescout.storage.mongo import StateStore
from issuescout.workers.jobs import Job, JobType

log = structlog.get_logger()

# Jobs that write a repository's index must never overlap for the same repository.
NEEDS_REPOSITORY_LOCK = (JobType.INDEX_FULL, JobType.INDEX_SYNC, JobType.DATA_DELETE)

Handler = Callable[[Job], None]


class Postpone(Exception):
    """The job cannot run yet (not a failure): run it again later."""

    def __init__(self, seconds: float, reason: str) -> None:
        super().__init__(reason)
        self.seconds = seconds


class Queue(Protocol):
    def publish(self, job: Job, delay_seconds: float = 0) -> None: ...

    def dead_letter(self, job: Job, error: str) -> None: ...


class JobRunner:
    def __init__(
        self,
        settings: Settings,
        store: StateStore,
        queue: Queue,
        handlers: Mapping[JobType, Handler],
    ) -> None:
        self.settings = settings
        self.store = store
        self.queue = queue
        self.handlers = handlers

    def run(self, job: Job) -> None:
        with correlation_id(job.correlation_id):
            handler = self.handlers.get(job.type)
            if handler is None:
                log.info("job_has_no_handler", job_type=job.type)
                return
            with self._repository_lock(job) as locked:
                if not locked:
                    log.info("job_waits_for_lock", job_type=job.type, repo_id=job.repo_id)
                    self.queue.publish(job, self.settings.lock_wait_seconds)
                    return
                self._execute(job, handler)

    def _execute(self, job: Job, handler: Handler) -> None:
        self.store.create_job(job.job_id, job.type, job.repo_id, job.correlation_id)
        self.store.start_job(job.job_id)
        try:
            handler(job)
        except Postpone as later:
            log.info("job_postponed", job_type=job.type, reason=str(later))
            self.queue.publish(job, later.seconds)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"[:500]
            self.store.finish_job(job.job_id, error)
            delays = self.settings.retry_delays_seconds
            if job.attempt <= len(delays):
                log.warning(
                    "job_failed_will_retry", job_type=job.type, attempt=job.attempt, error=error
                )
                self.queue.publish(job.retry(), delays[job.attempt - 1])
            else:
                log.error("job_dead_lettered", job_type=job.type, attempt=job.attempt, error=error)
                self.queue.dead_letter(job, error)
        else:
            self.store.finish_job(job.job_id)
            log.info("job_succeeded", job_type=job.type, attempt=job.attempt)

    @contextmanager
    def _repository_lock(self, job: Job) -> Iterator[bool]:
        """Hold the repository's lock for the job, renewing it while the job runs."""
        if job.type not in NEEDS_REPOSITORY_LOCK or not job.repo_id:
            yield True
            return
        name, owner = f"repo:{job.repo_id}", uuid.uuid4().hex
        ttl = self.settings.lock_ttl_seconds
        if not self.store.acquire_lock(name, owner, ttl):
            yield False
            return
        finished = threading.Event()

        def renew() -> None:
            while not finished.wait(ttl / 3):
                self.store.acquire_lock(name, owner, ttl)

        renewer = threading.Thread(target=renew, daemon=True)
        renewer.start()
        try:
            yield True
        finally:
            finished.set()
            renewer.join()
            self.store.release_lock(name, owner)
