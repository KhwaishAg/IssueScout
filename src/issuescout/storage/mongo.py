"""Everything the service remembers, in MongoDB (SRS 6.3 to 6.5).

``StateStore`` is the only code that talks to MongoDB. Duplicate work is prevented by the
database itself: a webhook's delivery ID is the primary key of ``deliveries``, and a unique
index allows one response per issue and kind. Checking first and then inserting would leave
a gap in which two workers could both pass the check.
"""

from collections.abc import Mapping
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from pymongo import ASCENDING, MongoClient, ReturnDocument
from pymongo.database import Database
from pymongo.errors import CollectionInvalid, DuplicateKeyError

from issuescout.settings import Settings

Document = dict[str, Any]

INSTALLATIONS = "installations"
REPOSITORIES = "repositories"
DELIVERIES = "deliveries"
JOBS = "jobs"
RESPONSES = "responses"
FEEDBACK = "feedback"
EVAL_INSTANCES = "eval_instances"
EVAL_RUNS = "eval_runs"
LOCKS = "locks"

COLLECTIONS = (
    INSTALLATIONS,
    REPOSITORIES,
    DELIVERIES,
    JOBS,
    RESPONSES,
    FEEDBACK,
    EVAL_INSTANCES,
    EVAL_RUNS,
    LOCKS,
)

DAY = 24 * 60 * 60


class RepoStatus(StrEnum):
    PENDING = "pending"
    INDEXING = "indexing"
    READY = "ready"
    FAILED = "failed"
    PAUSED = "paused"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


def make_database(settings: Settings) -> Database[Document]:
    client: MongoClient[Document] = MongoClient(
        settings.mongodb_uri,
        tz_aware=True,  # read times back as UTC, not as naive local-looking values
        serverSelectionTimeoutMS=5000,
    )
    return client[settings.mongodb_database]


def _now() -> datetime:
    return datetime.now(UTC)


class StateStore:
    def __init__(self, db: Database[Document], settings: Settings) -> None:
        self.db = db
        self.settings = settings

    def ensure_schema(self) -> None:
        """Create the collections (SRS 6.3) and indexes (SRS 6.4). Safe on every start."""
        for name in COLLECTIONS:
            with suppress(CollectionInvalid):  # it already exists
                self.db.create_collection(name)
        self.db[DELIVERIES].create_index(
            "received_at", expireAfterSeconds=self.settings.delivery_ttl_days * DAY
        )
        self.db[REPOSITORIES].create_index("installation_id")
        self.db[JOBS].create_index([("repo_id", ASCENDING), ("status", ASCENDING)])
        # MongoDB expires a document only when this field holds a date, so unfinished
        # jobs are kept however old they are.
        self.db[JOBS].create_index(
            "finished_at", expireAfterSeconds=self.settings.job_ttl_days * DAY
        )
        self.db[RESPONSES].create_index(
            [("repo_id", ASCENDING), ("issue_number", ASCENDING), ("kind", ASCENDING)],
            unique=True,
        )
        self.db[FEEDBACK].create_index("response_id")
        self.db[EVAL_RUNS].create_index([("dataset", ASCENDING), ("config_hash", ASCENDING)])

    # --- Locks: one index job per repository at a time (FR-SYN-07) ---

    def acquire_lock(self, name: str, owner: str, ttl_seconds: float) -> bool:
        """Take a lock unless someone else holds it. An expired lock can be taken over."""
        now = _now()
        try:
            self.db[LOCKS].update_one(
                {"_id": name, "$or": [{"owner": owner}, {"expires_at": {"$lte": now}}]},
                {"$set": {"owner": owner, "expires_at": now + timedelta(seconds=ttl_seconds)}},
                upsert=True,
            )
        except DuplicateKeyError:  # the lock exists and is held by another owner
            return False
        return True

    def release_lock(self, name: str, owner: str) -> None:
        self.db[LOCKS].delete_one({"_id": name, "owner": owner})

    # --- Webhook deliveries (FR-APP-04) ---

    def record_delivery(self, delivery_id: str, event: str) -> bool:
        """Remember a webhook. False means it was already received: do nothing."""
        try:
            self.db[DELIVERIES].insert_one(
                {"_id": delivery_id, "event": event, "received_at": _now()}
            )
        except DuplicateKeyError:
            return False
        return True

    def forget_delivery(self, delivery_id: str) -> None:
        """Undo ``record_delivery`` when the job could not be queued, so a retry works."""
        self.db[DELIVERIES].delete_one({"_id": delivery_id})

    # --- Installations and repositories ---

    def save_installation(self, installation_id: int, account: str, account_type: str) -> None:
        self.db[INSTALLATIONS].update_one(
            {"_id": installation_id},
            {
                "$set": {"account": account, "account_type": account_type, "suspended_at": None},
                "$setOnInsert": {"created_at": _now()},
            },
            upsert=True,
        )

    def suspend_installation(self, installation_id: int) -> None:
        self.db[INSTALLATIONS].update_one(
            {"_id": installation_id}, {"$set": {"suspended_at": _now()}}
        )

    def installation(self, installation_id: int) -> Document | None:
        return self.db[INSTALLATIONS].find_one({"_id": installation_id})

    def save_repository(
        self, repo_id: int, installation_id: int, full_name: str, default_branch: str
    ) -> None:
        """Add a repository, or update its name. Index state of a known one is kept."""
        self.db[REPOSITORIES].update_one(
            {"_id": repo_id},
            {
                "$set": {
                    "installation_id": installation_id,
                    "full_name": full_name,
                    "default_branch": default_branch,
                },
                "$setOnInsert": {
                    "status": RepoStatus.PENDING,
                    "active_index_version": None,
                    "indexed_sha": None,
                    "counts": {},
                    "config": {},
                    "last_error": None,
                },
            },
            upsert=True,
        )

    def repository(self, repo_id: int) -> Document | None:
        return self.db[REPOSITORIES].find_one({"_id": repo_id})

    def repositories_of(self, installation_id: int) -> list[Document]:
        return list(self.db[REPOSITORIES].find({"installation_id": installation_id}))

    def set_repository_status(
        self, repo_id: int, status: RepoStatus, error: str | None = None
    ) -> None:
        self.db[REPOSITORIES].update_one(
            {"_id": repo_id}, {"$set": {"status": status, "last_error": error}}
        )

    def activate_index(
        self, repo_id: int, version: int, sha: str, counts: Mapping[str, int]
    ) -> None:
        """Switch searches to a finished index in one write (NFR-REL-05)."""
        self.db[REPOSITORIES].update_one(
            {"_id": repo_id},
            {
                "$set": {
                    "status": RepoStatus.READY,
                    "active_index_version": version,
                    "indexed_sha": sha,
                    "counts": dict(counts),
                    "last_error": None,
                }
            },
        )

    def delete_repository(self, repo_id: int) -> None:
        """Remove every record of a repository (FR-APP-10). Its vectors and git mirror
        are deleted by the caller."""
        response_ids = [r["_id"] for r in self.db[RESPONSES].find({"repo_id": repo_id}, {})]
        self.db[FEEDBACK].delete_many({"response_id": {"$in": response_ids}})
        self.db[RESPONSES].delete_many({"repo_id": repo_id})
        self.db[JOBS].delete_many({"repo_id": repo_id})
        self.db[REPOSITORIES].delete_one({"_id": repo_id})

    def delete_installation(self, installation_id: int) -> None:
        for repo in self.repositories_of(installation_id):
            self.delete_repository(repo["_id"])
        self.db[INSTALLATIONS].delete_one({"_id": installation_id})

    # --- Jobs ---

    def create_job(self, job_id: str, kind: str, repo_id: int, trace_id: str) -> bool:
        """Record a queued job. False if this job ID already exists."""
        try:
            self.db[JOBS].insert_one(
                {
                    "_id": job_id,
                    "type": kind,
                    "repo_id": repo_id,
                    "trace_id": trace_id,
                    "status": JobStatus.QUEUED,
                    "attempts": 0,
                    "created_at": _now(),
                    "started_at": None,
                    "finished_at": None,
                    "error": None,
                }
            )
        except DuplicateKeyError:
            return False
        return True

    def start_job(self, job_id: str) -> int:
        """Mark a job as running and return which attempt this is, counting from 1."""
        job = self.db[JOBS].find_one_and_update(
            {"_id": job_id},
            {
                "$set": {"status": JobStatus.RUNNING, "started_at": _now(), "finished_at": None},
                "$inc": {"attempts": 1},
            },
            return_document=ReturnDocument.AFTER,
        )
        if job is None:
            raise KeyError(f"unknown job {job_id}")
        return int(job["attempts"])

    def finish_job(self, job_id: str, error: str | None = None) -> None:
        status = JobStatus.FAILED if error else JobStatus.SUCCEEDED
        self.db[JOBS].update_one(
            {"_id": job_id},
            {"$set": {"status": status, "error": error, "finished_at": _now()}},
        )

    def job(self, job_id: str) -> Document | None:
        return self.db[JOBS].find_one({"_id": job_id})

    # --- Responses: one per issue and kind (FR-LOC-03) ---

    def claim_response(self, repo_id: int, issue_number: int, kind: str) -> bool:
        """Reserve the right to reply to an issue. False means another job already has it."""
        try:
            self.db[RESPONSES].insert_one(
                {
                    "repo_id": repo_id,
                    "issue_number": issue_number,
                    "kind": kind,
                    "comment_id": None,
                    "created_at": _now(),
                }
            )
        except DuplicateKeyError:
            return False
        return True

    def save_response(
        self, repo_id: int, issue_number: int, kind: str, fields: Mapping[str, Any]
    ) -> None:
        """Store what was decided: comment ID, confidence, ranked files, timings and so on."""
        key = {"repo_id": repo_id, "issue_number": issue_number, "kind": kind}
        self.db[RESPONSES].update_one(
            key, {"$set": dict(fields), "$setOnInsert": {"created_at": _now()}}, upsert=True
        )

    def response(self, repo_id: int, issue_number: int, kind: str) -> Document | None:
        return self.db[RESPONSES].find_one(
            {"repo_id": repo_id, "issue_number": issue_number, "kind": kind}
        )

    def comments_since(self, repo_id: int, since: datetime) -> int:
        """Comments posted for a repository, for the daily cap (FR-OPS-06)."""
        return self.db[RESPONSES].count_documents(
            {"repo_id": repo_id, "comment_id": {"$ne": None}, "created_at": {"$gte": since}}
        )
