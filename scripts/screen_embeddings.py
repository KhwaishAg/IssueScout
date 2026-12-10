"""Screen embedding models on a frozen candidate pool (SRS 5.3 steps 2-4, cheaper form).

Indexing the whole dev split with every candidate model costs hours per model on CPU.
This compares models on identical work instead: for each dev instance, the pool is the
300 best keyword-search chunks at the instance's base commit. A model ranks only those
chunks; files are scored with the same metrics module as every other run.

What this measures: how well a model orders candidates (within the pool). Its ceiling is
the share of instances whose gold file is in the pool at all, reported as `pool_ceiling`.
What it does not measure: recall of the whole repository, which the winner gets in a full
A2/A3 run afterwards.

  uv run python scripts/screen_embeddings.py build-pools
  uv run python scripts/screen_embeddings.py eval MODEL [MODEL ...]
"""

import json
import statistics
import sys
import time
from pathlib import Path

import numpy as np

from issuescout.evaluation.configs import CONFIGS
from issuescout.evaluation.metrics import evaluate
from issuescout.evaluation.prepare import PreparedInstance, prepare_split, walk_split
from issuescout.indexing.dense import EmbeddingCache, SentenceTransformerEncoder, embed_texts
from issuescout.indexing.pipeline import CLI_INDEX_VERSION, load_termstats, repo_id_for_name
from issuescout.indexing.sparse import sparse_query_vector
from issuescout.settings import get_settings
from issuescout.storage.qdrant import make_client, search_code

POOL_SIZE = 300
POOLS = Path(".issuescout/screen/pools.json")
# Models that document a query instruction get it, as their model cards recommend.
QUERY_PREFIX = {
    "BAAI/bge-small-en-v1.5": "Represent this sentence for searching relevant passages: ",
    "BAAI/bge-base-en-v1.5": "Represent this sentence for searching relevant passages: ",
}
RRF_K = 60


def build_pools() -> None:
    settings = get_settings()
    client = make_client(settings)
    cfg = CONFIGS["A1"]  # keyword index with function-level chunks
    prepared = prepare_split("dev", settings)
    pools: list[dict[str, object]] = []

    def visit(item: PreparedInstance, _stats: object) -> None:
        inst = item.instance
        repo_id = repo_id_for_name(inst.repo)
        stats = load_termstats(settings, client, repo_id, cfg.collection)
        hits = search_code(
            client,
            repo_id=repo_id,
            index_version=CLI_INDEX_VERSION,
            sparse=sparse_query_vector(inst.problem_statement, stats.idf),
            limit=POOL_SIZE,
            collection=cfg.collection,
        )
        pools.append(
            {
                "instance_id": inst.instance_id,
                "query": inst.problem_statement,
                "gold_files": list(inst.gold_files),
                "chunks": [{"path": h.path, "symbol": h.symbol, "text": h.text} for h in hits],
            }
        )

    walk_split(prepared, settings, config=cfg, client=client, encoder=None, cache=None, visit=visit)
    POOLS.parent.mkdir(parents=True, exist_ok=True)
    POOLS.write_text(json.dumps(pools), encoding="utf-8")
    ceiling = sum(
        any(c["path"] in p["gold_files"] for c in p["chunks"])  # type: ignore[attr-defined,union-attr]
        for p in pools
    )
    print(f"wrote {len(pools)} pools; gold file present in {ceiling} of {len(pools)}")


def rank_files_by(chunks: list[dict[str, str]], scores: np.ndarray) -> list[str]:
    """Files ordered by their best chunk score (ties broken by path)."""
    best: dict[str, float] = {}
    for chunk, score in zip(chunks, scores, strict=True):
        best[chunk["path"]] = max(best.get(chunk["path"], -1e9), float(score))
    return [p for p, _ in sorted(best.items(), key=lambda kv: (-kv[1], kv[0]))]


def eval_model(name: str) -> dict[str, object]:
    settings = get_settings()
    pools = json.loads(POOLS.read_text(encoding="utf-8"))
    encoder = SentenceTransformerEncoder(name, None, settings.dense_batch_size, 512)
    cache = EmbeddingCache(settings.state_dir / "embeddings")
    prefix = QUERY_PREFIX.get(name, "")

    texts = sorted({f"{c['path']}\n{c['symbol']}\n{c['text']}" for p in pools for c in p["chunks"]})
    encoder.encode(["warm up"])  # load weights outside the timed region
    hits_before, misses_before = cache.hits, cache.misses
    started = time.perf_counter()
    vectors = dict(
        zip(texts, embed_texts(texts, encoder, cache, settings.dense_batch_size), strict=True)
    )
    encode_s = time.perf_counter() - started
    fresh = cache.misses - misses_before
    del hits_before

    dense_rank, hybrid_rank, sparse_rank, golds, query_ms = [], [], [], [], []
    for pool in pools:
        chunks = pool["chunks"]
        started = time.perf_counter()
        q = encoder.encode([prefix + pool["query"]])[0]
        query_ms.append((time.perf_counter() - started) * 1000)
        matrix = np.stack([vectors[f"{c['path']}\n{c['symbol']}\n{c['text']}"] for c in chunks])
        dense_scores = matrix @ q  # unit vectors: cosine similarity
        order = np.argsort(-dense_scores, kind="stable")
        dense_pos = np.empty(len(chunks), dtype=int)
        dense_pos[order] = np.arange(len(chunks))
        sparse_scores = np.array([-i for i in range(len(chunks))], dtype=float)  # pool order
        fused = np.array(
            [1 / (RRF_K + i + 1) + 1 / (RRF_K + dense_pos[i] + 1) for i in range(len(chunks))]
        )
        dense_rank.append(rank_files_by(chunks, dense_scores))
        hybrid_rank.append(rank_files_by(chunks, fused))
        sparse_rank.append(rank_files_by(chunks, sparse_scores))
        golds.append(set(pool["gold_files"]))

    ceiling = sum(any(g in r for g in gold) for r, gold in zip(sparse_rank, golds, strict=True))
    result: dict[str, object] = {
        "model": name,
        "pool_ceiling": f"{ceiling}/{len(pools)}",
        "dense": {k: round(v, 3) for k, v in evaluate(dense_rank, golds).items()},
        "hybrid_with_keywords": {k: round(v, 3) for k, v in evaluate(hybrid_rank, golds).items()},
        "keywords_only": {k: round(v, 3) for k, v in evaluate(sparse_rank, golds).items()},
        "unique_chunks": len(texts),
        "freshly_encoded": fresh,
        "chunks_per_second": round(fresh / encode_s, 1) if fresh else None,
        "query_encode_p50_ms": round(statistics.median(query_ms), 1),
        "query_encode_p95_ms": round(sorted(query_ms)[int(0.95 * len(query_ms)) - 1], 1),
    }
    return result


def main() -> int:
    if len(sys.argv) >= 2 and sys.argv[1] == "build-pools":
        build_pools()
        return 0
    if len(sys.argv) >= 3 and sys.argv[1] == "eval":
        for name in sys.argv[2:]:
            print(json.dumps(eval_model(name)), flush=True)
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
