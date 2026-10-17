"""Second-stage reranking with a cross-encoder (SRS 4.5 step 4; FR-RET-03).

Search (dense, sparse, fused) compares a query with each chunk separately: cheap, but it
cannot see how the two relate. A cross-encoder reads the query and one chunk together and
scores that pair directly, which is much more accurate and much slower, so it only runs
on the short list the fused search returned (``rerank_depth``, 30 by default).
"""

import time
from collections.abc import Sequence
from dataclasses import replace
from typing import Any, Protocol

import structlog

from issuescout.settings import Settings
from issuescout.storage.qdrant import Hit

log = structlog.get_logger()


class Reranker(Protocol):
    """Anything that scores (query, text) pairs; higher means more relevant."""

    @property
    def model_id(self) -> str:
        """Model name plus revision, recorded with every evaluation run."""
        ...

    def score(self, query: str, texts: Sequence[str]) -> list[float]: ...


class CrossEncoderReranker:
    """A sentence-transformers cross-encoder on CPU, loaded on first use."""

    def __init__(
        self,
        model_name: str,
        revision: str | None = None,
        max_length: int = 512,
        batch_size: int = 16,
    ) -> None:
        self.model_name = model_name
        self.revision = revision
        self.max_length = max_length
        self.batch_size = batch_size
        self._model: Any = None

    @classmethod
    def from_settings(cls, settings: Settings) -> "CrossEncoderReranker":
        return cls(
            settings.reranker_model,
            settings.reranker_revision,
            settings.reranker_max_length,
            settings.reranker_batch_size,
        )

    @property
    def model_id(self) -> str:
        return f"{self.model_name}@{self.revision or 'unpinned'}"

    def _load(self) -> Any:
        if self._model is None:
            from sentence_transformers import CrossEncoder

            started = time.perf_counter()
            # No trust_remote_code: a model repository's own Python would run on load.
            self._model = CrossEncoder(
                self.model_name,
                revision=self.revision,
                max_length=self.max_length,
                device="cpu",
                trust_remote_code=False,
            )
            log.info(
                "reranker_loaded",
                model=self.model_id,
                seconds=round(time.perf_counter() - started, 2),
            )
        return self._model

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        if not texts:
            return []
        model = self._load()
        scores = model.predict(
            [(query, text) for text in texts],
            batch_size=self.batch_size,
            show_progress_bar=False,
        )
        return [float(s) for s in scores]


def rerank_text(hit: Hit) -> str:
    """The chunk as the reranker sees it: path and symbol first, like the embedder."""
    return f"{hit.path}\n{hit.symbol}\n{hit.text}"


def rerank_hits(query: str, hits: Sequence[Hit], reranker: Reranker, depth: int) -> list[Hit]:
    """Rescore the first ``depth`` hits and return them best first.

    Hits past ``depth`` are dropped: the reranker only orders the short list it was given.
    Each returned hit carries the reranker's score. Equal scores are ordered by location
    so the result is deterministic (FR-RET-12).
    """
    shortlist = list(hits[:depth])
    if not shortlist:
        return []
    scores = reranker.score(query, [rerank_text(h) for h in shortlist])
    if len(scores) != len(shortlist):
        raise ValueError("the reranker must return one score per candidate")
    rescored = [replace(h, score=s) for h, s in zip(shortlist, scores, strict=True)]
    return sorted(rescored, key=lambda h: (-h.score, h.path, h.start_line, h.symbol))


class TimedReranker:
    """Wraps a reranker and remembers how long the last ``score`` call took (FR-EVL-13)."""

    def __init__(self, inner: Reranker) -> None:
        self.inner = inner
        self.last_seconds = 0.0

    @property
    def model_id(self) -> str:
        return self.inner.model_id

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        started = time.perf_counter()
        try:
            return self.inner.score(query, texts)
        finally:
            self.last_seconds = time.perf_counter() - started
