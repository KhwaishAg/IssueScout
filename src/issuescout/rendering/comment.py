"""The comment the bot posts."""

from collections.abc import Sequence
from dataclasses import dataclass

from issuescout.retrieval.baseline import RankedFile
from issuescout.retrieval.confidence import Confidence
from issuescout.storage.qdrant import IssueHit


@dataclass(frozen=True)
class CommentData:
    repo: str  # owner/name
    commit_sha: str  # the indexed commit; links are pinned to it
    files: Sequence[RankedFile]
    similar: Sequence[IssueHit]
    confidence: Confidence
    response_id: str


def marker(response_id: str) -> str:
    """Hidden in every comment, so a retried job finds the comment it already posted."""
    return f"<!-- issuescout:{response_id} -->"


def render(data: CommentData) -> str:
    lines = [marker(data.response_id), "**Likely places to look**", ""]
    lines += [f"{i}. `{f.path}`" for i, f in enumerate(data.files, 1)]
    return "\n".join(lines) + "\n"
