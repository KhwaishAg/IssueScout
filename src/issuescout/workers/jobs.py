"""The message every queued job travels in (SRS 8.4)."""

import uuid
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any


class JobType(StrEnum):
    ISSUE_RESPOND = "issue.respond"
    COMMENT_ANSWER = "comment.answer"
    INDEX_SYNC = "index.sync"
    INDEX_FULL = "index.full"
    HISTORY_ADD = "history.add"
    LIVE_HIT = "feedback.live_hit"
    DATA_DELETE = "data.delete"


@dataclass(frozen=True)
class Job:
    job_id: str
    type: JobType
    installation_id: int
    repo_id: int  # 0 when the job concerns a whole installation
    payload: dict[str, Any]
    correlation_id: str
    attempt: int = 1
    enqueued_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "type": str(self.type)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Job":
        return cls(**{**data, "type": JobType(data["type"])})

    def retry(self) -> "Job":
        return replace(self, attempt=self.attempt + 1)


def new_job(
    job_type: JobType,
    installation_id: int,
    repo_id: int,
    payload: dict[str, Any],
    delivery_id: str,
) -> Job:
    """The ID comes from the webhook, so the same delivery always makes the same job."""
    job_id = uuid.uuid5(uuid.NAMESPACE_URL, f"{delivery_id}/{job_type}/{repo_id}")
    return Job(str(job_id), job_type, installation_id, repo_id, payload, delivery_id)
