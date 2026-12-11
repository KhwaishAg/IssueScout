# Resume bullets

Every number is in [`eval/report.md`](../eval/report.md) (freeze `phase2-v1`).

**IssueScout** - Python, Qdrant, sentence-transformers, tree-sitter, MLflow, GitHub Actions

- Built a code-search pipeline that points contributors to the files behind a GitHub issue, finding a correct file in the top 10 for **81% of 100 real SWE-bench Lite issues**, **16 points above a keyword-search baseline** (95% CI 8 to 23).
- Combined function-level chunking, hybrid keyword and embedding search, cross-encoder reranking and issue history, and measured them in a **six-configuration ablation** with bootstrap confidence intervals; reranking runs on CPU in **2.2 s at the 95th percentile**.
- Added a CI quality gate that fails a build when Recall@10 drops by more than 2 points.

| Number | Where in the report |
| --- | --- |
| 81% (0.810), 100 issues | Ablation table, row A5 |
| 16 points, interval 8 to 23 | Targets, G2 for A5 |
| six configurations | Ablation table, A0 to A5 |
| 2.2 s p95 | Latency table, row A5 (2.17 s) |

The 2-point limit in the third bullet is the gate's setting (SRS 10.8, `MAX_DROP`), not a measurement.

## Be ready to explain

- **Why 81% and not the 85% target?** Large repositories (django, sympy) dominate the test split, and documentation files often outrank code.
- **Did the reranker help?** Not on its own: from A3 to A4 Recall@10 rose 1 point and Hit@1 fell 9. The gain from A4 to A5 comes from the query builder, file scoring and history.
- **Why only 100 issues?** Time on a laptop. The sample is stratified by repository with a fixed seed, and the intervals show the uncertainty.
