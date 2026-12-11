"""The comment the bot posts."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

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
    reasons: Mapping[str, str] = field(default_factory=dict)  # path -> verified sentence
    starting_point: Sequence[str] = ()


def marker(response_id: str) -> str:
    """Hidden in every comment, so a retried job finds the comment it already posted."""
    return f"<!-- issuescout:{response_id} -->"


def render(data: CommentData) -> str:
    lines = [marker(data.response_id), "**Likely places to look**", ""]
    for i, f in enumerate(data.files, 1):
        reason = data.reasons.get(f.path)
        lines.append(f"{i}. `{f.path}`" + (f": {reason}" if reason else ""))
    if data.starting_point:
        lines += ["", "**Starting point (a hypothesis)**", "", " ".join(data.starting_point)]
    return "\n".join(lines) + "\n"
