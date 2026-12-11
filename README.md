# IssueScout

A GitHub App that points contributors to the code behind an issue.

When someone opens a new issue on a repository, IssueScout is meant to answer the first question every contributor has: *where in the code is this?* It indexes a repository's source code, then returns a ranked list of the files and functions most likely involved, using a mix of keyword search and embeddings. Later phases add similar past issues (with the pull request that fixed them) and grounded answers when someone mentions the bot in a comment.

## Status

Work in progress. The retrieval engine, command-line tool and evaluation harness are built and measured. The GitHub App itself (webhook, bot comments) is the next big phase and is not built yet.

| Phase | What it covers | State |
|---|---|---|
| 0. Foundations | Tooling, settings, Docker stack, CI, GitHub App registration | Done |
| 1. Baseline | Chunking, embeddings, Qdrant storage, CLI, metrics, SWE-bench loader, baseline numbers | Done (Gate 1 met) |
| 2. Quality | Hybrid fusion, reranking, file scoring, ablation study | Built and measured ([Gate 2 review](docs/gate-2.md)) |
| 3. GitHub App | Webhook gateway, workers, bot comments on a sandbox repo | Not started |
| 4. Launch | Remaining acceptance criteria | Not started |

The full plan is in [`docs/IssueScout — Phase Plan.md`](docs/) and the requirements are in [`docs/IssueScout — Software Requirements Specification.md`](docs/). Every decision and number is written down in [`docs/build-log.md`](docs/build-log.md).

## What it does today

- **Indexes a repository** by splitting Python code into function, class and method chunks using tree-sitter (other languages fall back to line windows), and stores them in Qdrant
- **Searches in stages**: keyword (sparse) and embedding (dense) search fused with reciprocal rank fusion in a single Qdrant query, then a cross-encoder reranks the best chunks and similar past issues raise the files their fixes changed
- **Says how sure it is**, and falls back to a simpler search if a model fails
- **Keeps repositories isolated**: every query is filtered by repository and version, with tests that check one repository can never see another's code
- **Evaluates itself** on the SWE-bench Lite benchmark, grouped by repository and ordered by commit, logging every run to MLflow with its configuration
- **Guards its quality in CI**: a change that lowers Recall@10 on the development issues by more than 2 points fails the build
- **Has a CLI** for indexing, querying, evaluation and reporting

## Results

On 100 real issues from the SWE-bench Lite test split (a sample that keeps each repository's share), how often is the file that was actually changed to fix the issue found?

| Setup | Hit@1 | Hit@5 | Recall@10 | MRR |
|---|---|---|---|---|
| A0: line windows, keyword search | 0.380 | 0.570 | 0.650 | 0.477 |
| A1: function chunks, keyword search | 0.370 | 0.540 | 0.600 | 0.444 |
| A2: function chunks, embeddings | 0.280 | 0.610 | 0.770 | 0.425 |
| A3: keyword and embeddings fused | 0.360 | 0.630 | 0.760 | 0.490 |
| A4: A3 plus a reranker | 0.270 | 0.620 | 0.770 | 0.420 |
| **A5: full pipeline** | 0.310 | **0.680** | **0.810** | 0.468 |

Confidence intervals, per-repository results, latencies and every miss are in [`eval/report.md`](eval/report.md).

What the numbers say, including the parts that did not work:

- The full pipeline puts a correct file in the top 10 for 81% of issues, 16 points more than the better keyword baseline (95% interval 8 to 23).
- The target was 85%, so it falls 4 points short.
- Keyword search still ranks the correct file *first* more often (38% against 31%). The models find more files but order the very top worse, and the reranker alone made first place worse.
- The confidence label is not reliable yet: when it says "high", the first file is right 38% of the time, though it was 70% on the data it was fitted on.
- In many misses a documentation file outranks the code. That is the next thing to try, on the development split.

## Tech stack

Python 3.12, Typer (CLI), Qdrant (vector store), sentence-transformers (all-MiniLM-L6-v2), tree-sitter, GitPython, Hugging Face datasets, MLflow, pydantic-settings, structlog. Planned for the app: FastAPI, Celery with RabbitMQ, MongoDB. Tooling: uv, pytest, ruff, mypy (strict), pre-commit, GitHub Actions CI.

## Run it locally

You need Python 3.12, [uv](https://docs.astral.sh/uv/) and Docker.

```bash
git clone https://github.com/KhwaishAg/IssueScout.git
cd IssueScout
uv sync

cp .env.example .env                              # then adjust if needed
docker compose -f deploy/compose.yaml up -d --wait   # Qdrant, MongoDB, RabbitMQ

uv run issuescout doctor                          # checks that everything is reachable
uv run issuescout index <path-to-a-python-repo>   # build the index
uv run issuescout query "your issue text here"    # ranked files and functions
uv run issuescout eval --split dev --config A5    # run the benchmark
uv run issuescout report --freeze-id phase2-v1    # rebuild eval/report.md from MLflow
uv run issuescout gate --build                    # once: index the development issues
uv run issuescout gate                            # the CI quality check
```

Check `uv run issuescout --help` for the exact options on each command. The databases only listen on `127.0.0.1`.

Tests and checks:

```bash
uv run pytest                  # unit tests
uv run pytest -m integration   # needs the Docker services running
uv run ruff check . && uv run mypy
```

## Project layout

```
src/issuescout/
  indexing/     chunker, sparse and dense encoders, filters, pipeline
  retrieval/    query building, search, reranking, file scoring, confidence
  storage/      Qdrant access
  evaluation/   SWE-bench loader, metrics, runner, report, CI gate
  cli.py        issuescout command
  api/, workers/, github/, generation/   reserved for the GitHub App phases
tests/          unit, integration (real Qdrant) and security (repository isolation) tests
docs/           requirements, phase plan, build log, gate reviews, decision records
deploy/         Docker Compose stack
eval/           benchmark instances, test report, gate baseline
scripts/        measurement and safety checks (determinism, secrets, embedding cache)
```

## Design decisions worth reading

Short decision records live in [`docs/decisions/`](docs/decisions/): the technology stack, how code is chunked, the choice of vector store, and why keyword statistics are computed per repository instead of globally.
