"""The file score of SRS 4.5 (FR-RET-05, FR-RET-06).

    S(f) = best chunk + alpha * (next two best chunks) + beta * history

A file with one very relevant function should rank high; a file with several relevant
functions a little higher; a file that fixed a similar past issue higher still.

Chunk scores are first mapped into 0..1. This matters: the cross-encoder returns logits,
which are often negative, and adding a "credit" of negative scores would punish a file for
having more matches. A sigmoid turns each logit into a relevance between 0 and 1.
"""

import math
from collections.abc import Mapping, Sequence

from issuescout.retrieval.baseline import RankedFile, SymbolRef
from issuescout.settings import Settings
from issuescout.storage.qdrant import Hit


def relevance(hits: Sequence[Hit], logits: bool) -> list[float]:
    """Each hit's score mapped into 0..1, keeping the order.

    ``logits=True`` for cross-encoder scores. Otherwise scores are positive (fusion ranks,
    BM25, cosine) and are divided by the largest.
    """
    if logits:
        # Clamp so exp() cannot overflow on an extreme logit.
        return [1 / (1 + math.exp(-max(-50.0, min(50.0, h.score)))) for h in hits]
    top = max((h.score for h in hits), default=0.0)
    return [max(h.score, 0.0) / top if top > 0 else 0.0 for h in hits]


def aggregate_files(
    hits: Sequence[Hit],
    settings: Settings,
    *,
    logits: bool,
    history: Mapping[str, float] | None = None,
) -> list[RankedFile]:
    """Rank files by the SRS 4.5 score. ``history`` maps a path to its similarity h_f.

    History only raises files that search already found: a file with no matching code
    would have no symbol or line range to show for itself.
    """
    history = history or {}
    by_file: dict[str, list[tuple[float, Hit]]] = {}
    for score, hit in zip(relevance(hits, logits), hits, strict=True):
        by_file.setdefault(hit.path, []).append((score, hit))

    ranked: list[RankedFile] = []
    for path, scored in by_file.items():
        scored.sort(key=lambda s: (-s[0], s[1].start_line, s[1].symbol))
        total = (
            scored[0][0]
            + settings.agg_alpha * sum(s for s, _ in scored[1:3])
            + settings.history_beta * history.get(path, 0.0)
        )
        symbols: dict[str, SymbolRef] = {}
        for s, h in scored:
            if h.symbol not in symbols and len(symbols) < settings.max_symbols_per_file:
                symbols[h.symbol] = SymbolRef(h.symbol, h.kind, h.start_line, h.end_line, s)
        ranked.append(RankedFile(path, total, tuple(symbols.values())))
    return sorted(ranked, key=lambda f: (-f.score, f.path))
