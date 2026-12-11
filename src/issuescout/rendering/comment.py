"""The comment the bot posts (SRS 7.8).

A pure function from data to Markdown. Every link is built here from the repository name,
the indexed commit and paths that came out of the index; nothing the language model or an
issue author wrote can become a link or a mention (NFR-SEC-08, FR-CMT-06).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from urllib.parse import quote

from issuescout.generation.generator import clean
from issuescout.retrieval.baseline import RankedFile
from issuescout.retrieval.confidence import Confidence
from issuescout.storage.qdrant import IssueHit

GITHUB = "https://github.com"
MAX_CHARS = 4000  # FR-CMT-04
MAX_TITLE_CHARS = 80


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


def permalink(repo: str, commit: str, path: str, start: int, end: int) -> str:
    """A link to exact lines at a fixed commit, so it stays right after later pushes."""
    return f"{GITHUB}/{repo}/blob/{commit}/{quote(path)}#L{start}-L{end}"


def _code(text: str) -> str:
    """Inline code. GitHub does not turn an @ inside it into a mention."""
    return "`" + text.replace("`", "").replace("\n", " ") + "`"


def _title(text: str) -> str:
    """Someone else's issue title, made harmless."""
    for symbol in "[]`*_|":
        text = text.replace(symbol, "")
    text = clean(text)
    return text if len(text) <= MAX_TITLE_CHARS else text[: MAX_TITLE_CHARS - 3] + "..."


def _file_lines(data: CommentData, number: int, ranked: RankedFile) -> list[str]:
    line = f"{number}. {_code(ranked.path)}"
    if reason := data.reasons.get(ranked.path):
        line += f": {reason}"
    symbols = ", ".join(
        f"[{_code(s.symbol)}]"
        f"({permalink(data.repo, data.commit_sha, ranked.path, s.start_line, s.end_line)})"
        for s in ranked.symbols
    )
    return [line, f"   Look at {symbols}"]


def _similar_line(repo: str, hit: IssueHit) -> str:
    line = f"- [#{hit.number}]({GITHUB}/{repo}/issues/{hit.number}) {_title(hit.title)}"
    if hit.fix_pr_number:
        line += f" (fixed by [#{hit.fix_pr_number}]({GITHUB}/{repo}/pull/{hit.fix_pr_number}))"
    return line


def _build(data: CommentData, files: int, similar: int, with_starting_point: bool) -> str:
    lines = [
        marker(data.response_id),
        "### Where to start",
        "",
        "Places worth investigating. None of them is a confirmed cause.",
        "",
    ]
    for number, ranked in enumerate(data.files[:files], 1):
        lines += _file_lines(data, number, ranked)
    if similar:
        lines += ["", "### Similar past issues", ""]
        lines += [_similar_line(data.repo, hit) for hit in data.similar[:similar]]
    if with_starting_point and data.starting_point:
        lines += ["", "### Starting point (hypothesis)", "", " ".join(data.starting_point)]
    commit = f"[`{data.commit_sha[:7]}`]({GITHUB}/{data.repo}/commit/{data.commit_sha})"
    lines += [
        "",
        "---",
        f"<sub>Confidence: {data.confidence} · Code as of {commit} · "
        "Was this useful? React with 👍 or 👎.</sub>",
    ]
    return "\n".join(lines) + "\n"


def render(data: CommentData) -> str:
    """The comment, cut to fit: similar issues go first, then the lowest-ranked files."""
    files, similar = len(data.files), len(data.similar)
    body = _build(data, files, similar, True)
    while len(body) > MAX_CHARS and similar:
        similar -= 1
        body = _build(data, files, similar, True)
    while len(body) > MAX_CHARS and files > 1:
        files -= 1
        body = _build(data, files, similar, True)
    if len(body) > MAX_CHARS:  # only possible with absurdly long paths
        body = _build(data, files, similar, False)
    return body[:MAX_CHARS]
