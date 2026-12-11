# Gate 2 review

Date: 2026-12-11 · Phase 2 (Quality) · Evidence for every item, including what is missing.

## Checklist

| # | Item | Status | Evidence |
| --- | --- | --- | --- |
| 1 | The ablation table with confidence intervals is published in the repository | Met | [`eval/report.md`](../eval/report.md), A0 to A5, rebuilt by `issuescout report --freeze-id phase2-v1`. |
| 2 | The gain of hybrid retrieval with reranking over the sparse baseline is stated (G2) | Met | A4 beats A0 by 12.0 points of Recall@10 (95% interval 5 to 20); the full pipeline A5 by 16.0 (8 to 23). Target: 8. |
| 3 | Reranking meets its latency budget, or the fallback model is recorded | Met | p95 3.4 s (A4) and 2.2 s (A5) on CPU; budget 8 s (NFR-PERF-04). Model choice: [decision 0006](decisions/0006-embedding-and-reranker-models.md). |
| 4 | The CI gate fails on a deliberately broken retriever | Met | Real code: Recall@10 0.913, exit 0, and the same gate passes in GitHub Actions (run `48776127842`, 83 minutes the first time, while it built the index). Branch `demo/broken-retriever` (`538d108`), run locally: 0.478, exit 3. |
| 5 | The configuration is frozen by commit hash | Met | Tag `phase2-v1` = commit `0bb5eb3`. Retrieval, indexing and settings code is unchanged since. |
| 6 | The resume is updated with measured numbers | **Owner** | Draft in [`resume-bullets.md`](resume-bullets.md), each number traced to the report. |

## Targets that were missed

| Target | Asked | Measured |
| --- | --- | --- |
| G1 / NFR-QLT-01: Recall@10 on the test split | 0.85 | 0.81 (95% interval 0.73 to 0.89) |
| NFR-QLT-05 (Should): top file correct when confidence is high | 70% | 38% (15 of 39) |

Neither was tuned after seeing the test result. SRS section 10 says the confidence thresholds are refitted until NFR-QLT-05 holds; that has to be done on development data and has not been.

## Other open items

- `--mode full` in the search command still raises "not implemented"; the full pipeline exists as `retrieval/pipeline.locate`, which the gate uses and the bot will call (FR-RET-04).
- The sample is 100 of the 300 test instances.
- Rerank depth 10 beat the default 30 on development data (Hit@5 0.913 against 0.826, three times faster). Not adopted.

## Decision

**2026-12-11: the owner accepted the results and started Phase 3** (option 1). The options were:

1. **Accept the results and start Phase 3** (recommended). The misses are published with their causes.
2. **One improvement round first:** down-weight documentation files, try rerank depth 10 and refit confidence on development data, then freeze as `phase2-v2` and run the test sample once more (about a day, mostly machine time). Because the idea about documentation came from looking at test misses, the second test number would be a little optimistic and the report should say so.
