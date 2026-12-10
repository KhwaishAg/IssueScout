"""P2.2: the reranking stage, with a fake cross-encoder (no model download)."""

from collections.abc import Sequence

import pytest

from issuescout.retrieval.rerank import TimedReranker, rerank_hits, rerank_text
from issuescout.storage.qdrant import Hit


def make_hit(path: str, score: float = 0.5, start_line: int = 1, text: str = "") -> Hit:
    return Hit(
        score=score,
        path=path,
        symbol=f"{path}::f",
        kind="function",
        start_line=start_line,
        end_line=start_line + 1,
        text=text or f"body of {path}",
        is_test=False,
        repo_id=1,
        index_version=1,
    )


class FakeReranker:
    """Scores a candidate by a number looked up from its path."""

    model_id = "fake@test"

    def __init__(self, scores: dict[str, float]) -> None:
        self.scores = scores
        self.seen: list[str] = []

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        self.seen = list(texts)
        return [self.scores[t.split("\n", 1)[0]] for t in texts]


def test_hits_are_reordered_by_the_reranker_score() -> None:
    hits = [make_hit("a.py", 0.9), make_hit("b.py", 0.8), make_hit("c.py", 0.7)]
    ranked = rerank_hits("q", hits, FakeReranker({"a.py": 1, "b.py": 3, "c.py": 2}), depth=3)
    assert [h.path for h in ranked] == ["b.py", "c.py", "a.py"]
    assert [h.score for h in ranked] == [3, 2, 1]


def test_only_the_first_depth_hits_are_scored_and_returned() -> None:
    hits = [make_hit("a.py"), make_hit("b.py"), make_hit("c.py")]
    fake = FakeReranker({"a.py": 1, "b.py": 2})
    ranked = rerank_hits("q", hits, fake, depth=2)
    assert [h.path for h in ranked] == ["b.py", "a.py"]
    assert len(fake.seen) == 2


def test_equal_scores_are_ordered_by_location() -> None:
    hits = [make_hit("b.py"), make_hit("a.py", start_line=9), make_hit("a.py", start_line=2)]
    ranked = rerank_hits("q", hits, FakeReranker({"a.py": 1, "b.py": 1}), depth=3)
    assert [(h.path, h.start_line) for h in ranked] == [("a.py", 2), ("a.py", 9), ("b.py", 1)]


def test_the_reranker_sees_path_symbol_and_code() -> None:
    text = rerank_text(make_hit("a.py", text="def f(): pass"))
    assert text == "a.py\na.py::f\ndef f(): pass"


def test_no_hits_means_the_model_is_not_called() -> None:
    fake = FakeReranker({})
    assert rerank_hits("q", [], fake, depth=30) == []
    assert fake.seen == []


def test_a_wrong_number_of_scores_is_an_error() -> None:
    class Short(FakeReranker):
        def score(self, query: str, texts: Sequence[str]) -> list[float]:
            return [1.0]

    with pytest.raises(ValueError, match="one score per candidate"):
        rerank_hits("q", [make_hit("a.py"), make_hit("b.py")], Short({}), depth=2)


def test_timing_wrapper_passes_scores_through() -> None:
    timed = TimedReranker(FakeReranker({"a.py": 4}))
    assert timed.score("q", ["a.py\nx"]) == [4]
    assert timed.model_id == "fake@test"
    assert timed.last_seconds >= 0
