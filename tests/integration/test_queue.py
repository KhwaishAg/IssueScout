"""The queue against a real RabbitMQ and MongoDB (P3.4 done-when)."""

import os
import socket
import time
import uuid
from collections.abc import Iterator
from urllib.parse import urlparse

import pytest
from celery.contrib.testing.worker import start_worker
from kombu import Connection

from issuescout.settings import Settings
from issuescout.storage.mongo import JobStatus, StateStore, make_database
from issuescout.workers.jobs import Job, JobType, new_job
from issuescout.workers.queue import (
    BACKGROUND,
    DEAD_LETTER,
    URGENT,
    CeleryQueue,
    make_celery,
    queue_name,
    register,
)
from issuescout.workers.runner import JobRunner

pytestmark = pytest.mark.integration


def require(url: str, port: int) -> None:
    parsed = urlparse(url)
    try:
        socket.create_connection((parsed.hostname or "127.0.0.1", parsed.port or port), 3).close()
    except OSError as exc:
        if os.environ.get("CI"):
            pytest.fail(f"service not reachable at port {port}: {exc}")
        pytest.skip(f"service not reachable at port {port}")


@pytest.fixture
def settings() -> Iterator[Settings]:
    tag = uuid.uuid4().hex[:8]
    values = Settings(
        _env_file=None,
        queue_prefix=f"test-{tag}-",
        mongodb_database=f"test_{tag}",
        retry_delays_seconds=(0.1, 0.1, 0.1),
    )
    require(values.rabbitmq_url, 5672)
    require(values.mongodb_uri, 27017)
    yield values
    with Connection(values.rabbitmq_url) as connection:
        for name in (*URGENT, *BACKGROUND, DEAD_LETTER):
            connection.default_channel.queue_delete(queue_name(values, name))
    make_database(values).client.drop_database(values.mongodb_database)


def test_a_job_that_always_fails_lands_in_the_dead_letter_queue(settings: Settings) -> None:
    store = StateStore(make_database(settings), settings)
    store.ensure_schema()
    app = make_celery(settings)
    queue = CeleryQueue(app, settings)
    attempts: list[int] = []

    def always_fails(job: Job) -> None:
        attempts.append(job.attempt)
        raise RuntimeError("boom")

    register(app, JobRunner(settings, store, queue, {JobType.ISSUE_RESPOND: always_fails}))
    job = new_job(JobType.ISSUE_RESPOND, 7, 101, {"issue_number": 1}, "delivery-1")
    dead = None
    with start_worker(
        app,
        pool="solo",
        perform_ping_check=False,
        queues=[queue_name(settings, "issue.respond")],
    ):
        queue.publish(job)
        with Connection(settings.rabbitmq_url) as connection:
            # Delayed messages can take ~10 s each to be delivered on a CI runner.
            deadline = time.time() + 90
            while dead is None and time.time() < deadline:
                channel = connection.default_channel
                try:
                    dead = channel.basic_get(queue_name(settings, DEAD_LETTER), no_ack=True)
                except Exception:  # the queue does not exist until the first dead letter
                    connection.release()
                time.sleep(0.2)

    assert dead is not None, f"nothing dead-lettered; attempts were {attempts}"
    assert attempts == [1, 2, 3, 4]  # the first run and three retries (FR-OPS-04)
    assert '"delivery-1"' in str(dead.body)
    assert "boom" in str(dead.body)
    record = store.job(job.job_id)
    assert record is not None
    assert (record["status"], record["attempts"]) == (JobStatus.FAILED, 4)


def test_only_one_owner_holds_a_lock_until_it_expires(settings: Settings) -> None:
    store = StateStore(make_database(settings), settings)
    store.ensure_schema()
    assert store.acquire_lock("repo:1", "a", 60)
    assert not store.acquire_lock("repo:1", "b", 60)
    assert store.acquire_lock("repo:1", "a", 60)  # the owner can renew
    store.release_lock("repo:1", "b")  # not b's to release
    assert not store.acquire_lock("repo:1", "b", 60)
    store.release_lock("repo:1", "a")
    assert store.acquire_lock("repo:1", "b", 0)  # expires at once
    assert store.acquire_lock("repo:1", "c", 60)
