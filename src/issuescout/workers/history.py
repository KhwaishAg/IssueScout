"""Keep the index of a repository's past issues (FR-HIS-01 and 05)."""

import structlog

from issuescout.github.history import ClosedIssue, closed_issue, closed_issues
from issuescout.indexing.dense import embed_texts
from issuescout.retrieval.query import build_query
from issuescout.storage.qdrant import IssueRecord, issues_collection, upsert_issue
from issuescout.workers.jobs import Job
from issuescout.workers.services import Services

log = structlog.get_logger()

BODY_EXCERPT = 2000


def store_issue(services: Services, installation_id: int, repo_id: int, issue: ClosedIssue) -> None:
    # Cleaned the same way as a new issue, so the two are compared like with like.
    text = build_query(f"{issue.title}\n\n{issue.body}").text
    vector = embed_texts([text], services.encoder, services.cache)[0]
    upsert_issue(
        services.qdrant,
        IssueRecord(
            repo_id=repo_id,
            installation_id=installation_id,
            number=issue.number,
            title=issue.title,
            body_excerpt=issue.body[:BODY_EXCERPT],
            labels=issue.labels,
            closed_at=issue.closed_at,
            fix_pr_number=issue.fix_pr_number,
            fixed_files=issue.fixed_files,
            base_sha=issue.base_sha,
        ),
        vector.tolist(),
        issues_collection(services.settings.qdrant_collection),
    )


def history_add(services: Services, job: Job) -> None:
    """Ingest every closed issue after install, or one issue when it is closed."""
    record = services.store.repository(job.repo_id)
    if record is None:
        return
    installation_id, repo = record["installation_id"], record["full_name"]
    if job.payload.get("all"):
        count = fixed = 0
        for issue in closed_issues(
            services.github, installation_id, repo, services.settings.history_max_issues
        ):
            store_issue(services, installation_id, job.repo_id, issue)
            count += 1
            fixed += bool(issue.fixed_files)
        log.info("history_ingested", repo_id=job.repo_id, issues=count, with_fix=fixed)
        return
    found = closed_issue(services.github, installation_id, repo, job.payload["issue_number"])
    if found is None or not found.fixed_files:
        return  # closed without a merged pull request: nothing to learn from
    store_issue(services, installation_id, job.repo_id, found)
    log.info("history_added", repo_id=job.repo_id, issue=found.number)
