"""The three sensitivity studies of SRS 10.5, on the development split only.

Candidate count and rerank depth change only the search, so their values all query one
index in a single pass. Chunk size changes the index itself, so each size is built in its
own collection and dropped afterwards. Every value is one MLflow run.

    uv run python scripts/sensitivity.py search
    uv run python scripts/sensitivity.py chunk 200
    uv run python scripts/sensitivity.py chunk 800
"""

import sys
from dataclasses import replace

from issuescout.cli import make_encoder, make_reranker
from issuescout.evaluation.configs import CONFIGS
from issuescout.evaluation.history_source import benchmark_history
from issuescout.evaluation.prepare import prepare_split
from issuescout.evaluation.runner import run_variants
from issuescout.evaluation.tracking import log_run
from issuescout.indexing.dense import EmbeddingCache
from issuescout.settings import Settings, get_settings
from issuescout.storage.qdrant import make_client


def search_variants(settings: Settings) -> dict[str, Settings]:
    """The defaults, then one setting changed at a time."""
    changes: dict[str, dict[str, int]] = {
        "default": {},
        "candidates-30": {"dense_top_k": 30, "sparse_top_k": 30},
        "candidates-100": {"dense_top_k": 100, "sparse_top_k": 100},
        "depth-10": {"rerank_depth": 10},
        "depth-50": {"rerank_depth": 50},
    }
    return {f"A5-{name}": settings.model_copy(update=c) for name, c in changes.items()}


def main(args: list[str]) -> None:
    settings = get_settings()
    config = CONFIGS["A5"]
    if args == ["search"]:
        variants = search_variants(settings)
    elif len(args) == 2 and args[0] == "chunk":
        size = int(args[1])
        variants = {f"A5-chunk-{size}": settings.model_copy(update={"chunk_max_tokens": size})}
        config = replace(config, index=f"chunk{size}")
    else:
        raise SystemExit("usage: sensitivity.py search | chunk <tokens>")

    client = make_client(settings)
    encoder = make_encoder(settings)
    cache = EmbeddingCache(settings.state_dir / "embeddings")
    reranker = make_reranker(settings)
    prepared = prepare_split("dev", settings)  # never the test split
    results = run_variants(
        prepared,
        variants,
        config=config,
        split="dev",
        client=client,
        encoder=encoder,
        cache=cache,
        reranker=reranker,
        history_for=benchmark_history(
            settings, encoder, cache, {p.instance.repo for p in prepared}
        ),
    )
    for name, result in results.items():
        run_id = log_run(
            result, variants[name], model_id=encoder.model_id, reranker_id=reranker.model_id
        )
        m = result.metrics
        print(
            f"RESULT {name}: Hit@1 {m['hit@1']:.3f} Hit@5 {m['hit@5']:.3f} "
            f"Recall@10 {m['recall@10']:.3f} MRR {m['mrr']:.3f} "
            f"rerank p50 {result.latency_ms['rerank_p50']:.0f} ms "
            f"p95 {result.latency_ms['rerank_p95']:.0f} ms "
            f"chunks {result.indexing['index_points_mean']:.0f} run {run_id}",
            flush=True,
        )


if __name__ == "__main__":
    main(sys.argv[1:])
