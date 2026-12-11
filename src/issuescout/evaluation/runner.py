"""Run one retrieval configuration over a prepared split (FR-EVL-02 to 04, 13, 14).

For each instance, once its repository's index sits at the instance's base commit, the
issue text is used as the query and the resulting file and function rankings are scored
against the gold labels. The runner measures retrieval quality, search latency and
indexing cost together, so one run is one complete, comparable record.
"""

import time
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace

from issuescout.evaluation.commit_sync import SyncStats
from issuescout.evaluation.configs import AblationConfig
from issuescout.evaluation.metrics import evaluate, mean, recall_at_k
from issuescout.evaluation.prepare import PreparedInstance, walk_split
from issuescout.evaluation.swebench import EvalInstance
from issuescout.indexing.dense import DenseEncoder, EmbeddingCache
from issuescout.indexing.pipeline import CLI_INDEX_VERSION, repo_id_for_name
from issuescout.retrieval.aggregate import aggregate_files
from issuescout.retrieval.baseline import rank_files, rank_functions, retrieve_hits
from issuescout.retrieval.confidence import signal
from issuescout.retrieval.rerank import Reranker, TimedReranker
from issuescout.settings import Settings
from issuescout.storage.qdrant import QdrantClient, count_points

SHOWN = 20  # ranked items kept per instance in the record


@dataclass(frozen=True)
class InstanceResult:
    instance_id: str
    repo: str
    gold_files: tuple[str, ...]
    gold_functions: tuple[str, ...]
    ranked_files: tuple[str, ...]  # best first, at most SHOWN
    ranked_functions: tuple[str, ...]
    gold_file_rank: int | None  # 1-based rank of the first gold file; None if not retrieved
    search_ms: float  # whole retrieval: query encoding, search and reranking
    rerank_ms: float | None  # the reranking stage alone; None when not reranked
    index_points: int  # chunks in the repository's index at this commit
    sync_mode: str
    confidence_signal: float | None = None  # set when the file score is used


@dataclass
class RunResult:
    config: AblationConfig
    split: str
    instances: list[InstanceResult] = field(default_factory=list)
    metrics: dict[str, float] = field(default_factory=dict)
    sample_size: int | None = None  # set when only a stratified sample was run
    per_repo: dict[str, dict[str, float]] = field(default_factory=dict)
    latency_ms: dict[str, float] = field(default_factory=dict)
    indexing: dict[str, float] = field(default_factory=dict)


def percentile(values: list[float], p: float) -> float:
    """Nearest-rank percentile (p in 0..100); simple and exact on small samples."""
    if not values:
        raise ValueError("no values")
    ordered = sorted(values)
    rank = max(1, -(-(int(p) * len(ordered)) // 100))  # integer ceil(p/100 * n), at least 1
    return ordered[min(rank, len(ordered)) - 1]


def score(instances: list[InstanceResult], function_level: bool = True) -> dict[str, float]:
    """Headline metrics: file-level Hit@1/5, Recall@10, MRR, nDCG@10, function Recall@10.

    ``function_level=False`` omits function recall: line-window chunking (A0) has no
    function chunks, so the metric is not applicable, and reporting 0.0 would be wrong.
    """
    metrics = evaluate([i.ranked_files for i in instances], [set(i.gold_files) for i in instances])
    with_functions = [i for i in instances if i.gold_functions]
    if function_level and with_functions:
        metrics["function_recall@10"] = mean(
            [recall_at_k(i.ranked_functions, set(i.gold_functions), 10) for i in with_functions]
        )
    metrics["n_instances"] = float(len(instances))
    metrics["n_with_gold_functions"] = float(len(with_functions)) if function_level else 0.0
    return metrics


def run_config(
    prepared: list[PreparedInstance],
    settings: Settings,
    *,
    config: AblationConfig,
    split: str,
    client: QdrantClient,
    encoder: DenseEncoder | None,
    cache: EmbeddingCache | None,
    reranker: Reranker | None = None,
    history_for: Callable[[EvalInstance], dict[str, float]] | None = None,
) -> RunResult:
    """Index the split with ``config`` and score every instance.

    ``history_for`` gives an instance's history scores per file; it is required by a
    configuration with history and ignored otherwise.
    """
    return run_variants(
        prepared,
        {config.name: settings},
        config=config,
        split=split,
        client=client,
        encoder=encoder,
        cache=cache,
        reranker=reranker,
        history_for=history_for,
    )[config.name]


def run_variants(
    prepared: list[PreparedInstance],
    variants: Mapping[str, Settings],
    *,
    config: AblationConfig,
    split: str,
    client: QdrantClient,
    encoder: DenseEncoder | None,
    cache: EmbeddingCache | None,
    reranker: Reranker | None = None,
    history_for: Callable[[EvalInstance], dict[str, float]] | None = None,
) -> dict[str, RunResult]:
    """Score every instance once per variant of the search settings, on one shared index.

    The index is built with the first variant's settings, so variants may differ only in
    how they search. Each result's configuration carries the variant's name.
    """
    if config.history and history_for is None:
        raise ValueError(f"configuration {config.name} needs a history source")
    indexing_settings = next(iter(variants.values()))
    if len({_index_shape(s) for s in variants.values()}) > 1:
        raise ValueError("variants share one index, so their chunking settings must match")
    results = {name: RunResult(config=replace(config, name=name), split=split) for name in variants}
    syncs: list[SyncStats] = []
    timed = TimedReranker(reranker) if reranker is not None else None

    def visit(item: PreparedInstance, stats: SyncStats) -> None:
        inst = item.instance
        repo_id = repo_id_for_name(inst.repo)
        syncs.append(stats)
        points = count_points(client, repo_id=repo_id, collection=config.collection)
        for name, settings in variants.items():
            started = time.perf_counter()
            hits = retrieve_hits(
                inst.problem_statement,
                client=client,
                repo_id=repo_id,
                index_version=CLI_INDEX_VERSION,
                mode=config.mode,
                settings=settings,
                encoder=encoder,
                reranker=timed,
                collection=config.collection,
                use_query_builder=config.query_builder,
            )
            search_ms = (time.perf_counter() - started) * 1000
            if config.file_score:
                past = history_for(inst) if config.history and history_for else {}
                ranked = aggregate_files(hits, settings, logits=config.needs_reranker, history=past)
            else:
                ranked = rank_files(hits, settings.max_symbols_per_file)
            files = [f.path for f in ranked]
            gold = set(inst.gold_files)
            rank = next((i for i, path in enumerate(files, 1) if path in gold), None)
            results[name].instances.append(
                InstanceResult(
                    instance_id=inst.instance_id,
                    repo=inst.repo,
                    gold_files=inst.gold_files,
                    gold_functions=inst.gold_functions,
                    ranked_files=tuple(files[:SHOWN]),
                    ranked_functions=tuple(rank_functions(hits)[:SHOWN]),
                    gold_file_rank=rank,
                    search_ms=search_ms,
                    rerank_ms=timed.last_seconds * 1000 if timed is not None else None,
                    index_points=points,
                    sync_mode=stats.mode,
                    confidence_signal=signal(ranked) if config.file_score else None,
                )
            )

    walk_split(
        prepared,
        indexing_settings,
        config=config,
        client=client,
        encoder=encoder,
        cache=cache,
        visit=visit,
    )
    for result in results.values():
        _summarise(result, syncs)
    return results


def _index_shape(settings: Settings) -> tuple[int, int, int, int]:
    return (
        settings.chunk_max_tokens,
        settings.chunk_overlap_tokens,
        settings.window_lines,
        settings.window_overlap_lines,
    )


def _summarise(result: RunResult, syncs: list[SyncStats]) -> None:
    """Fill in the aggregate metrics, latencies and indexing cost from the instances."""
    function_level = result.config.chunking == "ast"
    result.metrics = score(result.instances, function_level)
    by_repo: dict[str, list[InstanceResult]] = defaultdict(list)
    for inst_result in result.instances:
        by_repo[inst_result.repo].append(inst_result)
    result.per_repo = {
        repo: score(items, function_level) for repo, items in sorted(by_repo.items())
    }

    times = [i.search_ms for i in result.instances]
    result.latency_ms = {"search_p50": percentile(times, 50), "search_p95": percentile(times, 95)}
    rerank_times = [i.rerank_ms for i in result.instances if i.rerank_ms is not None]
    if rerank_times:
        result.latency_ms["rerank_p50"] = percentile(rerank_times, 50)
        result.latency_ms["rerank_p95"] = percentile(rerank_times, 95)

    chunks = sum(s.chunks for s in syncs)
    seconds = sum(s.seconds for s in syncs)
    points = [i.index_points for i in result.instances]
    result.indexing = {
        "chunks_indexed": float(chunks),
        "index_seconds": seconds,
        "chunks_per_second": chunks / seconds if seconds else 0.0,
        "full_builds": float(sum(1 for s in syncs if s.mode == "full")),
        "incremental_syncs": float(sum(1 for s in syncs if s.mode == "incremental")),
        "index_points_mean": mean([float(p) for p in points]),
        "index_points_max": float(max(points)),
    }
