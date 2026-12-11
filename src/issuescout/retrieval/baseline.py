"""Baseline retrieval: one signal (sparse or dense), chunks rolled up to files.

This is the A0-A2 baseline of the ablation (SRS 10.5). It deliberately does nothing clever:
fusion, reranking, the SRS 4.5 file score and history all arrive in Phase 2, so their gain
can be measured against this.
"""

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Literal

import structlog

from issuescout.indexing.dense import DenseEncoder
from issuescout.indexing.pipeline import load_termstats
from issuescout.indexing.sparse import SparseVector, sparse_query_vector
from issuescout.retrieval.query import BuiltQuery, build_query, match_paths
from issuescout.retrieval.rerank import Reranker, rerank_hits
from issuescout.settings import Settings
from issuescout.storage.qdrant import Hit, QdrantClient, list_paths, search_code

log = structlog.get_logger()

# The five retrieval modes of FR-RET-04. The last two arrive with the reranker (P2.2) and
# history (P2.4); asking for them before then is an explicit error, not a silent fallback.
Mode = Literal["sparse", "dense", "hybrid", "hybrid_rerank", "full"]
IMPLEMENTED_MODES = ("sparse", "dense", "hybrid", "hybrid_rerank")


@dataclass(frozen=True)
class SymbolRef:
    symbol: str
    kind: str
    start_line: int
    end_line: int
    score: float


@dataclass(frozen=True)
class RankedFile:
    path: str
    score: float  # the best chunk score in the file
    symbols: tuple[SymbolRef, ...]


def rank_files(hits: Sequence[Hit], max_symbols: int) -> list[RankedFile]:
    """Group chunk hits by file. A file scores as its best chunk; ties break on path.

    Each file keeps its best ``max_symbols`` distinct symbols (FR-RET-08). Windows of one
    split function count as a single symbol, represented by the highest-scoring window.
    Ranking is deterministic for a given hit list (FR-RET-12).
    """
    by_file: dict[str, list[Hit]] = {}
    for hit in hits:
        by_file.setdefault(hit.path, []).append(hit)

    ranked: list[RankedFile] = []
    for path, file_hits in by_file.items():
        best_first = sorted(file_hits, key=lambda h: (-h.score, h.start_line, h.symbol))
        symbols: list[SymbolRef] = []
        seen: set[str] = set()
        for h in best_first:
            if h.symbol in seen:
                continue
            seen.add(h.symbol)
            symbols.append(SymbolRef(h.symbol, h.kind, h.start_line, h.end_line, h.score))
            if len(symbols) == max_symbols:
                break
        ranked.append(RankedFile(path, best_first[0].score, tuple(symbols)))
    return sorted(ranked, key=lambda f: (-f.score, f.path))


def retrieve_hits(
    query: str,
    *,
    client: QdrantClient,
    repo_id: int,
    index_version: int,
    mode: Mode,
    settings: Settings,
    encoder: DenseEncoder | None = None,
    reranker: Reranker | None = None,
    exclude_tests: bool = False,
    collection: str | None = None,
    use_query_builder: bool = False,
    degraded: list[str] | None = None,
) -> list[Hit]:
    """Retrieve chunks in the requested mode, best first.

    ``sparse`` and ``dense`` use one signal, ``hybrid`` fuses both (FR-RET-02), and
    ``hybrid_rerank`` rescores the top ``rerank_depth`` fused chunks with a cross-encoder
    (FR-RET-03). History is a later stage and is refused until it exists.

    With ``use_query_builder`` the issue is cleaned first, extracted clues weigh more in
    keyword search, test files are left out unless the issue talks about tests
    (FR-RET-11), and files the issue names are always candidates (FR-RET-07).

    Pass a list as ``degraded`` to survive a failing or slow model (FR-RET-13): the
    stage is skipped and its name ("encoder" or "reranker") is added to the list.
    Without it, failures raise, so a benchmark can never silently measure less than
    it claims to.
    """
    if mode not in IMPLEMENTED_MODES:
        raise NotImplementedError(f"retrieval mode {mode!r} is not built yet")
    if mode == "hybrid_rerank" and reranker is None:
        raise ValueError("hybrid_rerank mode needs a reranker")
    if mode != "sparse" and encoder is None:
        raise ValueError(f"{mode} mode needs an encoder")
    collection = collection or settings.qdrant_collection
    built: BuiltQuery | None = build_query(query) if use_query_builder else None
    text = built.text if built else query
    if built:
        exclude_tests = exclude_tests or not built.mentions_tests

    dense: list[float] | None = None
    sparse: SparseVector | None = None
    if mode != "sparse":
        assert encoder is not None
        prefixed = settings.embedding_query_prefix + text
        vector = _stage(
            "encoder",
            lambda: encoder.encode([prefixed])[0],
            settings.encode_timeout_seconds,
            degraded,
        )
        dense = None if vector is None else [float(x) for x in vector]
    # Keyword search is also the fallback when the query cannot be embedded.
    if mode != "dense" or dense is None:
        # IDF comes from this repository's own statistics, not from the collection (see
        # indexing/termstats.py), so the ranking cannot depend on what else is indexed.
        termstats = load_termstats(settings, client, repo_id, collection, index_version)
        sparse = (
            sparse_query_vector(
                built.keyword_text, termstats.idf, built.clue_text, settings.query_term_boost
            )
            if built
            else sparse_query_vector(query, termstats.idf)
        )
    limit = {
        "dense": settings.dense_top_k,
        "sparse": settings.sparse_top_k,
        "hybrid": settings.fused_top_k,
        "hybrid_rerank": settings.fused_top_k,
    }[mode]

    def search(limit: int, paths: list[str] | None = None) -> list[Hit]:
        return search_code(
            client,
            repo_id=repo_id,
            index_version=index_version,
            dense=dense,
            sparse=sparse,
            limit=limit,
            candidates=max(settings.dense_top_k, settings.sparse_top_k),
            # A file the issue names is wanted even if it is a test file.
            exclude_tests=exclude_tests and paths is None,
            paths=paths,
            collection=collection,
        )

    hits = search(limit)
    named: list[Hit] = []
    if built and built.paths:
        indexed = list_paths(
            client, repo_id=repo_id, index_version=index_version, collection=collection
        )
        wanted = match_paths(built.paths, indexed)
        # The best chunk of each named file, searched one file at a time so that a large
        # file cannot crowd out the others.
        named = [h for path in wanted for h in search(1, [path])]

    if mode == "hybrid_rerank":
        assert reranker is not None
        shortlist = hits[: settings.rerank_depth]
        shortlist += _missing_files(named, shortlist)
        reranked = _stage(
            "reranker",
            lambda: rerank_hits(text, shortlist, reranker, len(shortlist)),
            settings.rerank_timeout_seconds,
            degraded,
        )
        if reranked is not None:
            return reranked
    # Without a reranker there is no comparable score for a promoted chunk, so it goes
    # after everything search itself returned.
    floor = min((h.score for h in hits), default=0.0)
    extra = _missing_files(named, hits)
    return hits + [replace(h, score=floor - (i + 1) * 1e-6) for i, h in enumerate(extra)]


def _stage[T](
    name: str, run: Callable[[], T], timeout: float, degraded: list[str] | None
) -> T | None:
    """Run a model stage. With ``degraded``, a failure or timeout returns None.

    A Python thread cannot be killed, so a stage that times out is abandoned and finishes
    in the background; its result is ignored.
    """
    if degraded is None:
        return run()
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        return pool.submit(run).result(timeout=timeout)
    except Exception as exc:  # any model failure means: carry on without it
        log.warning("retrieval_degraded", stage=name, error=type(exc).__name__)
        degraded.append(name)
        return None
    finally:
        pool.shutdown(wait=False)


def _missing_files(named: Sequence[Hit], present: Sequence[Hit]) -> list[Hit]:
    paths = {h.path for h in present}
    return [h for h in named if h.path not in paths]


def rank_functions(hits: Sequence[Hit]) -> list[str]:
    """``path::symbol`` of each function or method hit, best score first, no repeats.

    Class headers, module chunks and line windows are not functions, so they are skipped.
    Windows of one split function share a symbol and count once. Same name format as the
    gold functions of the evaluation, so the two lists compare directly.
    """
    ordered = sorted(hits, key=lambda h: (-h.score, h.path, h.start_line))
    seen: dict[str, None] = {}
    for h in ordered:
        if h.kind in ("function", "method"):
            seen.setdefault(f"{h.path}::{h.symbol}", None)
    return list(seen)


def search_files(
    query: str,
    *,
    client: QdrantClient,
    repo_id: int,
    index_version: int,
    mode: Mode,
    settings: Settings,
    encoder: DenseEncoder | None = None,
    reranker: Reranker | None = None,
    exclude_tests: bool = False,
    collection: str | None = None,
    use_query_builder: bool = False,
) -> list[RankedFile]:
    """Retrieve chunks with one signal and return ranked files."""
    hits = retrieve_hits(
        query,
        client=client,
        repo_id=repo_id,
        index_version=index_version,
        mode=mode,
        settings=settings,
        encoder=encoder,
        reranker=reranker,
        exclude_tests=exclude_tests,
        collection=collection,
        use_query_builder=use_query_builder,
    )
    return rank_files(hits, settings.max_symbols_per_file)
