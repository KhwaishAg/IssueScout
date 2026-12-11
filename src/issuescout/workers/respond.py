"""Decide whether to reply to an issue, and reply exactly once (SRS 4.5; FR-LOC-01 to 04).

Every decision is stored, including the decision to stay silent. Posting once is protected
three ways: a lock so two jobs cannot handle one issue at the same time, a unique record per
issue, and a hidden marker in the comment, which finds a comment that was posted just before
a crash.
"""

import time
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from issuescout.generation.generator import CodeItem, Generation, IssueItem, generate
from issuescout.indexing.dense import embed_texts
from issuescout.rendering.comment import CommentData, marker, render
from issuescout.retrieval.baseline import RankedFile
from issuescout.retrieval.pipeline import Location, locate
from issuescout.retrieval.query import build_query
from issuescout.storage.mongo import RepoStatus
from issuescout.storage.qdrant import (
    ChunkText,
    IssueHit,
    fetch_chunks,
    issues_collection,
    search_issues,
)
from issuescout.workers.config import RepoConfig, repo_config
from issuescout.workers.jobs import Job
from issuescout.workers.runner import Postpone
from issuescout.workers.services import Services

log = structlog.get_logger()

KIND = "localisation"
LOCATE_COMMAND = "/issuescout locate"
_LEVEL = {"low": 0, "medium": 1, "high": 2}


def issue_respond(services: Services, job: Job) -> None:
    """An issue was opened or edited."""
    _respond(services, job, asked=False)


def comment_command(services: Services, job: Job) -> None:
    """A comment addressed to the bot. Only ``/issuescout locate`` is handled so far."""
    words = job.payload["comment"].split()
    if " ".join(words[:2]).lower() == LOCATE_COMMAND:
        _respond(services, job, asked=True)
    else:
        log.info("command_not_supported", repo_id=job.repo_id)


def _respond(services: Services, job: Job, *, asked: bool) -> None:
    number = job.payload["issue_number"]
    lock, owner = f"issue:{job.repo_id}:{number}", uuid.uuid4().hex
    if not services.store.acquire_lock(lock, owner, services.settings.lock_ttl_seconds):
        raise Postpone(10, "another job is replying to this issue")
    try:
        _decide(services, job, number, asked)
    finally:
        services.store.release_lock(lock, owner)


def _decide(services: Services, job: Job, number: int, asked: bool) -> None:
    store, settings = services.store, services.settings
    record = store.repository(job.repo_id)
    if record is None:
        log.info("repository_unknown", repo_id=job.repo_id)
        return
    config = repo_config(record["config"])
    previous = store.response(job.repo_id, number, KIND)
    comment_id = previous.get("comment_id") if previous else None
    edited = job.payload.get("reason") == "edited"

    if not asked:
        if comment_id:
            return  # already answered (TC-16)
        # An edit gets a second chance only if we looked before and stayed silent.
        if edited and not (previous and previous.get("status") in ("abstained", "skipped")):
            return
        if edited and previous and previous.get("retried_after_edit"):
            return
    elif previous and previous.get("locate_runs", 0) >= settings.max_locate_per_issue:
        log.info("locate_limit_reached", repo_id=job.repo_id, issue=number)
        return

    def save(status: str, **fields: Any) -> None:
        extra: dict[str, Any] = {"status": status, "trace_id": job.correlation_id, **fields}
        if asked:
            extra["locate_runs"] = (previous or {}).get("locate_runs", 0) + 1
        if edited:
            extra["retried_after_edit"] = True
        store.save_response(job.repo_id, number, KIND, extra)
        log.info("response_decided", issue=number, status=status, reason=fields.get("reason"))

    if record["status"] == RepoStatus.INDEXING or record["active_index_version"] is None:
        if record["status"] != RepoStatus.FAILED and _age(job) < settings.index_wait_seconds:
            raise Postpone(60, "the repository is still being indexed")  # FR-LOC-10
        save("skipped", reason="not_ready")
        return
    if reason := _gate(job, record["status"], config, asked, settings.min_issue_body_chars):
        save("skipped", reason=reason)
        return
    day_ago = datetime.now(UTC) - timedelta(days=1)
    if not comment_id and (
        store.comments_since(job.repo_id, day_ago) >= settings.max_comments_per_repo_per_day
    ):
        save("skipped", reason="daily_cap")  # FR-OPS-06
        return

    started = time.perf_counter()
    text = f"{job.payload['title']}\n\n{job.payload['body']}"
    similar = _similar_issues(services, job.repo_id, number, text)
    history: dict[str, float] = {}
    for hit in similar:
        for path in hit.fixed_files:
            history[path] = max(history.get(path, 0.0), hit.score)
    location = locate(
        text,
        client=services.qdrant,
        repo_id=job.repo_id,
        index_version=record["active_index_version"],
        settings=settings,
        encoder=services.encoder,
        reranker=services.reranker,
        history=history,
        collection=settings.qdrant_collection,
    )
    retrieval_ms = (time.perf_counter() - started) * 1000
    decision = _decision_fields(services, location, similar, retrieval_ms)
    if not location.files or _LEVEL[location.confidence] < _LEVEL[config.min_confidence]:
        save("abstained", abstained=True, **decision)  # FR-LOC-04
        return

    # The record exists before posting, so its ID can be hidden in the comment.
    store.claim_response(job.repo_id, number, KIND)
    stored = store.response(job.repo_id, number, KIND)
    assert stored is not None
    response_id = str(stored["_id"])
    files = location.files[: min(config.max_files, settings.max_files)]
    shown = similar[: settings.max_similar_issues]
    started = time.perf_counter()
    prose = _write_prose(services, record, text, files, shown)
    decision["latency_ms"]["generation"] = round((time.perf_counter() - started) * 1000)
    decision["models"]["generator"] = prose.model if prose else None
    body = render(
        CommentData(
            repo=record["full_name"],
            commit_sha=record["indexed_sha"],
            files=files,
            similar=shown,
            confidence=location.confidence,
            response_id=response_id,
            reasons=prose.reasons if prose else {},
            starting_point=prose.starting_point if prose else (),
        )
    )
    installation_id, repo = record["installation_id"], record["full_name"]
    if not comment_id and not settings.dry_run:
        comment_id = services.github.find_comment(
            installation_id, repo, number, marker(response_id)
        )
    if comment_id:
        services.github.edit_comment(installation_id, repo, comment_id, body)
    else:
        comment_id = services.github.post_comment(installation_id, repo, number, body)
    save(
        "dry_run" if settings.dry_run else "posted",
        abstained=False,
        comment_id=comment_id,
        body=body,
        **decision,
    )


def _write_prose(
    services: Services,
    record: Mapping[str, Any],
    issue: str,
    files: list[RankedFile],
    similar: list[IssueHit],
) -> Generation | None:
    """The written part of the comment. Failing here still leaves a useful comment."""
    if services.llm is None:
        return None
    settings = services.settings
    try:
        chunks = fetch_chunks(
            services.qdrant,
            repo_id=record["_id"],
            index_version=record["active_index_version"],
            paths=[f.path for f in files],
            collection=settings.qdrant_collection,
        )
        past = [IssueItem(h.number, h.title, h.body_excerpt) for h in similar]
        return generate(
            services.llm, issue, _best_chunks(files, chunks), past, settings.llm_timeout_seconds
        )
    except Exception as exc:
        log.warning("generation_failed", error=type(exc).__name__)
        return None


def _best_chunks(files: list[RankedFile], chunks: list[ChunkText]) -> list[CodeItem]:
    """The code of each file's best symbol, in ranking order."""
    by_place = {(c.path, c.start_line): c for c in chunks}
    items = []
    for f in files:
        symbol = f.symbols[0]
        if chunk := by_place.get((f.path, symbol.start_line)):
            items.append(
                CodeItem(f.path, chunk.symbol, chunk.start_line, chunk.end_line, chunk.text)
            )
    return items


def _gate(job: Job, status: str, config: RepoConfig, asked: bool, min_body: int) -> str | None:
    """Why not to reply (FR-LOC-02), or None. A direct request skips the automatic gates."""
    if status == RepoStatus.PAUSED or not config.enabled:
        return "paused"
    if asked:
        return None
    if not config.auto_comment:
        return "auto_comment_off"
    if job.payload["author_type"] == "Bot":
        return "bot_author"
    excluded = {label.lower() for label in config.exclude_labels}
    if excluded & {label.lower() for label in job.payload["labels"]}:
        return "excluded_label"
    if len(job.payload["body"].strip()) < min_body:
        return "body_too_short"
    return None


def _age(job: Job) -> float:
    return (datetime.now(UTC) - datetime.fromisoformat(job.enqueued_at)).total_seconds()


def _similar_issues(services: Services, repo_id: int, number: int, text: str) -> list[IssueHit]:
    """Past issues close enough to count (SRS 4.5 step 5). Failing here is not fatal."""
    settings = services.settings
    try:
        vector = embed_texts([build_query(text).text], services.encoder, services.cache)[0]
        hits = search_issues(
            services.qdrant,
            repo_id=repo_id,
            dense=vector.tolist(),
            limit=settings.history_top_k,
            exclude_number=number,
            collection=issues_collection(settings.qdrant_collection),
        )
    except Exception as exc:
        log.warning("history_unavailable", error=type(exc).__name__)
        return []
    return [h for h in hits if h.score >= settings.history_similarity_floor]


def _decision_fields(
    services: Services, location: Location, similar: list[IssueHit], retrieval_ms: float
) -> dict[str, Any]:
    return {
        "confidence": location.confidence,
        "degraded": list(location.degraded),
        "ranked_files": [{"path": f.path, "score": round(f.score, 4)} for f in location.files[:10]],
        "similar_issues": [h.number for h in similar[: services.settings.max_similar_issues]],
        "models": {
            "embedding": services.encoder.model_id,
            "reranker": services.reranker.model_id,
        },
        "latency_ms": {"retrieval": round(retrieval_ms)},
    }
