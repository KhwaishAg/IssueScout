"""Measure cross-encoder latency on CPU for NFR-PERF-04 (30 candidates in at most 8 s, p95).

Uses real work: for each dev-split issue, the 30 best fused chunks from the existing A2
index (hybrid search), scored against the issue text. Run it with nothing else using the
CPU. The index must hold the A2 collection (`issuescout eval --config A2`).

Usage: uv run python scripts/bench_reranker.py MODEL [MODEL ...]
"""

import json
import statistics
import sys
import time

from issuescout.evaluation.configs import CONFIGS
from issuescout.evaluation.swebench import load_instances
from issuescout.indexing.dense import SentenceTransformerEncoder
from issuescout.indexing.pipeline import CLI_INDEX_VERSION, repo_id_for_name
from issuescout.retrieval.baseline import retrieve_hits
from issuescout.retrieval.rerank import CrossEncoderReranker, rerank_text
from issuescout.settings import get_settings
from issuescout.storage.qdrant import make_client

DEPTH = 30


def workload() -> list[tuple[str, list[str]]]:
    settings = get_settings()
    client = make_client(settings)
    encoder = SentenceTransformerEncoder.from_settings(settings)
    collection = CONFIGS["A3"].collection
    jobs = []
    for inst in load_instances("dev"):
        hits = retrieve_hits(
            inst.problem_statement,
            client=client,
            repo_id=repo_id_for_name(inst.repo),
            index_version=CLI_INDEX_VERSION,
            mode="hybrid",
            settings=settings,
            encoder=encoder,
            collection=collection,
        )
        jobs.append((inst.problem_statement, [rerank_text(h) for h in hits[:DEPTH]]))
    return jobs


def percentile(values: list[float], p: int) -> float:
    ordered = sorted(values)
    return ordered[max(1, -(-(p * len(ordered)) // 100)) - 1]


def main() -> int:
    jobs = workload()
    print(f"workload: {len(jobs)} queries x {DEPTH} candidates")
    for name in sys.argv[1:]:
        reranker = CrossEncoderReranker(name, None, 512, 16)
        started = time.perf_counter()
        reranker.score(*jobs[0])  # includes loading the weights
        first = time.perf_counter() - started
        times = []
        for query, texts in jobs:
            started = time.perf_counter()
            reranker.score(query, texts)
            times.append(time.perf_counter() - started)
        import torch

        result = {
            "model": name,
            "load_plus_first_call_s": round(first, 2),
            "p50_s": round(statistics.median(times), 2),
            "p95_s": round(percentile(times, 95), 2),
            "max_s": round(max(times), 2),
            "mean_s": round(statistics.mean(times), 2),
            "torch_threads": torch.get_num_threads(),
            "budget_s": 8,
            "meets_nfr_perf_04": percentile(times, 95) <= 8,
        }
        print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
