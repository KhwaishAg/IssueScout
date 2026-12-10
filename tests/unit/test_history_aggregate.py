"""P2.4: the SRS 4.5 file score and the history index, including the leakage rules."""

import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from issuescout.evaluation.gitstore import RepoMirror
from issuescout.indexing.dense import Vector
from issuescout.retrieval.aggregate import aggregate_files, relevance
from issuescout.retrieval.history import HistoryIndex, HistoryItem, Neighbour, file_history
from issuescout.settings import Settings
from issuescout.storage.qdrant import Hit

SETTINGS = Settings(_env_file=None, agg_alpha=0.1, history_beta=0.15)


def hit(path: str, score: float, symbol: str = "f", line: int = 1) -> Hit:
    return Hit(score, path, f"{path}.{symbol}", "function", line, line + 1, "x", False, 1, 1)


def test_file_score_is_best_plus_credit_plus_history() -> None:
    hits = [hit("a.py", 1.0, "one"), hit("a.py", 0.5, "two"), hit("a.py", 0.4, "three"),
            hit("a.py", 0.3, "four"), hit("b.py", 0.8)]  # fmt: skip
    files = aggregate_files(hits, SETTINGS, logits=False, history={"b.py": 0.9})
    scores = {f.path: f.score for f in files}
    assert scores["a.py"] == pytest.approx(1.0 + 0.1 * (0.5 + 0.4))  # fourth chunk ignored
    assert scores["b.py"] == pytest.approx(0.8 + 0.15 * 0.9)


def test_history_can_change_the_order_but_adds_no_new_file() -> None:
    hits = [hit("a.py", 1.0), hit("b.py", 0.95)]
    files = aggregate_files(hits, SETTINGS, logits=False, history={"b.py": 1.0, "zzz.py": 1.0})
    assert [f.path for f in files] == ["b.py", "a.py"]


def test_negative_reranker_scores_do_not_punish_extra_matches() -> None:
    hits = [hit("many.py", -2.0, "one"), hit("many.py", -3.0, "two"), hit("single.py", -2.0)]
    files = aggregate_files(hits, SETTINGS, logits=True)
    assert [f.path for f in files] == ["many.py", "single.py"]
    assert all(0 <= r <= 1 for r in relevance([hit("a", -900.0), hit("a", 900.0)], logits=True))


class WordEncoder:
    """Unit vector over three words, so similarity is predictable."""

    model_id = "words@test"
    words = ("timeout", "socket", "parser")

    def encode(self, texts: Sequence[str]) -> list[Vector]:
        out = []
        for t in texts:
            v = np.array([t.lower().count(w) for w in self.words], dtype=np.float32)
            out.append(v / (np.linalg.norm(v) or 1.0))
        return out


def item(item_id: str, created: str, text: str, repo: str = "o/r", files=("a.py",)) -> HistoryItem:  # type: ignore[no-untyped-def]
    return HistoryItem(item_id, repo, created, text, tuple(files))


ITEMS = [
    item("old", "2020-01-01T00:00:00Z", "socket timeout"),
    item("same-time", "2021-01-01T00:00:00Z", "socket timeout"),
    item("newer", "2022-01-01T00:00:00Z", "socket timeout"),
    item("other-repo", "2020-01-01T00:00:00Z", "socket timeout", repo="o/other"),
    item("self", "2019-01-01T00:00:00Z", "socket timeout"),
    item("unrelated", "2020-01-01T00:00:00Z", "parser"),
]


def find(**kw: Any) -> list[Neighbour]:
    args: dict[str, Any] = {
        "repo": "o/r",
        "before": "2021-01-01T00:00:00Z",
        "exclude_id": "self",
        "floor": 0.5,
    }
    return HistoryIndex(ITEMS, WordEncoder()).similar("socket timeout", **{**args, **kw})


def test_no_history_item_is_as_new_as_its_instance() -> None:
    """FR-EVL-06: only older issues of the same repository, never the instance itself."""
    assert [n.item.item_id for n in find()] == ["old"]


def test_items_below_the_similarity_floor_are_dropped() -> None:
    assert [n.item.item_id for n in find(floor=0.0)] == ["old", "unrelated"]


def test_an_item_whose_fix_is_not_accepted_is_skipped() -> None:
    assert find(accept=lambda i: i.item_id != "old") == []


def test_a_file_takes_its_most_similar_issue() -> None:
    neighbours = [Neighbour(ITEMS[0], 0.7), Neighbour(ITEMS[2], 0.9)]
    assert file_history(neighbours) == {"a.py": 0.9}


def _git(cwd: Path, *args: str) -> str:
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false", *args]
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def test_a_fix_counts_only_at_commits_that_already_contain_it(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    source = tmp_path / "m.py"
    source.write_bytes(b"def f():\n    return 1\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "bug")
    before = _git(tmp_path, "rev-parse", "HEAD")
    source.write_bytes(b"def f():\n    return 2\n")
    patch = _git(tmp_path, "diff") + "\n"
    _git(tmp_path, "commit", "-qam", "fix")
    after = _git(tmp_path, "rev-parse", "HEAD")
    mirror = RepoMirror(tmp_path / ".git")
    assert mirror.contains_patch(after, patch)
    assert not mirror.contains_patch(before, patch)
