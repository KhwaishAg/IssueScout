# 0006. Embedding and reranker models

Date: 2026-12-10 · Status: accepted · Work package P2.2

## Decision

| Role | Model | Pinned revision |
| --- | --- | --- |
| Embedding | `sentence-transformers/all-MiniLM-L6-v2` (384 dimensions) | `1110a243fdf4706b3f48f1d95db1a4f5529b4d41` |
| Reranker | `cross-encoder/ms-marco-MiniLM-L-6-v2` | `233902d25c440f23af6f7d6e94d2946bac0bee0a` |

`bge-small-en-v1.5` was chosen first, from the screening below, and then rejected by the
full run: it is better on its own and worse in the pipeline that ships.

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

## The full-index runs, which decided it

Whole repositories, dev split, 23 instances, same reranker:

| Configuration | Embedding model | Hit@1 | Recall@10 | MRR | nDCG@10 | MLflow run |
| --- | --- | --- | --- | --- | --- | --- |
| A2 embeddings only | MiniLM-L6 | 0.174 | 0.609 | 0.317 | 0.376 | `8c39e9a0` |
| A2 embeddings only | bge-small | 0.391 | 0.739 | 0.525 | 0.574 | `d47b4080` |
| A3 fused with keywords | **MiniLM-L6** | 0.261 | **0.913** | 0.467 | 0.571 | `5035cb01` |
| A3 fused with keywords | bge-small | 0.391 | 0.826 | 0.527 | 0.593 | `695b2db0` |
| A4 plus reranker | **MiniLM-L6** | 0.391 | **0.913** | 0.553 | 0.638 | `47838636` |
| A4 plus reranker | bge-small | 0.435 | 0.783 | 0.560 | 0.610 | `c59f570b` |

After reranking, MiniLM finds the right file in the top 10 for 21 of 23 issues and
bge-small for 18. bge-small puts it first slightly more often (10 against 9), a
one-instance difference. Recall@10 is the headline target (G1, G2), and with bge-small
A4 would not beat the keyword baseline A0 (0.783) at all.

A likely reason, not tested: a stronger embedding model agrees more with keyword search,
so fusing them adds fewer new files. What matters for fusion is that the two signals fail
on different issues.

## Consequences

* NFR-PERF-06 (Should, 12 chunks/s) is met on some runs only: MiniLM indexed at 10 to 16
  chunks/s. bge-small managed 7.
* Screening models one signal at a time can pick the wrong one for a hybrid system. Any
  future model change is judged on A4, not A2.
* Changing the embedding model requires rebuilding the index: vectors of the two models
  have the same size but are not comparable.
* 23 instances are a small sample (one instance is 4.3 points). The 3-instance gap in A4
  is not conclusive on its own; the speed advantage points the same way.
* The dev split is now also what chose the model, so dev numbers are optimistic. The test
  split (P2.6) is the unbiased measure.
