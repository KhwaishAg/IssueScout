"""Turn an issue into a search query (SRS 4.5 step 2; FR-RET-07, FR-RET-10, FR-RET-11).

An issue is not a good query as written: templates add headings such as "Describe the bug"
that match template files, and the useful clues (a file path, a function name, an error
message) are buried in prose. This module removes the noise and pulls the clues out. It is
plain string processing: no model, so the same issue always gives the same query.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

# Headings that issue templates add. Only the heading line is removed, never what follows.
_TEMPLATE_HEADINGS = (
    "describe the bug",
    "bug description",
    "description",
    "to reproduce",
    "steps to reproduce",
    "how to reproduce",
    "reproduction",
    "steps/code to reproduce",
    "expected behavior",
    "expected behaviour",
    "expected result",
    "expected results",
    "actual behavior",
    "actual behaviour",
    "actual result",
    "actual results",
    "current behavior",
    "additional context",
    "screenshots",
    "versions",
    "version",
    "environment",
    "your environment",
    "system information",
    "checklist",
    "is your feature request related to a problem",
    "is your feature request related to a problem? please describe",
    "describe the solution you'd like",
    "describe alternatives you've considered",
    "minimal code sample",
    "what happened",
    "what did you expect",
    "what did you expect to happen",
    "summary",
    "problem",
)
# Placeholder sentences templates ship with and people forget to delete.
_BOILERPLATE = (
    "a clear and concise description of",
    "add any other context about the problem here",
    "if applicable, add screenshots",
    "thanks for taking the time",
    "please complete the following information",
)

_FENCE = re.compile(r"(```.*?(?:```|\Z))", re.DOTALL)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)|<img\b[^>]*>", re.IGNORECASE)
_CHECKBOX = re.compile(r"^\s*[-*]\s*\[[ xX]?\]")
_HEADING_MARKS = re.compile(r"^[\s#*_>]+|[\s#*_:?]+$")

_EXTENSIONS = (
    "py|pyx|pxd|pyi|js|jsx|ts|tsx|java|go|rs|rb|c|h|cc|cpp|hpp|yaml|yml|toml|cfg|ini|json|sql"
)
_PATH = re.compile(rf"(?:[\w.\-~]+[/\\])*[\w\-]+\.(?:{_EXTENSIONS})(?![\w])")
_FRAME = re.compile(r'File "([^"]+)", line \d+(?:, in (\S+))?')
_BACKTICKED = re.compile(r"`([^`\n]{2,80})`")
_ERROR = re.compile(r"\b[A-Za-z_][\w.]*(?:Error|Exception|Warning)\b(?::[^\n`]{0,150})?")
_QUOTED = re.compile(r"\"([^\"\n]{8,120})\"")
_SNAKE = re.compile(r"\b_*[A-Za-z][A-Za-z0-9]*_\w+\b|\b_+[A-Za-z]\w+\b")
_CAMEL = re.compile(r"\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]*)+\b|\b[a-z]+[A-Z][A-Za-z0-9]*\b")
_CALL = re.compile(r"\b([A-Za-z_][\w.]*)\(")
_TESTS = re.compile(r"\b(?:tests?|testing|pytest|unittest|conftest)\b|\btest_\w+", re.IGNORECASE)

BODY_CHARS = 1500  # FR-RET-10
TRACE_LINES = 12  # lines kept from the end of a stack trace
MAX_CLUES = 40


@dataclass(frozen=True)
class BuiltQuery:
    text: str  # cleaned and, if long, truncated: what the dense model and reranker read
    keyword_text: str  # cleaned, never truncated: what keyword search reads
    paths: tuple[str, ...]  # file paths mentioned in the issue
    identifiers: tuple[str, ...]
    errors: tuple[str, ...]  # error lines and quoted strings
    mentions_tests: bool

    @property
    def clue_text(self) -> str:
        """The extracted clues, given extra weight in keyword search."""
        return "\n".join((*self.paths, *self.identifiers, *self.errors))


def _is_template_line(line: str) -> bool:
    stripped = line.strip()
    if _CHECKBOX.match(stripped):
        return True
    lowered = stripped.lower()
    if any(phrase in lowered for phrase in _BOILERPLATE):
        return True
    marked = stripped.startswith(("#", "**", "__")) or stripped.endswith(":")
    return marked and _HEADING_MARKS.sub("", lowered) in _TEMPLATE_HEADINGS


def clean(text: str) -> str:
    """Remove HTML comments, images and template lines. Code blocks are left untouched."""
    text = _HTML_COMMENT.sub("", text.replace("\r\n", "\n"))
    parts = _FENCE.split(text)
    for i in range(0, len(parts), 2):  # even parts are outside code fences
        prose = _IMAGE.sub("", parts[i])
        parts[i] = "\n".join(ln for ln in prose.split("\n") if not _is_template_line(ln))
    return re.sub(r"\n{3,}", "\n\n", "".join(parts)).strip()


def _unique(items: Sequence[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(i.strip() for i in items if i.strip()))[:MAX_CLUES]


def extract_paths(text: str) -> tuple[str, ...]:
    """File paths named in the text, including those in stack frames and links."""
    found = [m.group(1) for m in _FRAME.finditer(text)] + _PATH.findall(text)
    return _unique([p.replace("\\", "/") for p in found])


def extract_identifiers(text: str) -> tuple[str, ...]:
    found: list[str] = []
    for backticked in _BACKTICKED.findall(text):
        if " " not in backticked:
            found.append(backticked.rstrip("()"))
    found += [m.group(2) for m in _FRAME.finditer(text) if m.group(2)]
    found += _CALL.findall(text)
    found += _SNAKE.findall(text)
    found += _CAMEL.findall(text)
    return _unique([f for f in found if len(f) > 2 and f != "<module>"])


def extract_errors(text: str) -> tuple[str, ...]:
    return _unique(_ERROR.findall(text) + _QUOTED.findall(text))


def stack_trace_tail(text: str, lines: int = TRACE_LINES) -> str:
    """The last lines of the last stack trace: the frames nearest the failure."""
    rows = text.split("\n")
    frames = [i for i, row in enumerate(rows) if _FRAME.search(row)]
    if not frames:
        return ""
    end = frames[-1] + 1
    # Take the source line under the last frame and the exception line after it.
    while end < len(rows) and end <= frames[-1] + 4 and rows[end].strip() not in ("", "```"):
        end += 1
    # Start at a frame line, so prose above the trace is never pulled in.
    start = min(i for i in frames if i >= end - lines)
    return "\n".join(rows[start:end])


def truncate(text: str, body_chars: int = BODY_CHARS) -> str:
    """FR-RET-10: keep the title, the first part of the body and the end of any stack trace."""
    title, _, body = text.partition("\n")
    if len(body) <= body_chars:
        return text
    head = body[:body_chars]
    tail = stack_trace_tail(body)
    if tail and tail not in head:
        return f"{title}\n{head}\n...\n{tail}"
    return f"{title}\n{head}"


def build_query(issue: str) -> BuiltQuery:
    """``issue`` is the title on the first line followed by the body."""
    cleaned = clean(issue) or issue.strip()
    paths = extract_paths(cleaned)
    return BuiltQuery(
        text=truncate(cleaned),
        keyword_text=cleaned,
        paths=paths,
        identifiers=extract_identifiers(cleaned),
        errors=extract_errors(cleaned),
        mentions_tests=bool(_TESTS.search(cleaned)) or any("test" in p.lower() for p in paths),
    )


def match_paths(mentioned: Sequence[str], repo_paths: Sequence[str], limit: int = 5) -> list[str]:
    """Repository files that the mentioned paths refer to.

    A mention matches if it equals a repository path, is a longer form of it (an installed
    location such as ``/usr/lib/site-packages/pkg/mod.py``, or a URL), or is its tail
    (``pkg/mod.py`` for ``src/pkg/mod.py``). A mention that fits more than three files,
    such as a bare ``__init__.py``, says nothing and is ignored.
    """
    matched: dict[str, None] = {}
    for mention in mentioned:
        mention = mention.lstrip("./")
        exact = [p for p in repo_paths if p == mention]
        # Prefer the longest repository path contained in the mention.
        inside = sorted(
            (p for p in repo_paths if "/" in p and mention.endswith("/" + p)),
            key=len,
            reverse=True,
        )[:1]
        tails = [p for p in repo_paths if p.endswith("/" + mention)]
        candidates = exact or inside or tails
        if not candidates and "/" in mention:
            # Installed layouts differ from the repository's: fall back to "dir/file".
            short = "/".join(mention.split("/")[-2:])
            candidates = [p for p in repo_paths if p == short or p.endswith("/" + short)]
        if 0 < len(candidates) <= 3:
            for path in sorted(candidates):
                matched.setdefault(path, None)
    return list(matched)[:limit]
