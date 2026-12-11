# IssueScout retrieval evaluation

Measured on a stratified sample of 100 instances of the SWE-bench Lite test split (100 issues). Frozen configuration `phase2-v1`, code commit 0bb5eb367f. File-level metrics; the correct files are those the real fix changed. Brackets are 95% bootstrap intervals.

## Ablation

| Config | What it adds | Hit@1 | Hit@5 | Recall@10 | MRR | nDCG@10 |
| --- | --- | --- | --- | --- | --- | --- |
| A0 | line windows, keyword search | 0.380 (0.29-0.48) | 0.570 (0.47-0.67) | 0.650 (0.55-0.74) | 0.477 (0.39-0.56) | 0.514 (0.43-0.60) |
| A1 | function-level chunks, keyword search | 0.370 (0.28-0.47) | 0.540 (0.44-0.64) | 0.600 (0.50-0.70) | 0.444 (0.36-0.53) | 0.478 (0.39-0.57) |
| A2 | function-level chunks, embedding search | 0.280 (0.19-0.37) | 0.610 (0.51-0.71) | 0.770 (0.69-0.85) | 0.425 (0.35-0.50) | 0.504 (0.43-0.58) |
| A3 | function-level chunks, keyword and embedding search fused (RRF) | 0.360 (0.27-0.46) | 0.630 (0.54-0.72) | 0.760 (0.67-0.84) | 0.490 (0.41-0.57) | 0.551 (0.47-0.63) |
| A4 | A3 plus a cross-encoder rescoring the top 30 fused chunks | 0.270 (0.19-0.36) | 0.620 (0.52-0.71) | 0.770 (0.69-0.85) | 0.420 (0.35-0.50) | 0.501 (0.43-0.57) |
| A5 | full pipeline: A4S plus the history boost | 0.310 (0.22-0.40) | 0.680 (0.59-0.77) | 0.810 (0.73-0.88) | 0.468 (0.39-0.54) | 0.548 (0.48-0.62) |

## Targets

* **G1, Recall@10 at least 0.85:** A5 scores 0.810. Target **not met**.
* **G2, A4 beats the best keyword baseline (A0) by at least 8 points:** +12.0 points (95% interval +4.0 to +20.0, paired). Target met.
* **G2, A5 beats the best keyword baseline (A0) by at least 8 points:** +16.0 points (95% interval +8.0 to +24.0, paired). Target met.

## Confidence

| Label | Share of issues | Top file correct |
| --- | --- | --- |
| high | 39% | 38% (15 of 39) |
| medium | 60% | 27% (16 of 60) |
| low | 1% | 0% (0 of 1) |

Abstention rate (low, no comment): 1%. Thresholds were fitted on development data only. NFR-QLT-05 asks for at least 70% at high.

## Recall@10 by repository

| Repository | Issues | A0 | A1 | A2 | A3 | A4 | A5 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| astropy/astropy | 2 | 0.50 | 0.50 | 0.50 | 0.50 | 0.50 | 0.50 |
| django/django | 38 | 0.58 | 0.47 | 0.76 | 0.68 | 0.74 | 0.76 |
| matplotlib/matplotlib | 8 | 0.75 | 0.75 | 0.88 | 0.88 | 0.75 | 0.88 |
| mwaskom/seaborn | 1 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| pallets/flask | 1 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| psf/requests | 2 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| pydata/xarray | 1 | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |
| pylint-dev/pylint | 2 | 1.00 | 0.50 | 1.00 | 0.50 | 1.00 | 1.00 |
| pytest-dev/pytest | 6 | 0.83 | 0.83 | 0.67 | 0.83 | 0.83 | 0.83 |
| scikit-learn/scikit-learn | 8 | 0.88 | 0.88 | 0.88 | 0.88 | 0.88 | 1.00 |
| sphinx-doc/sphinx | 5 | 0.00 | 0.20 | 0.60 | 0.60 | 0.40 | 0.60 |
| sympy/sympy | 26 | 0.69 | 0.65 | 0.77 | 0.85 | 0.85 | 0.85 |

## Latency

| Config | Search p50 | Search p95 | Rerank p50 | Rerank p95 |
| --- | --- | --- | --- | --- |
| A0 | 0.20 s | 0.36 s | - | - |
| A1 | 0.23 s | 0.39 s | - | - |
| A2 | 0.05 s | 0.11 s | - | - |
| A3 | 0.29 s | 0.52 s | - | - |
| A4 | 2.55 s | 4.00 s | 2.11 s | 3.43 s |
| A5 | 2.37 s | 2.84 s | 2.04 s | 2.17 s |

Search time includes embedding the query and reranking. The reranker runs on the CPU.

## Misses of A5

19 of 100 issues have no correct file in the top 10.

| Issue | Correct file | Its rank | Ranked first |
| --- | --- | --- | --- |
| astropy__astropy-14182 | `astropy/io/ascii/rst.py` | not retrieved | `docs/io/ascii/index.rst` |
| django__django-11797 | `django/db/models/lookups.py` | not retrieved | `docs/ref/models/expressions.txt` |
| django__django-13710 | `django/contrib/admin/options.py` | not retrieved | `docs/ref/contrib/admin/index.txt` |
| django__django-14016 | `django/db/models/query_utils.py` | not retrieved | `docs/ref/models/querysets.txt` |
| django__django-14997 | `django/db/backends/ddl_references.py` | not retrieved | `django/db/backends/sqlite3/schema.py` |
| django__django-15388 | `django/template/autoreload.py` | not retrieved | `docs/intro/tutorial07.txt` |
| django__django-15695 | `django/db/migrations/operations/models.py` | not retrieved | `tests/migrations/test_operations.py` |
| django__django-15819 | `django/core/management/commands/inspectdb.py` | not retrieved | `docs/ref/models/fields.txt` |
| django__django-15902 | `django/forms/formsets.py` | 11 | `docs/ref/forms/renderers.txt` |
| django__django-16408 | `django/db/models/sql/compiler.py` | not retrieved | `tests/known_related_objects/tests.py` |
| matplotlib__matplotlib-25079 | `lib/matplotlib/colors.py` | 12 | `lib/matplotlib/colorbar.py` |
| pydata__xarray-4248 | `xarray/core/formatting.py` | not retrieved | `doc/quick-overview.rst` |
| pytest-dev__pytest-9359 | `src/_pytest/_code/source.py` | not retrieved | `doc/en/example/simple.rst` |
| sphinx-doc__sphinx-8474 | `sphinx/domains/std.py` | not retrieved | `CHANGES.old` |
| sphinx-doc__sphinx-8627 | `sphinx/util/typing.py` | not retrieved | `CHANGES` |
| sympy__sympy-13895 | `sympy/core/numbers.py` | not retrieved | `sympy/core/function.py` |
| sympy__sympy-14308 | `sympy/printing/pretty/pretty.py` | not retrieved | `sympy/vector/vector.py` |
| sympy__sympy-18087 | `sympy/core/exprtools.py` | not retrieved | `sympy/simplify/trigsimp.py` |
| sympy__sympy-20590 | `sympy/core/_print_helpers.py` | not retrieved | `doc/src/tutorial/manipulation.rst` |

## Runs

| Config | MLflow run |
| --- | --- |
| A0 | `c3f4ad35edf846b1b71b56263facd5cd` |
| A1 | `670fd33c3dee4868a7df8ad97f4ba6d8` |
| A2 | `e00c11ce0f6a4bc3a6ed8e6687823c3f` |
| A3 | `212b2af2e14e49f4a9c93f3de2da35a5` |
| A4 | `7179818727e043b1bd9cf138e27caf2a` |
| A5 | `3d793cc2f97b43d682f3170f472e0178` |
