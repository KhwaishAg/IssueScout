"""The posted comment (P3.10)."""

import re
from dataclasses import replace
from pathlib import Path

from issuescout.rendering.comment import CommentData, marker, permalink, render
from issuescout.retrieval.baseline import RankedFile, SymbolRef
from issuescout.storage.qdrant import IssueHit

SNAPSHOTS = Path(__file__).parent / "snapshots"
SHA = "0123456789abcdef0123456789abcdef01234567"


def ranked(path: str, *symbols: tuple[str, int, int]) -> RankedFile:
    refs = tuple(SymbolRef(name, "function", start, end, 1.0) for name, start, end in symbols)
    return RankedFile(path, 1.0, refs)


def past(number: int, title: str, pr: int | None) -> IssueHit:
    return IssueHit(0.8, number, title, pr, ("src/retry.py",), "")


FULL = CommentData(
    repo="owner/name",
    commit_sha=SHA,
    files=[
        ranked("src/retry.py", ("compute_backoff", 10, 24), ("Retry.sleep", 40, 51)),
        ranked("src/session.py", ("send_request", 3, 9)),
    ],
    similar=[past(12, "Retry waits too long", 15), past(7, "Timeout ignored", None)],
    confidence="high",
    response_id="abc123",
    reasons={"src/retry.py": "May ignore the maximum delay."},
    starting_point=("Check compute_backoff first.", "It may not read max_delay."),
)


def assert_snapshot(name: str, text: str) -> None:
    """Compare with the saved copy. After an intended change, delete the file and rerun."""
    path = SNAPSHOTS / name
    if not path.exists():
        SNAPSHOTS.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    assert text == path.read_text(encoding="utf-8")


def test_snapshot_of_a_full_comment() -> None:
    assert_snapshot("comment_full.md", render(FULL))


def test_snapshot_without_prose_or_history() -> None:
    plain = replace(FULL, similar=[], reasons={}, starting_point=(), confidence="medium")
    assert_snapshot("comment_files_only.md", render(plain))


def test_the_parts_come_in_order_with_a_hidden_marker() -> None:
    body = render(FULL)
    assert body.startswith(marker("abc123"))
    order = ["Where to start", "Similar past issues", "Starting point (hypothesis)", "Confidence"]
    positions = [body.index(part) for part in order]
    assert positions == sorted(positions)


def test_every_code_link_is_pinned_to_the_indexed_commit() -> None:
    links = re.findall(r"\((https://[^)]*/blob/[^)]*)\)", render(FULL))
    assert len(links) == 3  # one per symbol shown
    assert all(f"/blob/{SHA}/" in link and re.search(r"#L\d+-L\d+$", link) for link in links)


def test_paths_with_spaces_or_brackets_still_make_working_links() -> None:
    assert permalink("o/n", SHA, "a b/(c).py", 1, 2).endswith("/a%20b/%28c%29.py#L1-L2")


def test_an_old_issue_title_cannot_mention_anyone_or_add_a_link() -> None:
    nasty = past(3, "@everyone [click](https://evil.example) <img src=x> now", None)
    body = render(replace(FULL, similar=[nasty]))
    assert "@" not in body
    assert "evil.example" not in body
    assert "<img" not in body


def long_comment(files: int, similar: int, reason: str) -> CommentData:
    names = [f"src/package/module_with_a_long_name_{i}.py" for i in range(files)]
    return replace(
        FULL,
        files=[ranked(n, ("first", 1, 2), ("second", 3, 4), ("third", 5, 6)) for n in names],
        similar=[past(i, "A fairly long title " * 4, i + 100) for i in range(1, similar + 1)],
        reasons=dict.fromkeys(names, reason),
    )


def test_tc19_similar_issues_are_dropped_before_files() -> None:
    data = long_comment(files=5, similar=3, reason="x" * 220)
    body = render(data)
    assert len(body) <= 4000
    assert "module_with_a_long_name_4.py" in body
    assert body.count("fixed by") < 3


def test_tc19_then_the_lowest_ranked_files_are_dropped() -> None:
    body = render(long_comment(files=12, similar=3, reason="x" * 200))
    assert len(body) <= 4000
    assert "Similar past issues" not in body
    assert "module_with_a_long_name_0.py" in body
    assert "module_with_a_long_name_11.py" not in body
    assert "Confidence: high" in body  # the footer survives
