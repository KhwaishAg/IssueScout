# 0006. Embedding and reranker models

Date: 2026-12-10 · Status: accepted · Work package P2.2

## Decision

| Role | Model | Pinned revision |
| --- | --- | --- |
| Embedding | `BAAI/bge-small-en-v1.5` (384 dimensions, query instruction prefix) | `5c38ec7c405ec4b44b94cc5a9bb96e735b38267a` |
| Reranker | `cross-encoder/ms-marco-MiniLM-L-6-v2` | `233902d25c440f23af6f7d6e94d2946bac0bee0a` |

## Embedding: what was measured

SRS 5.3 asks to index the dev split with each candidate. A full index takes hours per model
on this CPU, so the candidates were compared on identical work instead: for each of the 23
dev instances, the 300 best keyword-search chunks form a frozen pool, and each model ranks
only that pool (`scripts/screen_embeddings.py`). The correct file is in the pool for 22 of
23 instances, which is the ceiling of this test.

| Model | Recall@10 | Hit@1 | MRR | nDCG@10 | Recall@10 fused with keywords | chunks/s |
| --- | --- | --- | --- | --- | --- | --- |
| **bge-small-en-v1.5** | **0.826** | **0.391** | **0.531** | **0.599** | 0.870 | 7.1 |
| all-MiniLM-L12-v2 | 0.783 | 0.304 | 0.490 | 0.556 | 0.870 | 7.0 |
| all-MiniLM-L6-v2 (Phase 1 baseline) | 0.696 | 0.174 | 0.357 | 0.430 | 0.870 | 10 to 16 |
| st-codesearch-distilroberta-base | 0.696 | 0.217 | 0.390 | 0.459 | 0.652 | 5.1 |

`bge-small` is best on every ranking metric. Fused with keywords, three models tie on
Recall@10 and `bge-small` has the best Hit@1 (0.435).

Not screened: the two SRS shortlist models. `Qwen3-Embedding-0.6B` ran at under 1 chunk/s
here. `jina-embeddings-v2-base-code` needs `trust_remote_code`, which runs code from the
model repository on load; we do not allow that.

The code-specific model did worst. Our queries are issue reports in plain English, not the
short docstring-like queries that code-search models are trained on.

## Reranker: what was measured

Latency for 30 candidates, 23 real dev queries, idle CPU (`scripts/bench_reranker.py`), and
quality as configuration A4 on dev (with the Phase 1 embedding model):

| Reranker | p95 latency | Recall@10 | Hit@1 | MRR | nDCG@10 |
| --- | --- | --- | --- | --- | --- |
| none (A3) | | 0.913 | 0.261 | 0.467 | 0.571 |
| **ms-marco-MiniLM-L-6-v2** | **2.5 s** | 0.913 | 0.391 | 0.553 | 0.638 |
| ms-marco-MiniLM-L-12-v2 | 4.4 s | 0.913 | 0.130 | 0.338 | 0.472 |
| bge-reranker-base | 13.0 s | 0.913 | 0.391 | 0.532 | 0.621 |

`bge-reranker-base` misses the 8 s budget of NFR-PERF-04. MiniLM-L-6 meets it and matches
its quality, so the recall difference SRS 9.1 asks us to report is zero on dev.
`bge-reranker-v2-m3` was not measured: it needs several times the compute of the base model.

## Confirmation on the full index

Configuration A2 (embedding search over whole repositories, dev split, 23 instances):

| Embedding model | Hit@1 | Recall@10 | MRR | nDCG@10 | function Recall@10 |
| --- | --- | --- | --- | --- | --- |
| all-MiniLM-L6-v2 (run `8c39e9a0`) | 0.174 | 0.609 | 0.317 | 0.376 | 0.333 |
| **bge-small-en-v1.5** (run `d47b4080`) | **0.391** | **0.739** | **0.525** | **0.574** | **0.524** |

The gain from the screening holds. Embedding search alone now equals keyword search on
Recall@10. Indexing ran at 10.9 chunks/s including cached chunks. A3 and A4 with this
model had not completed when this was written (the disk filled during A3).

## Consequences

* **NFR-PERF-06 (Should, 12 chunks/s) is not met:** 7.1 chunks/s. We accept this for the
  large quality gain. Incremental sync and the embedding cache mean a full index happens
  once per repository. The alternative that meets it (MiniLM-L6) loses 13 points of
  dense Recall@10.
* Indexing the SWE-bench Lite test split (P2.6) will take correspondingly longer.
* Changing the embedding model requires rebuilding the index: old and new vectors have the
  same size but are not comparable.
* 23 instances are a small sample (one instance is 4.3 points), so small gaps between
  models are noise. The gap between `bge-small` and the old model is three instances on
  Recall@10 and five on Hit@1.
