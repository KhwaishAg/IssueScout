"""Similar past issues and the files their fixes changed (SRS 4.5 step 5; FR-RET-06).

If a new issue reads like an old one, the files that fixed the old one are good guesses.
The index here is in memory, which is all the benchmark needs (a few hundred items per
repository); the live service stores closed issues in Qdrant from Phase 3.

Leakage is the danger: a past issue must really be past. ``similar`` therefore requires
the caller to say when the new issue was filed, and drops everything not strictly older,
as well as the issue itself.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np

from issuescout.indexing.dense import DenseEncoder, EmbeddingCache, Vector, embed_texts
from issuescout.retrieval.query import build_query


@dataclass(frozen=True)
class HistoryItem:
    item_id: str
    repo: str
    created_at: str  # ISO 8601, UTC, so plain string comparison orders them
    text: str  # the old issue's title and body
    files: tuple[str, ...]  # files its fix changed
    patch: str = ""  # the fix; the benchmark uses it to prove the fix was already merged


@dataclass(frozen=True)
class Neighbour:
    item: HistoryItem
    similarity: float


class HistoryIndex:
    def __init__(
        self,
        items: Sequence[HistoryItem],
        encoder: DenseEncoder,
        cache: EmbeddingCache | None = None,
    ) -> None:
        self.items = list(items)
        self.encoder = encoder
        self.cache = cache
        self._vectors: dict[str, Vector] = {}

    def _vectors_for(self, items: Sequence[HistoryItem]) -> list[Vector]:
        missing = [i for i in items if i.item_id not in self._vectors]
        texts = [build_query(i.text).text for i in missing]
        encoded = (
            embed_texts(texts, self.encoder, self.cache)
            if self.cache is not None
            else self.encoder.encode(texts)
        )
        self._vectors.update(zip((i.item_id for i in missing), encoded, strict=True))
        return [self._vectors[i.item_id] for i in items]

    def similar(
        self,
        text: str,
        *,
        repo: str,
        before: str,
        exclude_id: str,
        floor: float,
        top_k: int = 10,
        accept: Callable[[HistoryItem], bool] | None = None,
    ) -> list[Neighbour]:
        """The most similar older issues of the same repository, best first.

        ``accept`` is an extra check applied from the best match downwards until ``top_k``
        pass; the benchmark uses it to require that the old fix is in the code searched.
        """
        eligible = [
            i
            for i in self.items
            if i.repo == repo and i.created_at < before and i.item_id != exclude_id
        ]
        if not eligible:
            return []
        query = self.encoder.encode([build_query(text).text])[0]
        scores = np.stack(self._vectors_for(eligible)) @ query  # unit vectors: cosine
        ranked = sorted(
            zip(eligible, (float(s) for s in scores), strict=True),
            key=lambda pair: (-pair[1], pair[0].item_id),
        )
        found: list[Neighbour] = []
        for item, similarity in ranked:
            if similarity < floor or len(found) == top_k:
                break
            if accept is None or accept(item):
                found.append(Neighbour(item, similarity))
        return found


def file_history(neighbours: Sequence[Neighbour]) -> dict[str, float]:
    """h_f of SRS 4.5: for each file, the highest similarity of an issue that changed it."""
    scores: dict[str, float] = {}
    for n in neighbours:
        for path in n.item.files:
            scores[path] = max(scores.get(path, 0.0), n.similarity)
    return scores
