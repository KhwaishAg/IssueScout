"""The webhook gateway and event routing (P3.3; TC-01, TC-02)."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from issuescout.api.app import create_app
from issuescout.api.routing import route
from issuescout.doctor import CheckResult
from issuescout.settings import Settings
from issuescout.workers.jobs import Job, JobType
from tests.webhooks import (
    BOT,
    SECRET,
    comment_event,
    installation_event,
    issue_event,
    push_event,
    signed,
)

SETTINGS = Settings(_env_file=None, github_webhook_secret=SecretStr(SECRET))


class Deliveries:
    def __init__(self) -> None:
        self.seen: set[str] = set()

    def record_delivery(self, delivery_id: str, event: str) -> bool:
        new = delivery_id not in self.seen
        self.seen.add(delivery_id)
        return new

    def forget_delivery(self, delivery_id: str) -> None:
        self.seen.discard(delivery_id)


class Queue:
    def __init__(self) -> None:
        self.jobs: list[Job] = []
        self.down = False

    def publish(self, job: Job) -> None:
        if self.down:
            raise ConnectionError("broker unreachable")
        self.jobs.append(job)


@pytest.fixture
def queue() -> Queue:
    return Queue()


@pytest.fixture
def client(queue: Queue) -> TestClient:
    return TestClient(create_app(SETTINGS, deliveries=Deliveries(), publisher=queue))


def send(client: TestClient, event: str, payload: dict[str, Any], **kwargs: str) -> Any:
    body, headers = signed(event, payload, **kwargs)
    return client.post("/webhooks/github", content=body, headers=headers)


def test_tc01_an_invalid_signature_is_refused_and_nothing_is_queued(
    client: TestClient, queue: Queue
) -> None:
    response = send(client, "issues", issue_event(), secret="wrong-secret")
    assert response.status_code == 401
    assert queue.jobs == []


def test_a_changed_body_or_missing_signature_is_refused(client: TestClient, queue: Queue) -> None:
    body, headers = signed("issues", issue_event())
    assert client.post("/webhooks/github", content=body + b" ", headers=headers).status_code == 401
    del headers["x-hub-signature-256"]
    assert client.post("/webhooks/github", content=body, headers=headers).status_code == 401
    assert queue.jobs == []


def test_tc02_the_same_delivery_twice_makes_exactly_one_job(
    client: TestClient, queue: Queue
) -> None:
    first = send(client, "issues", issue_event())
    second = send(client, "issues", issue_event())
    assert (first.status_code, second.status_code) == (202, 202)
    assert second.json()["status"] == "duplicate"
    assert [j.type for j in queue.jobs] == [JobType.ISSUE_RESPOND]
    assert queue.jobs[0].correlation_id == "delivery-1"


def test_a_delivery_that_could_not_be_queued_can_be_sent_again(
    client: TestClient, queue: Queue
) -> None:
    queue.down = True
    assert send(client, "issues", issue_event()).status_code == 503
    queue.down = False
    assert send(client, "issues", issue_event()).json()["status"] == "queued"
    assert len(queue.jobs) == 1


def test_an_unknown_event_is_acknowledged_and_ignored(client: TestClient, queue: Queue) -> None:
    response = send(client, "star", {"action": "created"})
    assert (response.status_code, response.json()["status"]) == (202, "ignored")
    assert queue.jobs == []


def test_malformed_requests_get_400(client: TestClient) -> None:
    assert send(client, "issues", {"action": "opened"}).status_code == 400  # no issue in it
    body, headers = signed("issues", issue_event())
    del headers["x-github-delivery"]
    assert client.post("/webhooks/github", content=body, headers=headers).status_code == 400


def test_an_oversized_body_gets_413(queue: Queue) -> None:
    small = SETTINGS.model_copy(update={"webhook_max_bytes": 100})
    client = TestClient(create_app(small, deliveries=Deliveries(), publisher=queue))
    assert send(client, "issues", issue_event()).status_code == 413


def types(event: str, payload: dict[str, Any]) -> list[JobType]:
    return [j.type for j in route(event, payload, "d", SETTINGS)]


def test_events_map_to_the_jobs_of_the_specification() -> None:
    assert types("installation", installation_event("created")) == [JobType.INDEX_FULL]
    assert types("installation", installation_event("deleted")) == [JobType.DATA_DELETE]
    changed = {
        **installation_event("added"),
        "repositories_added": [{"id": 1, "full_name": "o/a"}],
        "repositories_removed": [{"id": 2, "full_name": "o/b"}],
    }
    assert types("installation_repositories", changed) == [
        JobType.INDEX_FULL,
        JobType.DATA_DELETE,
    ]
    assert types("issues", issue_event("opened")) == [JobType.ISSUE_RESPOND]
    assert types("issues", issue_event("closed")) == [JobType.HISTORY_ADD, JobType.LIVE_HIT]
    edited = {**issue_event("edited"), "changes": {"body": {"from": "old"}}}
    assert types("issues", edited) == [JobType.ISSUE_RESPOND]
    assert types("issues", issue_event("edited")) == []  # only the title changed
    assert types("issues", issue_event("labeled")) == []
    assert types("push", push_event()) == [JobType.INDEX_SYNC]
    assert types("push", push_event("refs/heads/feature")) == []


def test_only_commands_and_mentions_in_comments_make_jobs() -> None:
    assert types("issue_comment", comment_event("/issuescout locate")) == [JobType.COMMENT_ANSWER]
    assert types("issue_comment", comment_event("@IssueScout why?")) == [JobType.COMMENT_ANSWER]
    assert types("issue_comment", comment_event("thanks, I will look")) == []


def test_events_from_bots_are_ignored() -> None:
    assert types("issues", issue_event(sender=BOT)) == []
    assert types("issue_comment", comment_event("/issuescout locate", sender=BOT)) == []


def test_a_job_survives_a_trip_through_the_queue() -> None:
    job = route("issues", issue_event(), "delivery-9", SETTINGS)[0]
    assert Job.from_dict(job.to_dict()) == job
    assert route("issues", issue_event(), "delivery-9", SETTINGS)[0].job_id == job.job_id


def test_health_and_readiness(queue: Queue) -> None:
    down = [CheckResult("qdrant", "ok", ""), CheckResult("rabbitmq", "fail", "")]
    app = create_app(SETTINGS, deliveries=Deliveries(), publisher=queue, readiness=lambda: down)
    client = TestClient(app)
    assert client.get("/healthz").status_code == 200
    response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json()["checks"] == {"qdrant": "ok", "rabbitmq": "fail"}
