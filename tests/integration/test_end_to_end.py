"""The whole service: signed webhooks in, comments out (P3.11).

Real gateway, RabbitMQ, Celery worker, MongoDB, Qdrant and git; a fake GitHub and fake
models.
"""

import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from celery.contrib.testing.worker import start_worker
from fastapi.testclient import TestClient
from kombu import Connection
from pydantic import SecretStr

from issuescout.api.app import create_app
from issuescout.storage.mongo import RepoStatus
from issuescout.workers.handlers import handlers
from issuescout.workers.queue import (
    BACKGROUND,
    DEAD_LETTER,
    URGENT,
    CeleryQueue,
    make_celery,
    queue_name,
    register,
)
from issuescout.workers.respond import KIND
from issuescout.workers.runner import JobRunner
from tests.graphql import issue_node, issue_page
from tests.integration.app_fixtures import World, world
from tests.integration.test_queue import require
from tests.webhooks import (
    SECRET,
    comment_event,
    installation_event,
    issue_event,
    push_event,
    signed,
)

__all__ = ["world"]
pytestmark = pytest.mark.integration

REPO, NAME = 101, "owner/name"
FILES = {
    "retry.py": "def compute_backoff(attempt, max_delay):\n    return 2 ** attempt\n",
    "session.py": "def send_request(url):\n    return url\n",
}


class Service:
    def __init__(self, world: World, gateway: TestClient) -> None:
        self.world = world
        self.gateway = gateway
        self.sent: list[tuple[str, dict[str, Any], str]] = []

    def deliver(self, event: str, payload: dict[str, Any], delivery: str | None = None) -> str:
        delivery = delivery or uuid.uuid4().hex
        body, headers = signed(event, payload, delivery)
        reply = self.gateway.post("/webhooks/github", content=body, headers=headers)
        assert reply.status_code == 202, reply.text
        self.sent.append((event, payload, delivery))
        return str(reply.json()["status"])

    def response(self, number: int) -> Any:
        return self.world.services.store.response(REPO, number, KIND)


def wait_for(condition: Callable[[], Any], what: str, seconds: float = 90) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.2)


@pytest.fixture
def service(world: World) -> Iterator[Service]:
    settings = world.services.settings.model_copy(
        update={
            "queue_prefix": f"test-{uuid.uuid4().hex[:8]}-",
            "github_webhook_secret": SecretStr(SECRET),
            "dry_run": False,
            "conf_high": 0.5,
            "conf_medium": 0.1,
            "sync_delay_seconds": 0,
            "retry_delays_seconds": (0.1, 0.1, 0.1),
            "lock_wait_seconds": 1,
        }
    )
    require(settings.rabbitmq_url, 5672)
    world.services.settings = settings
    world.services.github.settings = settings
    celery = make_celery(settings)
    queue = CeleryQueue(celery, settings)
    world.services.schedule = queue.publish
    register(celery, JobRunner(settings, world.services.store, queue, handlers(world.services)))
    gateway = TestClient(create_app(settings, deliveries=world.services.store, publisher=queue))
    names = [queue_name(settings, n) for n in (*URGENT, *BACKGROUND)]
    with start_worker(celery, pool="solo", perform_ping_check=False, queues=names):
        yield Service(world, gateway)
    with Connection(settings.rabbitmq_url) as connection:
        for name in (*names, queue_name(settings, DEAD_LETTER)):
            connection.default_channel.queue_delete(name)


def numbered(number: int, **changes: Any) -> dict[str, Any]:
    event = issue_event()
    event["issue"] = {**event["issue"], "number": number, **changes}
    return event


def test_from_installation_to_comment_and_every_redelivery_adds_nothing(
    service: Service,
) -> None:
    world, store = service.world, service.world.services.store
    world.create_repository(NAME, FILES)
    world.github.graphql_responses.append(
        issue_page(
            [
                issue_node(
                    1, "Backoff too long", "The backoff delay never stops growing.", ["retry.py"]
                )
            ]
        )
    )
    comments = world.github.comments

    service.deliver("installation", installation_event())
    wait_for(lambda: (store.repository(REPO) or {}).get("status") == RepoStatus.READY, "the index")

    title = "compute_backoff ignores max_delay"
    body = "The compute_backoff function ignores max_delay and the retry waits for ever."
    service.deliver("issues", numbered(3, title=title, body=body))
    wait_for(lambda: len(comments) == 1, "the comment")
    (comment,) = comments.values()
    sha = (store.repository(REPO) or {})["indexed_sha"]
    assert f"/{NAME}/blob/{sha}/retry.py#L1-L2" in comment["body"]

    service.deliver("issues", numbered(4, title="help", body="broken"))
    wait_for(lambda: service.response(4), "the decision on the vague issue")
    assert service.response(4)["status"] == "skipped"
    assert len(comments) == 1

    head = world.push(NAME, {"extra.py": "def extra():\n    return 1\n"})
    service.deliver("push", {**push_event(), "after": head})
    wait_for(lambda: (store.repository(REPO) or {}).get("indexed_sha") == head, "the sync")

    command = comment_event("/issuescout locate")
    command["issue"] = {**command["issue"], "title": title, "body": body}
    service.deliver("issue_comment", command)
    wait_for(lambda: head in next(iter(comments.values()))["body"], "the edited comment")
    assert len(comments) == 1

    # GitHub redelivers every webhook, with the same delivery IDs.
    for event, payload, delivery in list(service.sent):
        assert service.deliver(event, payload, delivery) == "duplicate"
    # And the same issue arrives again under a new ID: a second layer must catch it.
    service.deliver("issues", numbered(3, title=title, body=body))
    service.deliver("issues", numbered(5, title=title, body=body))  # a marker to wait on
    wait_for(lambda: len(comments) == 2, "the later issue")
    assert sorted(c["issue"] for c in comments.values()) == [3, 5]

    service.deliver("installation", installation_event("deleted"))
    wait_for(lambda: store.repository(REPO) is None, "the data to be deleted")
