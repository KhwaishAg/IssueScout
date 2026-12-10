# IssueScout

A GitHub App that points contributors to the code behind an issue.

When someone opens a new issue on a repository, IssueScout is meant to answer the first question every contributor has: *where in the code is this?* It indexes a repository's source code, then returns a ranked list of the files and functions most likely involved, using a mix of keyword search and embeddings. Later phases add similar past issues (with the pull request that fixed them) and grounded answers when someone mentions the bot in a comment.

## Status

Work in progress. The retrieval engine, command-line tool and evaluation harness are built and measured. The GitHub App itself (webhook, bot comments) is the next big phase and is not built yet.

| Phase | What it covers | State |
|---|---|---|
| 0. Foundations | Tooling, settings, Docker stack, CI, GitHub App registration | Done |
| 1. Baseline | Chunking, embeddings, Qdrant storage, CLI, metrics, SWE-bench loader, baseline numbers | Done (Gate 1 met) |
| 2. Quality | Hybrid fusion, reranking, file scoring, ablation study | In progress (hybrid fusion done) |
| 3. GitHub App | Webhook gateway, workers, bot comments on a sandbox repo | Not started |
| 4. Launch | Remaining acceptance criteria | Not started |

The full plan is in [`docs/IssueScout — Phase Plan.md`](docs/) and the requirements are in [`docs/IssueScout — Software Requirements Specification.md`](docs/). Every decision and number is written down in [`docs/build-log.md`](docs/build-log.md).

## What it does today

- **Indexes a repository** by splitting Python code into function, class and method chunks using tree-sitter (other languages fall back to line windows), and stores them in Qdrant
- **Searches three ways**: keyword (sparse), embedding similarity (dense), or both fused with reciprocal rank fusion in a single Qdrant query
- **Keeps repositories isolated**: every query is filtered by repository and version, with tests that check one repository can never see another's code
- **Evaluates itself** on the SWE-bench Lite benchmark, grouped by repository and ordered by commit, logging every run to MLflow with its configuration
- **Has a CLI** for indexing, querying and evaluation

## Results so far

Measured on the development split of SWE-bench Lite (23 instances from 6 small Python repositories). The metric of interest is whether the file that was actually changed to fix the issue shows up in the top results.

| Setup | Hit@1 | Hit@5 | Recall@10 | MRR |
|---|---|---|---|---|
| A0: line windows, keyword search | 0.304 | 0.652 | 0.783 | 0.453 |
| A1: function chunks, keyword search | 0.391 | 0.696 | 0.739 | 0.535 |
| A2: function chunks, embeddings | 0.174 | 0.478 | 0.609 | 0.317 |
| A3: A1 + A2 fused (RRF) | 0.261 | 0.739 | **0.913** | 0.467 |

How to read this honestly:

- 23 instances is small, so one instance moves Recall@10 by about 4 points. Treat these as direction, not proof.
- Function-level chunking improves ranking quality over line windows (higher Hit@1 and MRR).
- Fusion rescued every instance the keyword search missed, because embeddings bridge the vocabulary gap, but it pushed some clear keyword wins out of first place. The build log explains the trade-off and what to try next.
- Half of the remaining misses come from template boilerplate and non-code files, so the next gains are expected from better query building and file filtering rather than a fancier model.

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
uv run issuescout eval --split dev --config A3    # run the benchmark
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
  retrieval/    search over the index
  storage/      Qdrant access
  evaluation/   SWE-bench loader, metrics, runner, MLflow tracking
  cli.py        issuescout command
  api/, workers/, github/, generation/   reserved for the GitHub App phases
tests/          unit, integration (real Qdrant) and security (repository isolation) tests
docs/           requirements, phase plan, build log, gate reviews, decision records
deploy/         Docker Compose stack
eval/           benchmark instances
scripts/        measurement and safety checks (determinism, secrets, embedding cache)
```

## Design decisions worth reading

Short decision records live in [`docs/decisions/`](docs/decisions/): the technology stack, how code is chunked, the choice of vector store, and why keyword statistics are computed per repository instead of globally.

## License

MIT
