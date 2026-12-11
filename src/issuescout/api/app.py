"""The webhook gateway (FR-APP-02 to 06, FR-OPS-01).

It does as little as possible: check the signature, drop repeats, put jobs on the queue and
answer 202. All real work happens in the workers, so GitHub never waits for us.
"""

import hashlib
import hmac
import json
from collections.abc import Callable
from typing import Protocol

import structlog
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from issuescout.api.routing import route
from issuescout.doctor import CheckResult, all_reachable, check_http, check_tcp
from issuescout.logging import correlation_id
from issuescout.settings import Settings
from issuescout.workers.jobs import Job

log = structlog.get_logger()


class DeliveryLog(Protocol):
    def record_delivery(self, delivery_id: str, event: str) -> bool: ...

    def forget_delivery(self, delivery_id: str) -> None: ...


class Publisher(Protocol):
    def publish(self, job: Job) -> None:
        """Put a job on the durable queue, returning only once the broker has it."""
        ...


def signature_is_valid(secret: str, body: bytes, header: str) -> bool:
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    # Constant-time comparison, so response timing reveals nothing about the signature.
    return hmac.compare_digest(expected.encode(), header.encode())


def dependency_checks(settings: Settings) -> list[CheckResult]:
    return [
        check_http("qdrant", f"{settings.qdrant_url.rstrip('/')}/readyz"),
        check_tcp("mongodb", settings.mongodb_uri, 27017),
        check_tcp("rabbitmq", settings.rabbitmq_url, 5672),
    ]


def create_app(
    settings: Settings,
    *,
    deliveries: DeliveryLog,
    publisher: Publisher,
    readiness: Callable[[], list[CheckResult]] | None = None,
) -> FastAPI:
    if settings.github_webhook_secret is None:
        raise ValueError("set GITHUB_WEBHOOK_SECRET")
    secret = settings.github_webhook_secret.get_secret_value()
    app = FastAPI(title="IssueScout", docs_url=None, redoc_url=None, openapi_url=None)

    def error(status: int, code: str, message: str, delivery: str | None) -> JSONResponse:
        return JSONResponse(
            {"code": code, "message": message, "correlation_id": delivery}, status_code=status
        )

    def accept(event: str, delivery: str, jobs: list[Job]) -> JSONResponse:
        """Record the delivery and queue its jobs (blocking calls, run off the event loop)."""
        if not deliveries.record_delivery(delivery, event):
            log.info("webhook_duplicate", webhook_event=event)
            return JSONResponse({"status": "duplicate"}, status_code=202)
        try:
            for job in jobs:
                publisher.publish(job)
        except Exception as exc:
            # Nothing may be acknowledged that is not queued (NFR-REL-01). Forget the
            # delivery so that GitHub's redelivery is processed, not dropped as a repeat.
            deliveries.forget_delivery(delivery)
            log.error("webhook_not_queued", webhook_event=event, error=type(exc).__name__)
            return error(503, "queue_unavailable", "could not queue the event", delivery)
        status = "queued" if jobs else "ignored"
        log.info("webhook_accepted", webhook_event=event, status=status, jobs=len(jobs))
        return JSONResponse({"status": status, "jobs": len(jobs)}, status_code=202)

    @app.post("/webhooks/github")
    async def github_webhook(request: Request) -> JSONResponse:
        delivery = request.headers.get("x-github-delivery")
        event = request.headers.get("x-github-event")
        signature = request.headers.get("x-hub-signature-256")
        body = bytearray()
        async for block in request.stream():
            body += block
            if len(body) > settings.webhook_max_bytes:
                return error(413, "too_large", "body exceeds the limit", delivery)
        if signature is None:
            return error(401, "bad_signature", "missing signature", delivery)
        if not signature_is_valid(secret, bytes(body), signature):
            return error(401, "bad_signature", "signature check failed", delivery)
        if not delivery or not event:
            return error(400, "missing_header", "missing GitHub headers", delivery)
        with correlation_id(delivery):
            try:
                payload = json.loads(body)
                jobs = route(event, payload, delivery, settings)
            except (ValueError, KeyError, TypeError, AttributeError):
                return error(400, "bad_payload", "the body is not a usable event", delivery)
            return await run_in_threadpool(accept, event, delivery, jobs)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    def readyz() -> JSONResponse:
        results = readiness() if readiness else dependency_checks(settings)
        ready = all_reachable(results)
        return JSONResponse(
            {"ready": ready, "checks": {r.name: r.status for r in results}},
            status_code=200 if ready else 503,
        )

    return app
