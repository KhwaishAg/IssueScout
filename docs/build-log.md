# Build log

One entry per work package: what was built, decisions and why, numbers measured.

## P0.1 Repository and tooling

**Built.** uv project (`uv.lock` committed), `src/issuescout/` with the nine packages from SRS Appendix C plus `cli.py` and `settings.py` stubs, `tests/{unit,integration,e2e,security,fixtures}`, `eval/`, `deploy/`, `.github/workflows/`. Ruff (lint + format), mypy strict, pytest, and pre-commit hooks.

**Done-when check.** `uv run pytest` passes the placeholder test, and `scripts/check_precommit_rejects.py` writes a badly formatted file, runs the hooks on it, and requires a non-zero exit (all three hooks fail on it).

**Decisions.**
- Python is pinned to `>=3.12,<3.13` so the lock file and benchmark numbers cannot drift across interpreter minors (phase plan: "pin every dependency version now").
- Pre-commit hooks are `language: system` and call `uv run`, so the hooks use exactly the locked tool versions instead of a second copy pinned in `.pre-commit-config.yaml`. Trade-off: contributors need uv on PATH.
- `pre-commit` is not in the CLAUDE.md stack list, but P0.1 names it explicitly, so it is added as a dev dependency only.
- mypy runs strict on `src` and `tests` from day one; relaxing later is easier than tightening.
- `.gitignore` already excludes `.env*`, `*.pem`, and local mirrors/caches, ahead of P0.6.

**Environment notes (Windows).** uv's managed-Python install left a dangling minor-version junction; recreated it with `mklink /J`. Windows PowerShell 5.1 `Set-Content -Encoding utf8` writes a BOM that breaks TOML parsing; files are written without a BOM.
## P0.2 Settings and logging

**Built.** `settings.py`: one frozen `pydantic-settings` class holding every Appendix B value plus service endpoints and log level. `logging.py`: structlog JSON to stdout with ISO UTC timestamp, level, and a `correlation_id` field taken from a context variable.

**Done-when check.** `tests/unit/test_settings_logging.py` (9 tests): defaults equal Appendix B; values load from environment variables; invalid values (`DENSE_TOP_K=0`) are rejected; settings are immutable; a log line parses with `json.loads` and carries the bound correlation ID (null outside a context).

**Decisions.**
- No env prefix, so the variable names are the Appendix B names. Cost: a generic name like `DRY_RUN` could collide with another tool; acceptable for a service that owns its container.
- Settings are frozen and read through a cached `get_settings()` rather than a module-level instance, so tests control the environment and nothing is read at import time.
- `conf_high` / `conf_medium` default to `None`: SRS Appendix B says they are calibrated in P2.5, so a made-up default would be a hidden tuning decision.
- Correlation ID uses `contextvars`, so it follows the call stack (and asyncio tasks) without being passed as a parameter. Celery will set it from the job envelope in P3.4.
- **Spec vs. CLAUDE.md:** SRS Appendix B has `DRY_RUN=false`; CLAUDE.md rule 7 says dry-run stays on until P3.11. The code keeps the SRS default and `.env.example` sets `DRY_RUN=true`, so development runs are dry without changing the spec.
- mypy uses the `pydantic.mypy` plugin (ships with pydantic, no new dependency).

**Dependencies added.** `pydantic-settings`, `structlog` (both in the fixed stack).
## P0.3 Docker Compose

**Built.** `deploy/compose.yaml` with Qdrant v1.15.5, MongoDB 8.0, RabbitMQ 4.1 (management), MLflow v3.4.0; one named volume each; a health check on each; `restart: unless-stopped` (NFR-AVL-02).

**Done-when check.** `docker compose -f deploy/compose.yaml up -d --wait` exited 0 with all four containers `healthy` (about 11 s from a warm image cache).

**Decisions.**
- Ports bind to `127.0.0.1` only, so nothing is exposed to the network while the databases have no authentication.
- **Authentication is deferred to P4.1.** NFR-SEC-05 requires auth on the broker and databases in production; the dev stack runs with defaults (RabbitMQ guest on localhost only, Qdrant and Mongo open). Adding it now would mean API-key/credential settings in every client before any client exists. Flagged for the Phase 4 deploy package.
- Image tags are pinned to specific versions, not `latest`, so benchmark runs are not affected by a silent service upgrade.
- Qdrant's image has no curl/wget, so its health check opens the port with bash `/dev/tcp`; MLflow's uses Python's urllib against `/health`.
- MLflow uses SQLite plus artifacts on its volume: enough for a single-developer experiment tracker, and one fewer service than a Postgres backend (Postgres is also on the banned list).
- Compose file is `deploy/compose.yaml`, per Appendix C (`deploy/`), run with `-f`.
## P0.4 CI workflow

**Built.** `.github/workflows/ci.yml`: on every push and pull request, `uv sync --locked`, `ruff format --check`, `ruff check`, `mypy`, `pytest`. Read-only token permissions, concurrency group cancels superseded runs, 15-minute timeout, uv pinned to 0.13.1.

**Verified locally.** Each CI step passes on the current tree; adding a failing test makes pytest exit 1 (the red case), then removed.

**GitHub half of "Done when" verified (2026-10-17).** Green on main: runs 39024318436 and 39024641638 succeeded. Red on a branch: throwaway branch `ci-red-check` with a failing test, run 39024672140 concluded `failure`; branch deleted. (Originally pending; text below is the earlier note.) **Earlier note:** "Green on main, red on a branch with a failing test" needs a GitHub remote. This folder had no remote, so the workflow has not run on GitHub. Outstanding until the repository is pushed (see Gate 0).

**Decisions.**
- `uv sync --locked` fails CI if `uv.lock` is out of date, so lock drift cannot reach main.
- Same commands as the pre-commit hooks, so local and CI results agree.
- Actions are pinned to major tags (`checkout@v4`, `setup-uv@v6`); SHA pinning is a P4.3 supply-chain item.
## P0.5 Doctor command

**Built.** Typer CLI (`issuescout` entry point) with `issuescout doctor [--json]`. `doctor.py` checks Qdrant (`/readyz`), MLflow (`/health`), MongoDB and RabbitMQ (TCP connect), and the Hugging Face model cache. Exit 0 if nothing failed, 1 otherwise; the failing service is named on its own line.

**Done-when evidence (real stack).** All up: four `[OK]` lines, exit 0. After `docker stop issuescout-qdrant-1`: `[FAIL] qdrant ... unreachable: ConnectError`, others OK, exit 1. Unit tests (7) cover both outcomes without a live stack.

**Decisions.**
- Protocol-level probes (HTTP, TCP) instead of `pymongo`/`pika`: no driver dependency before a package uses one. Trade-off: a TCP connect proves the port is open, not that auth or the protocol works. When P1.3 and P3.1 add real clients, doctor should switch to client pings.
- Empty model cache is a **warning**, not a failure, because models are chosen in P2.2 (SRS 5.3); it becomes a failure then.
- Checks never raise and all run every time, so one dead service cannot hide another.
- Tests stub the network probes; only the manual run above touched real services.

**Dependencies added.** `typer`, `httpx` (both in the fixed stack).
## P0.6 GitHub App setup (done)

**Built.** `github_app_id`, `github_app_private_key`, `github_webhook_secret` in settings (the latter two `SecretStr`, no defaults, masked in repr/dump; 2 tests). `docs/github-app-setup.md`: exact registration steps, the four FR-APP-01 permissions, subscribed events, where secrets live, rotation. `scripts/check_no_secrets.py`: scans every blob in all refs for key blocks, GitHub token formats, webhook-secret assignments, and secret-like file names; prints rule and path, never the match.

**Evidence so far.** Scanner exits 0 on the real history (74 objects) and exits 1 on a throwaway repo with a planted fake key block, so it can fail.

**Closed by the owner (2026-10-17).** App registered and installed on the sandbox repository by Khwaish; `.env` is untracked and ignored; scanner reports 0 problems on 100 objects. I did not touch credentials.

**Decisions.**
- Secrets arrive only via environment/`.env`; `.gitignore` also blocks `.env*` (except `.env.example`) and `*.pem` as a backstop.
- The scanner covers history, not just the working tree, because a secret deleted in a later commit is still leaked.
- Setup guide examples avoid a literal key header so the scanner does not flag the docs.
## P0.7 Decisions

**Built.** `docs/decisions/0001-stack.md`, `0002-chunking.md`, `0003-vector-store.md` (context, decision, why, alternatives rejected, consequences) and `0004-open-questions.md` answering every SRS Appendix D question. Appendix D boxes ticked in the SRS with a pointer to ADR 0004; CLAUDE.md summary updated.

**Answers.** Public repos only; no Langfuse; free hosting only; first installs on own repos; package name free on PyPI (GitHub App name confirmed at registration).

**Flag for later.** "Free only" conflicts with the SRS's one 2 vCPU / 8 GB EC2 instance (NFR-CST-01). ADR 0004 lists the options; decide at the Phase 3 gate. Phases 0 to 3 are unaffected.

**Interview notes.** Be ready to defend: why no LangChain (opaque stages vs the ablation), why a function-level chunk (human-navigable unit, fixes are made at function level), why one filtered Qdrant collection (cheap isolation, one audited search function).
## P1.1 Python chunker

**Built.** `indexing/models.py` (frozen `Chunk` plus a whitespace-normalised SHA-256 `content_hash`), `indexing/tokens.py` (token counter), `indexing/filters.py` (file selection, language and test-file detection), `indexing/chunker.py` (`chunk_file`). Python files go through tree-sitter into function, method, class-header and module chunks with qualified names, signatures, parent symbols and 1-based line ranges. Chunks over 400 tokens split into 400-token windows with 60 tokens of overlap, each carrying the signature. Everything else, and any file with a syntax error, falls back to 60-line windows with 10 lines of overlap.

**Done-when evidence.** 65 tests pass (Ruff, mypy strict clean). TC-03 on the fixture repo: exact (symbol, kind, start, end) set for nested classes, decorators, async, and module code. TC-04: a file with a syntax error yields one line-window chunk and the job continues. TC-05: a function of exactly 1,200 tokens gives 4 windows, each containing the signature, overlapping, covering lines 1 to 399. Also covered: CRLF input gives identical line numbers and hashes, invalid UTF-8 does not crash, parse-timeout fallback, every filter rule, symlinks not followed, deterministic output.

**Eye check on real code** (chunking this project's own `src/`): 53 chunks, boundaries match the function and method edges, decorators are inside their chunk, nested classes get dotted names.

**Decisions.**
- **Token counter is an approximation** (one token per word or punctuation mark) because the embedding model is not chosen until P2.2. It is injectable; P2.2 swaps in the model tokenizer. Real model counts run higher for code, so chunks will measure larger in model tokens.
- **Windows snap outward to whole lines**, so a split chunk can exceed 400 tokens by up to a partial line at each end plus the signature. Keeps line ranges exact for permalinks and the text readable. The test bounds this explicitly.
- **Fallback trigger is `root.has_error`.** tree-sitter recovers from errors, but a recovered tree can hide wrong boundaries, so any error sends the whole file to line windows (FR-IDX-10).
- **The module chunk holds only leftover top-level code** (imports, constants, `__main__` blocks), not the definitions. Its line range spans first to last leftover, and its text skips the functions in between. `_emit` takes explicit source rows so line numbers stay correct for non-contiguous chunks.
- **Class attributes are not indexed.** The SRS defines the class chunk as signature, docstring and method list, so `size = 1` in a class body is dropped. Revisit if the Phase 2 error analysis shows misses there.
- **Functions nested inside functions** stay inside their parent's chunk (no separate chunk).
- **Secret files are excluded now** (`.env*`, `*.pem`, `*.key`, `id_rsa*`), ahead of TC-20 in P4.3, since it is one table entry. `.env.example` is skipped too, which is the safe direction.
- **Symlinks are never followed** by `select_files`, so a hostile link cannot read outside the tree (NFR-SEC-11).

**Bugs found and what they cost (interview material).**
- **py-tree-sitter 0.26 on Windows:** `Point.row` and `.column` return mis-counted references. Rows above 256 come back wrong (399 instead of 398) or crash the interpreter with an access violation. Code reads points by index (`node.end_point[0]`) instead; a comment in `_end_row` explains why. Found by bisecting a crash that only appeared for functions of 300+ lines.
- **`Parser.parse(..., progress_callback=...)` also crashes** on this build, even with a trivial callback. So the 2-second parse limit (NFR-SEC-12) is checked after the parse, not enforced during it; a slow parse is discarded and the file falls back to line windows. Input size is already capped at 500 KB by the filters. A hard limit comes in P3.5 as a process-level time limit in the worker.
- Using a node after its `Tree` is garbage-collected is an access violation, so `_chunk_python` holds the tree for the whole walk.

**Dependencies added.** `tree-sitter`, `tree-sitter-python`. The grammar package was not in the CLAUDE.md list; SRS 3.7 names tree-sitter grammars as a dependency, so it was added as part of tree-sitter. Flagged here for your veto.

## P1.2 Encoders and cache

**Built.** `indexing/sparse.py`: code-aware tokenizer, hashed sparse vectors (BM25 term-frequency weights), query vectors, and `embedding_text` (path and symbol prefix). `indexing/dense.py`: `DenseEncoder` protocol, `SentenceTransformerEncoder`, SQLite-backed `EmbeddingCache`, and `embed_texts` (cache lookup, batching, dedupe, resumable). New settings for the model, revision, batch size, cache directory and BM25 constants.

**Done-when evidence.** 93 tests pass (28 new). Tokenizer cases cover camelCase, acronyms, snake_case, dotted chains, hyphens, digits. Real run of `scripts/check_embedding_cache.py` on this repo's `src/` (77 chunks, `all-MiniLM-L6-v2`, CPU): cold 4.69 s (16.4 chunks/s), warm 0.001 s, about 4,700x faster, vectors identical.

**Decisions.**
- **Identifiers keep their unsplit form and add parts.** `getUserName` gives `getusername, get, user, name`, so an issue saying "user name" and one saying `getUserName` both match (FR-IDX-12). Test `test_issue_words_match_identifier_parts` states the reason.
- **Hashing terms to CRC32 indices** instead of keeping a vocabulary. Qdrant sparse vectors need integer indices, a vocabulary would have to be stored and shared across index versions, and a hash needs none. Cost: rare collisions, handled by summing weights so indices stay unique.
- **Weights are BM25's term-frequency half only**; Qdrant's IDF modifier supplies the rest at query time. Length normalisation uses a placeholder `sparse_avgdl=120`. P1.7 measures the real mean chunk length and fixes it. Query terms weigh 1.0 and repeats are ignored.
- **Cache key = SHA-256 of (model id incl. revision, enriched text).** A new model or revision gets new keys, so vectors never mix. Because the key covers path and symbol, moving a file re-embeds it, which is correct since the input changed.
- **SQLite from the standard library** for the cache: no new dependency, one file, safe to delete. Partial progress is saved per batch, so an interrupted index resumes (groundwork for FR-IDX-15).
- **`trust_remote_code=False`.** Some embedding models, such as jina-embeddings-v2-base-code from the SRS shortlist, run third-party Python on load. The default model is Qwen3-Embedding-0.6B for that reason; P2.2 can reopen it deliberately.
- **Embedding model is provisional**, default `Qwen/Qwen3-Embedding-0.6B` (revision unpinned until P2.2 chooses). The timing check used the small MiniLM only to avoid a 1.2 GB download before it matters.

**Numbers to watch.** MiniLM manages 16 chunks/s on this CPU against NFR-PERF-06's 12 chunks/s floor. Qwen3-0.6B is roughly 25x larger, so expect it to miss that floor. P1.7 measures real indexing speed; the cache and the GPU-notebook fallback (risk R-02) are the answers.

**Dependencies added.** `sentence-transformers` (with `torch`, `transformers`, `numpy` transitively), all pinned in `uv.lock`.

## P1.3 Qdrant storage

**Built.** `storage/qdrant.py`: `ensure_collection` (named `dense` cosine and `sparse` IDF vectors, payload indexes on repo_id, installation_id, path, language, kind, is_test, index_version), deterministic `point_id`, `upsert_chunks`, the single `search_code`, `count_points`, `delete_repository`. CI now starts a Qdrant service container and waits for `/readyz`.

**Done-when evidence (real Qdrant 1.15.5).** TC-06: indexing the same chunks twice leaves the point count unchanged. TC-11: two repositories holding identical code, queried with the exact text of the other repository's chunk, return only the scoped repository's hits in dense and sparse modes; an unknown repository returns nothing; searching index version 2 never returns version 1 points. Also tested: changed chunk gets a new ID while unchanged ones keep theirs, sparse ranking puts the matching function first (IDF working), dense ranking puts the identical text first at score 1.0, `exclude_tests`, delete by repository, collection reuse and dimension-mismatch error. Full suite: 111 passed in 14 s.

**Security test.** `tests/security/test_search_isolation.py` scans `src/` and fails if any module other than `storage/qdrant.py` calls `query_points`, `search`, `scroll`, `recommend` and similar on a client, or if anything outside `storage/` imports `qdrant_client`. It also asserts `repo_id` and `index_version` are required keyword-only arguments of `search_code`. A self-test proves the scanner flags a bypass.

**Decisions.**
- **Filter by construction, not by convention.** `search_code` has no default for `repo_id` or `index_version`, both are keyword-only, and the filter is built inside. A caller cannot forget it because there is nothing to forget. The scanning test turns "never bypass it" into a CI failure.
- **Point ID = UUIDv5(repo, version, path, symbol, content hash)** per FR-IDX-13. Line numbers are deliberately not in the key, so an edit above a function changes its payload but not its ID. Byte-identical duplicate definitions of one name in one file collapse to one point.
- **`repo_id` is an integer** (SRS 6.1) with an exact-lookup index. Qdrant's tenant co-location flag exists only for keyword indexes; switching `repo_id` to a keyword is a possible optimisation if the P4.4 load test needs it.
- **Dimension check on reuse.** Changing the embedding model changes the vector size; `ensure_collection` raises instead of mixing sizes.
- **Integration tests use the Compose Qdrant locally and a service container in CI**, instead of Testcontainers: no extra dependency, and the Compose file already is the supported way to run it. Locally they skip when Qdrant is down; in CI (`CI` set) a missing Qdrant is a failure.

**Surprises worth knowing.**
- **`localhost` costs about 2 s per call on Windows** (IPv6 attempted first, then IPv4 after a timeout). Every Qdrant call took 2 s until the defaults became `127.0.0.1`, after which calls take about 10 ms. All service URLs now default to `127.0.0.1`. This also speeds up `issuescout doctor`.
- `qdrant-client` is pinned to the 1.15 line to match the 1.15.5 server; the newest client (1.19) warns about an unsupported version gap. Bump server and client together.

**Dependencies added.** `qdrant-client` (1.15.x). Not named in the CLAUDE.md list but required to use the fixed-stack Qdrant; flagged here for your veto.

## P1.4 CLI index and query

**Built.** `indexing/pipeline.py` (`index_repository`: select, chunk, embed with cache, upsert, delete stale), `indexing/source.py` (local path or shallow git clone), `retrieval/baseline.py` (`search_files`, `rank_files`), and `issuescout index` / `issuescout query` in the Typer CLI with `--json`, `--sparse-only`, `--chunking ast|lines`, `--mode sparse|dense`, `--top`. New settings: `qdrant_collection` (one collection per ablation configuration) and `state_dir`.

**Done-when evidence (real Qdrant, real model `all-MiniLM-L6-v2`).** `issuescout index src --name issuescout` indexed 15 files into 115 chunks (10 empty files skipped). `issuescout query "the embedding cache should not re-encode unchanged text" --repo issuescout` printed ranked files with symbols and line ranges. Sparse put `indexing/dense.py` first (`embed_texts`, `cache_key`); dense put `indexing/sparse.py` first and `dense.py` second. 140 tests pass in 30 s; integration tests cover index then query, re-index is a no-op, edits and deletions remove stale points, sparse-only and line-window indexes, remote clone and refresh, and the CLI through `CliRunner`.

**Decisions.**
- **Repo identity is a hash of `--name`** (56-bit, fits Qdrant's int64), so `query --repo NAME` recomputes it with no registry file and no MongoDB driver yet. Cost: two repositories given the same name share an index. Production uses GitHub's numeric repository ID (P3.5).
- **Local indexing rewrites version 1 in place** and then deletes points not in the new set, so the index equals the tree and re-runs are idempotent. The production path (P3.5) builds a new version and switches on success (FR-IDX-18); in-place is acceptable for a developer's local CLI.
- **File score = the best chunk's score**, with up to 3 distinct symbols per file (a split function's windows count once). This is the deliberate baseline; the SRS 4.5 formula and history are P2.4 so their gain can be measured.
- **Sparse-only index = no encoder loaded.** A0 and A1 never touch the 1 GB model, and a sparse-only collection has no dense vector config.
- **Remote URLs clone shallow into `.issuescout/mirrors`** with `GIT_TERMINAL_PROMPT=0` and an allow-list of protocols; nothing from the repository is executed.
- **Dense queries embed the raw text.** Some models (including the Qwen3 default) want an instruction prefix on queries; that is a P2.2 model-selection detail.
- The security scan from P1.3 caught my own new modules importing `qdrant_client`; `QdrantClient` is now re-exported from `storage/` so the rule "only storage touches Qdrant" still holds.

**Bugs and surprises worth remembering.**
- **A sparse-only index into a brand-new collection crashed** (`VectorParams(size=None)`). My first patch silently missed because Ruff had reflowed that code, and my existing sparse-only test passed only because the shared test collection already had a dense config. Found by running the real CLI; fixed, with a regression test that creates a fresh collection.
- **`localhost` again.** Indexing 15 files took 27 s because each Qdrant call waited about a second on an IPv6 attempt. The user's `.env`, copied from the earlier `.env.example`, pinned `localhost` and overrode the new default. Settings now rewrite a `localhost` host to `127.0.0.1` for service URLs (4.8 s afterwards), with a test. Lesson: a measured number (27 s for 115 chunks) was the clue; the fix was in configuration, not code.
- **`configure_logging` captured `sys.stdout` at setup**, so after the test runner closed its stream later log calls crashed. Loggers now look up stdout when created. This would also hit a service that redirects output.

**Numbers.** Dense indexing on this machine: 115 chunks in 64 s including a cold model load (1.8 chunks/s end to end here; the isolated cached-model rate from P1.2 was 16 chunks/s). Sparse-only: 115 chunks in 4.8 s, most of it one-time collection and payload-index creation.

**Dependencies added.** `gitpython` (in the fixed stack).

## P1.5 Metrics module

**Built.** `evaluation/metrics.py`: `hit_at_k`, `recall_at_k`, `reciprocal_rank`, `ndcg_at_k`, `mean`, and `evaluate` (Hit@1, Hit@5, Recall@10, MRR, nDCG@10 averaged over instances). Pure functions over lists of names, so the same code scores files and "path::symbol" functions.

**Done-when evidence (TC-21).** `tests/unit/test_metrics.py`, 14 tests. The module docstring works the example ranking [a,b,c,d,e] with gold {c,e,x} by hand: Hit@1=0, Hit@3=1, Recall@5=2/3, RR=1/3, nDCG@5 = 0.886853 / 2.130930 = 0.416181. Tests assert those literals (not recomputed from the same formula), plus perfect rankings score 1.0, no-hit scores 0, `k` cuts the list, and the ideal DCG is capped at `min(|gold|, k)`.

**Decisions.**
- **Duplicates in a ranking are removed (first occurrence kept)** before scoring. Chunk-level retrieval can list one file many times; counting each repeat would inflate recall and push true hits down. Test: `["a","a","a","c"]` still gives RR 1/2.
- **Empty gold raises** rather than scoring 0 or 1. An instance without a gold file is a loader bug (SWE-bench Lite instances all have one), and a silent score would hide it in the averages.
- **Binary relevance** for nDCG, which is what a gold file set gives. Graded core/supporting weights (FR-EVL-15) can extend this later.
- **Recall divides by the number of distinct gold items**, not by `k`, so it measures coverage of the answer rather than list length.

## P1.6 SWE-bench Lite loader

**Built.** `evaluation/swebench.py` (load both splits from Hugging Face; gold files and gold functions from the reference patch), `evaluation/gitstore.py` (bare mirrors, reading files at any commit straight from git objects), `evaluation/commit_sync.py` (`CommitIndexer`: advance one index per repository from commit to commit), `evaluation/prepare.py` (ordering, gold verification, `walk_split`), `evaluation/configs.py` (ablation presets A0 to A2, one Qdrant collection each). CLI: `issuescout dataset prepare` and `issuescout dataset index --config A0|A1|A2`. Gold labels for the dev split are committed in `eval/instances_dev.json`.

**Done-when evidence (real data, 2026-10-17).** `dataset prepare --split dev`: 23 instances over 6 repositories, **0 with a missing gold file at the base commit**. `dataset index --split dev --config A1`: all 23 indexed, **0 with a gold file absent from the index**, 6 full builds plus 17 incremental syncs, 2 min 20 s total. Same result for A0. 176 tests pass.

**Measured volume (these replace SRS 6.6 estimates; dev split, six repos).**

| Config | Chunks | Note |
| --- | --- | --- |
| A0 line windows | 15,126 | 60-line windows, 10 overlap |
| A1 function-level | 27,181 | about 1.8x A0 |

By repository for A1: pyvista 6,803, sqlfluff 6,046, pvlib 4,668, pydicom 4,720, astroid 3,661, marshmallow 1,283. The SRS assumed about 8 chunks per file; the dev repositories land at roughly 6 to 20 per source file depending on how much is data and docs. Sparse-only indexing ran at about 580 chunks/s for a full build (pyvista: 522 files, 6,803 chunks, 11.7 s). Dense indexing is the expensive part and is measured in P1.7. Disk: the six bare mirrors total 730 MB.

**Gold labels.** 21 of 23 instances have gold functions; the other two change module-level code (pydicom-1139, astroid-1268) and are scored on files only. Every instance has exactly one gold file (SWE-bench Lite's selection rule).

**Decisions.**
- **Read git objects instead of checking out.** `git ls-tree` and `git cat-file --batch` give every file at a commit without writing untrusted files to disk, and are fast. A checkout per instance would also have broken the incremental idea.
- **One living index per repository, advanced in commit order.** Instances are ordered by the base commit's committer time (not by instance ID or issue date). `git diff --name-status --no-renames` lists changes; only added and modified files are re-chunked; points of modified and deleted files are removed first. A rename is a delete plus an add (FR-SYN-04).
- **The defining test:** an index advanced through three commits equals a full index of the last commit (same paths, symbols, line ranges, point counts). A wiped collection forces a full rebuild instead of a silent partial index; the resume state file is checked against the store.
- **Changed lines, not hunk ranges, define gold functions.** SRS 10.2 says functions "that overlap the patch". A hunk's range includes three lines of context on each side, which would drag in neighbouring functions. Only removed lines count; a pure insertion is attributed to the line just before it, so an added line inside a function belongs to that function.
- **Gold function names use the chunker's own symbols** (`src/marshmallow/schema.py::src.marshmallow.schema.BaseSchema._invoke_field_validators`), so a gold name is exactly a name the retriever can return. They include the path-derived module prefix (`src.`), which differs from the Python import path; consistent everywhere, so harmless.
- **Dense indexing is not part of this package's check.** "Indexed" is proved with the sparse indexes A0 and A1; A2 needs the embedding model and runs in P1.7 through the same walk.
- **Test-split clones are not downloaded yet.** Disk is at 97% with 9.5 GB free; the test split's 12 repositories (django, sympy, matplotlib, scikit-learn and others) are several GB. `dataset prepare --split test` does it explicitly, and it is not needed until P2.6.

**Bugs found while doing it.**
- Mirror clones nested inside themselves (`.issuescout/swebench/.issuescout/swebench/...`): git ran with `cwd` set to the parent directory while the destination was a relative path. Fixed by resolving to an absolute path; found because the first real run failed with a Windows directory error.
- The diff parser treated a removed SQL comment (`-- text`, shown as `--- text`) as a file header. A header now needs `---`, `+++` and `@@` lines in a row (sqlfluff, one of the six repositories, is full of SQL). Test included.
- The parser ignored a context line that had lost its leading space; found by my own hand-written patch fixture. Blank lines inside a hunk now count as context.

**Dependencies added.** `datasets` (Hugging Face; brings `pyarrow` and `pandas`). It is the Hugging Face tooling named in the tech line but not in the CLAUDE.md fixed-stack list; flagged for your veto. `pyarrow` alone would have been the lighter alternative but needs hand-rolled download code.

## P1.7 Baseline runs (code complete; the dense run A2 is pending, see "Blocked")

**Built.** `evaluation/runner.py` (`run_config`: per-instance query with the issue text, file and function rankings, search latency, index size), `evaluation/tracking.py` (MLflow logging with full parameters, code commit, per-instance and misses artifacts; the test-split rule), `issuescout eval --split --config A0|A1|A2|all [--freeze-id]`. Retrieval now returns chunk hits, from which files and functions are ranked. The test split is refused unless a `--freeze-id` is given, the working tree is clean, and no finished test run exists for that configuration and freeze ID (CLAUDE.md rule 5).

**Results so far (dev split, 23 instances, MLflow experiment `issuescout-retrieval`, per-repository IDF).**

| Config | Hit@1 | Hit@5 | Recall@10 | MRR | nDCG@10 | function Recall@10 |
| --- | --- | --- | --- | --- | --- | --- |
| A0 line windows, keyword | 0.304 | 0.652 | 0.783 | 0.453 | 0.529 | n/a |
| A1 function chunks, keyword | 0.391 | 0.696 | 0.739 | 0.535 | 0.581 | 0.714 (21 instances) |
| A2 function chunks, embeddings | pending | | | | | |

With 23 instances, one instance is 4.3 points of Recall@10; A0 and A1 differ by one instance on Recall@10 (18 vs 17 of 23). Treat Recall@10 as indistinguishable between them. MRR, Hit@1 and nDCG favour function-level chunks. Search latency p50 about 135 ms, p95 about 500 ms (sparse, local Qdrant, includes loading term statistics). Index size per instance: mean 3,940 chunks (A1), 2,249 (A0). Indexing throughput 190 to 294 chunks/s (sparse only; includes Qdrant writes and term statistics).

**Early gate-review signals.** (a) A plain keyword search already reaches Recall@10 = 0.74 to 0.78 on dev, so goal G2 (hybrid beats the keyword baseline by 15 points) would need about 0.93; the target needs revisiting with a test-split baseline and confidence intervals. (b) Per-repository results are very uneven (pydicom 0.4 to 0.6, pvlib and marshmallow 1.0) and n is 1 to 5 per repository.

**A finding that changed the design (ADR 0005).** The first A0 results moved between identical runs. A controlled experiment showed Qdrant's IDF modifier uses collection-wide, history-dependent statistics: adding an unrelated repository moved a repository's top score from 23.77 to 34.35 and reordered results; delete and re-add of identical content moved it from 23.77 to 23.63. IDF is now computed per repository in `indexing/termstats.py`, folded into the query, and kept exact through every add and delete. After the fix: two identical runs give identical rankings in 23 of 23 instances; a cold rebuild gave 1 of 23 differing once and 0 of 23 on the next run (probable cause: exact score ties at the 50-chunk cut-off). Ties are now broken by path and line. The two A0 and A1 runs logged before the fix were deleted from MLflow as invalid. Regression tests: `tests/integration/test_idf_isolation.py`.

**Another finding: Qwen3-Embedding-0.6B is too slow for CPU indexing.** It did not finish a cold pass over 171 chunks in 15 minutes (well under 1 chunk/s), against the SRS floor of 12 chunks/s (NFR-PERF-06) and about 16 chunks/s measured for `all-MiniLM-L6-v2`. Indexing the dev split densely with it would take more than a day. The baseline A2 therefore uses MiniLM (provisional). This feeds P2.2: the shortlisted models of 137M to 600M parameters will need either a GPU notebook (risk R-02) or a smaller model.

**Decisions.**
- The query is the raw problem statement for every configuration; the query builder is P2.3. Dense queries are truncated by the model's maximum length (FR-RET-10 is P2.3).
- Function-level recall is omitted for A0 (line windows have no function chunks). Reporting 0.0 would be wrong rather than conservative.
- A test-split run is keyed by an explicit `--freeze-id`, not by commit hash, so committing a small tweak cannot reopen the test split.
- MLflow metric names cannot contain `@`; `recall@10` is logged as `recall_at_10`.
- Windows consoles use a legacy code page and MLflow prints emoji; the CLI now reconfigures stdout and stderr to never crash on a character.

**Blocked: A2 needs disk space.** The C: drive reached 100% full (20 MB free). Docker's virtual disk is 30 GB and grew by about 2 GB while indexing the benchmark into Qdrant; it never shrinks on its own. The dense run was paused (it resumes cheaply: embeddings are cached and Qdrant writes are idempotent), and the regenerable benchmark collections were dropped so Docker stops growing. A2 and the P1.7 "three runs in MLflow" check wait on about 1 GB of free space.

**Dependencies added.** `mlflow-skinny==3.4.0` (the MLflow client, matched to the 3.4.0 server in Compose). MLflow is in the fixed stack; the package name is flagged.

## P1.8 Gate 1 review

**Done.** `docs/gate-1.md` holds the checklist with evidence. SRS 6.6 now shows measured values next to the planning estimates (`scripts/measure_volumes.py`). G1 is fixed at 0.85 (NFR-QLT-01), and G2 is revised from 15 to 8 points over the stronger keyword baseline (NFR-QLT-02, AC-03). SRS 5.2 and 6.1 were edited to match the per-repository IDF decision (ADR 0005). Failure patterns from the six A1 misses are written up with the Phase 2 work that addresses each.

**Gate 1 is not fully met.** The dense baseline A2 is missing, by decision: the machine's C: drive reached 100% (Docker's virtual disk is 30 GB and grew during indexing). Rule 4 of CLAUDE.md says to stop at the gate and show the checklist; the owner waived the stop for approval but not the checklist.

**Decisions and why (interview material).**
- **Why 0.85 and not something derived from the test split:** the test split may be run once per frozen configuration, so using it to set the target would be tuning on it. The target comes from dev: best single baseline 0.78, two-variant union 0.83. It is above both, so it demands a real gain. The weakness is stated: 23 instances in six small repositories, and the test split is dominated by larger repositories.
- **Why G2 was lowered:** with a keyword baseline near 0.78, a 15-point gain needs 0.93, which no mid-size system reaches on this benchmark. The aim of G2 is "clearly better than keyword search", which a paired bootstrap interval measures directly.
- **What the misses say:** template boilerplate and non-code files, not the ranking model, cause half the misses, so the cheapest Phase 2 gains are query building and file filtering, ahead of fancier models.

**Numbers measured.** 7.5 chunks per file overall (13 to 17 for Python-heavy repositories); chunk text mean 0.95 KB; 16% of function-level chunks are split windows; keyword indexing 190 to 590 chunks/s; MiniLM dense indexing 10 to 16 chunks/s; Qwen3-0.6B under 1 chunk/s.

## P1.7 update: the dense baseline A2 ran (2026-10-17)

After disk space was freed, `issuescout eval --split dev --config A2` ran in about 12 minutes of indexing (embeddings were largely cached from the interrupted attempt) and logged MLflow run `8c39e9a0`: Hit@1 0.174, Hit@5 0.478, Recall@10 0.609 (14/23), MRR 0.317, nDCG@10 0.376, function Recall@10 0.333. Model: `all-MiniLM-L6-v2`, provisional. Three baselines are now in MLflow, so P1.7's "done when" and Gate 1 item 1 are met (docs/gate-1.md updated, Gate 1 closed).

## P2.1 Hybrid fusion

**Built.** `search_code` accepts dense, sparse or both; with both it runs two prefetches (50 chunks each, each carrying the repository and version filter) and merges them by reciprocal rank fusion in one Qdrant query, keeping the top 50 fused chunks (`fused_top_k`). A mode switch covers the five modes of FR-RET-04: sparse, dense and hybrid work; `hybrid_rerank` and `full` raise "not built yet" instead of falling back silently. Configuration A3 (hybrid) reuses A2's index: same chunks, same vectors, so no second indexing pass. `issuescout query --mode hybrid` works.

**Done-when evidence.** A3 ran on the dev split and is logged (MLflow run `5035cb01`). 200 tests pass, including four new hybrid tests against real Qdrant (union of both signals, repository isolation in every stage, determinism, fallback to dense when the query has no keywords), and the existing security test still holds because fusion lives inside the single search function.

**Results (dev, 23 instances).**

| Config | Hit@1 | Hit@5 | Recall@10 | MRR | nDCG@10 | function Recall@10 |
| --- | --- | --- | --- | --- | --- | --- |
| A0 line windows, keyword | 0.304 | 0.652 | 0.783 | 0.453 | 0.529 | n/a |
| A1 function chunks, keyword | 0.391 | 0.696 | 0.739 | 0.535 | 0.581 | 0.714 |
| A2 function chunks, embeddings | 0.174 | 0.478 | 0.609 | 0.317 | 0.376 | 0.333 |
| A3 A1 + A2 fused (RRF) | 0.261 | 0.739 | **0.913** | 0.467 | 0.571 | 0.714 |

**What fusion did, instance by instance.** It rescued exactly the four instances keyword search missed (pydicom-1139, 1256, 1413 and astroid-1333; the dense signal bridges the vocabulary gap) and lost none. Only sqlfluff-1733 (gold file at rank 18) and sqlfluff-1763 (not retrieved by any configuration) remain. Recall@10 rose from 0.739 to 0.913, +17 points, which is 4 instances of 23. That clears the revised G2 margin (8 points) on dev; dev is the tuning split, so this says the direction is right, not that the test number will match.

**The cost, stated plainly.** Rank-1 hits fell from 9 (A1) to 6 (A3), and MRR from 0.535 to 0.467. Reciprocal rank fusion uses ranks only, so a keyword hit that is clearly best (a large score gap) is treated like a marginal first place and gets pulled down when the dense list disagrees. This is the textbook weakness of RRF and the reason the reranker (P2.2) exists: it rescores the fused list with a model that sees the query and chunk together. If the reranker does not recover top-rank precision, the next options are score-aware fusion or weighting the keyword list.

**Decisions.**
- Fusion inside one Qdrant query, not in application code: one round trip, and the repository filter is applied to both prefetches by the same function that already enforced it.
- Prefetch depth 50 per signal (SRS values); fused list truncated to 50 chunks; rerank depth 30 (a later stage) is separate.
- A3 and A2 share one collection (`index="A2"` on the configuration), so adding a retrieval mode does not duplicate the index. A configuration that changes chunking or vectors gets its own.
- Hybrid search needs the query encoded by the same model as the index; the model identity is part of the logged parameters.

## P2.2 status (paused 2026-10-17, not merged)

Work is on branch `p2.2-reranker-model-selection` (WIP commit, not merged to main).

**Done.**
- Reranker stage: `retrieval/rerank.py` (`CrossEncoderReranker`, `rerank_hits`, `TimedReranker`), mode `hybrid_rerank` in `retrieve_hits`, config A4 (shares A2's index), rerank timing in logged runs, `issuescout query --mode hybrid_rerank`.
- Reranker latency on CPU, 30 candidates per query, 23 real dev queries (`scripts/bench_reranker.py`, idle machine): ms-marco-MiniLM-L-6-v2 p95 2.5 s; ms-marco-MiniLM-L-12-v2 p95 4.4 s; bge-reranker-base p95 13.0 s (fails the 8 s budget of NFR-PERF-04). bge-reranker-v2-m3 was not measured: it has about 3.5x the compute of base, so it cannot fit; the download (2.3 GB) was cancelled as unnecessary.
- A4 quality on dev (MLflow experiment `issuescout-retrieval`): all three rerankers give Recall@10 0.913 (same as A3). Top-of-list quality: MiniLM-L-6 Hit@1 0.391, MRR 0.553, nDCG@10 0.638; MiniLM-L-12 Hit@1 0.130, MRR 0.338 (worse); bge-reranker-base Hit@1 0.391, MRR 0.532, nDCG@10 0.621. Without a reranker (A3): Hit@1 0.261, MRR 0.467.
- **Reranker choice: `cross-encoder/ms-marco-MiniLM-L-6-v2`.** Same quality as the 5x slower bge-reranker-base, inside the latency budget. The model revision hash still needs pinning and the decision record needs writing.

**Left to do.**
1. Screen embedding models on the frozen pool: `scripts/screen_embeddings.py build-pools` (was running; rerun it), then `eval all-MiniLM-L6-v2 BAAI/bge-small-en-v1.5 flax-sentence-embeddings/st-codesearch-distilroberta-base sentence-transformers/all-MiniLM-L12-v2`. Qwen3-Embedding-0.6B is excluded on measured speed (under 1 chunk/s) and jina-embeddings-v2-base-code because it needs `trust_remote_code`.
2. Choose the embedding model; if it is not all-MiniLM-L6-v2, re-run A2, A3 and A4 on dev with it.
3. Pin both model revisions in settings (`embedding_revision`, `reranker_revision`, and set `reranker_model` to the chosen model; the current default is still bge-reranker-base).
4. Write the decision record (next number is 0006), add unit tests for the rerank stage (fake reranker), run the full suite, update this log, merge.

**Housekeeping.** The Hugging Face model cache was emptied to free disk (about 11.9 GB free on C:); models re-download on demand. Docker containers are still running (idle).

## P2.2 update (2026-12-10)

Models chosen and pinned (decision record 0006): `bge-small-en-v1.5` and `ms-marco-MiniLM-L-6-v2`. A2 with the new model: Recall@10 0.739 (was 0.609), Hit@1 0.391 (was 0.174), MLflow run `d47b4080`. A3 and A4 still to run: the C: drive filled up during A3. P2.3 (branch `p2.3-query-builder`) and P2.4 (branch `p2.4-scoring-history`, worktree `../IssueScout-p23`) have code and tests but no benchmark runs. The benchmark repository clones were deleted to free space and are re-cloned automatically by the next run.

## P2.2 closed (2026-12-10)

**Embedding model: `all-MiniLM-L6-v2`. Reranker: `ms-marco-MiniLM-L-6-v2`.** Both pinned; decision record 0006.

**The surprise (interview material).** `bge-small` won the screening and was better alone (A2 Recall@10 0.739 against 0.609), but worse in the pipeline: A3 0.826 against 0.913, A4 0.783 against 0.913. Lesson: in a hybrid system, judge a model by the fused result. A model that is weaker alone can add more if its mistakes differ from keyword search's.

**Done-when evidence.** NFR-PERF-04 met by the lighter reranker (p95 2.5 s for 30 candidates, budget 8 s); decision record written.

**Operations.** The C: drive filled during a run. Benchmark state now lives on another drive via `STATE_DIR`.

## P2.3 Query builder: dev results (2026-12-10)

**Built.** `retrieval/query.py`: removes template headings, comments and images; extracts paths, identifiers and error strings (double weight in keyword search); truncates long issues (FR-RET-10); files named in the issue are always candidates (FR-RET-07); test files are excluded unless the issue mentions tests. TC-10 and ten sample-issue tests pass.

| Config | Hit@1 | Hit@5 | Recall@10 | MRR | nDCG@10 | MLflow run |
| --- | --- | --- | --- | --- | --- | --- |
| A4 | 0.391 | 0.783 | 0.913 | 0.553 | 0.638 | `191a4187` |
| A4Q (A4 + query builder) | 0.435 | 0.783 | 0.870 | 0.578 | 0.643 | `643d3f7e` |

**Reading.** Mixed. One more issue has the right file first, one fewer has it in the top 10. Both are single-instance changes on 23, so neither is evidence on its own. A4 reproduced the earlier MiniLM result exactly with the pinned revision. Which part of the query builder loses the instance (test exclusion is the first suspect) is still to be checked on the per-instance results.

**Not yet run.** A4S and A5 (P2.4): the disk guard stopped the run at under 1 GB free.

## P2.4 File scoring and history (2026-12-10)

**Built.** `retrieval/aggregate.py` implements the SRS 4.5 file score; `retrieval/history.py` finds similar older issues and the files their fixes changed; configurations A4S and A5.

| Config (dev, 23 instances) | Hit@1 | Hit@5 | Recall@10 | MRR | nDCG@10 | MLflow run |
| --- | --- | --- | --- | --- | --- | --- |
| A4 hybrid + reranker | 0.391 | 0.783 | 0.913 | 0.553 | 0.638 | `191a4187` |
| A4Q + query builder | 0.435 | 0.783 | 0.870 | 0.578 | 0.643 | `643d3f7e` |
| A4S + file score | 0.478 | 0.783 | 0.913 | 0.601 | 0.672 | `cc51d23f` |
| A5 + history | 0.478 | 0.826 | 0.913 | 0.610 | 0.681 | `e8b96716` |

From A4 to A5 the right file is ranked first for 11 issues instead of 9, and is in the top five for 19 instead of 18. The file score recovered the instance the query builder had lost. History adds little (one instance in the top five). These are small counts; the test split decides.

**Decisions (interview material).**
- **Sigmoid before summing.** Cross-encoder scores are logits and often negative; adding a fraction of negative scores would punish a file for having more matches.
- **History cannot leak.** The dataset has filing dates but no closing dates, so a past issue is used only if it is older AND its fix reverse-applies cleanly to the instance's base commit, which proves it was already merged. This is conservative: a fix whose lines were edited again later is dropped.
- **History only raises files search already found**, since a file with no matching code has no lines to cite.
- `agg_alpha`, `history_beta` and the similarity floor are at their starting values; they have not been tuned.

**Done-when evidence.** A5 ran and is logged; `test_no_history_item_is_as_new_as_its_instance` and `test_a_fix_counts_only_at_commits_that_already_contain_it` pass.

## P2.5 Calibration and degraded mode (2026-12-10)

**Built.** `retrieval/confidence.py` (signal = top file score plus its lead over the fifth), `retrieval/pipeline.py` (`locate`, the full mode), degraded mode, `evaluation/calibration.py`, `scripts/calibrate.py`. Thresholds: high 1.2742, medium 0.0638.

**Calibration** on 123 issues (23 Lite dev + 100 sampled from the full SWE-bench dev split, same six repositories, none in the test split). MLflow run `b8549341`, per-issue values in `eval/calibration.json`.

| Label | Share of issues | Top file correct |
| --- | --- | --- |
| high | 30% | 70% (NFR-QLT-05 asks for at least 70%) |
| medium | 60% | 32% |
| low (bot stays silent) | 10% | 8% |

**Caveat to state in the report.** 70% is measured on the data the threshold was fitted on. Five-fold cross-validation gives 66% (on 44 results), slightly under the target, so expect high-confidence precision in the mid 60s on new issues. Medium is weak: one in three.

**Retrieval on this larger set:** Hit@1 0.415, Hit@5 0.821, Recall@10 0.760, MRR 0.585. Not comparable with the Lite numbers: these fixes often touch several files and Recall@10 counts all of them.

**Decisions.** Degraded mode is opt-in (`degraded=[]`): the bot survives a crashed model, while benchmarks fail loudly instead of silently measuring a weaker pipeline. A degraded result is never labelled high.

**Done-when evidence.** Precision at high confidence reported above; TC-25 passes (`test_tc25_a_failing_reranker_falls_back_to_the_fused_ranking`).

## P2.6 notes (2026-12-11)

**Sample.** The test run uses a stratified sample of 100 of the 300 test instances (each repository keeps its share, fixed seed), chosen by the owner to save time. The report must say so.

**GPU for indexing.** An RTX 3050 laptop GPU embeds 194 chunks/s against 18 on the CPU (1,000 real chunks), with identical vectors (cosine similarity 1.000000). Setting `EMBEDDING_DEVICE=cuda`; the CUDA build of PyTorch lives in a separate environment, so the lock file and CI stay CPU-only. The reranker stays on the CPU so reported query latencies match the target server.

## P2.6 Full ablation (2026-12-11)

**Test split**, stratified sample of 100, freeze `phase2-v1`, code `0bb5eb3`. Each configuration was run once.

| Config | Hit@1 | Hit@5 | Recall@10 | MRR | nDCG@10 | MLflow run |
| --- | --- | --- | --- | --- | --- | --- |
| A0 line windows, keyword | 0.380 | 0.570 | 0.650 | 0.477 | 0.514 | `c3f4ad35` |
| A1 function chunks, keyword | 0.370 | 0.540 | 0.600 | 0.444 | 0.478 | `670fd33c` |
| A2 function chunks, embedding | 0.280 | 0.610 | 0.770 | 0.425 | 0.504 | `e00c11ce` |
| A3 hybrid | 0.360 | 0.630 | 0.760 | 0.490 | 0.551 | `212b2af2` |
| A4 hybrid + reranker | 0.270 | 0.620 | 0.770 | 0.420 | 0.501 | `71798187` |
| A5 full pipeline | 0.310 | 0.680 | 0.810 | 0.468 | 0.548 | `3d793cc2` |

- **G2 met:** A5 beats the best keyword baseline (A0) by 16 points of Recall@10 (95% interval 8 to 23, paired).
- **G1 not met:** Recall@10 is 0.81 against a target of 0.85. The interval (0.73 to 0.89) includes the target.
- **Keyword search ranks first better than the full pipeline** (Hit@1 0.38 against 0.31): the models find more files but order the top of the list worse. The reranker alone (A3 to A4) lowered Hit@1 by 9 points.
- **Confidence does not hold up:** the top file is right for 38% of high-confidence issues, against 70% on calibration data and the target in NFR-QLT-05.
- **Failure pattern:** in many misses a documentation or changelog file ranks first. Excluding or down-weighting docs is the first thing to try, on the development split, under a new freeze.

**Sensitivity studies** (development split, 23 issues, A5, one setting changed at a time):

| Setting | Value | Hit@1 | Hit@5 | Recall@10 | MRR | Rerank p50 | MLflow run |
| --- | --- | --- | --- | --- | --- | --- | --- |
| default (50 candidates, depth 30, 400 tokens) | | 0.478 | 0.826 | 0.913 | 0.610 | 2.1 s | `d9336a22` |
| candidates per search | 30 | 0.478 | 0.826 | 0.913 | 0.610 | 2.1 s | `c5d3bbb3` |
| candidates per search | 100 | 0.478 | 0.826 | 0.913 | 0.611 | 2.0 s | `c9854fc3` |
| rerank depth | 10 | 0.478 | 0.913 | 0.913 | 0.659 | 0.7 s | `813ea2a7` |
| rerank depth | 50 | 0.478 | 0.826 | 0.913 | 0.602 | 3.4 s | `d354d108` |
| chunk tokens | 200 | 0.435 | 0.826 | 0.913 | 0.591 | 2.4 s | `16e76f22` |
| chunk tokens | 800 | 0.478 | 0.783 | 0.870 | 0.592 | 2.5 s | `f3e7e897` |

- Candidate count makes no difference, and 400-token chunks are as good as or better than 200 and 800.
- Rerank depth 10 is better than 30 on Hit@5 (2 issues of 23) and three times faster. It was **not** adopted: the test split has already been run for this freeze, so changing it means a new freeze and a new test run.

## P2.7 Report generator (2026-12-11)

**Built.** `evaluation/report.py` and `issuescout report --freeze-id phase2-v1`, which writes `eval/report.md`: the ablation table with intervals, the targets, confidence precision, Recall@10 per repository, latency and every miss.

**Decision.** The report reads only what MLflow stored, including per-issue results, and recomputes the intervals from them (1,000 resamples, SRS 10.6). No number in it is typed by hand.

**Done-when evidence.** One command rebuilt the report from the six stored test runs. Reranking p95 is 2.2 s in A5 and 3.4 s in A4, inside the 8 s of NFR-PERF-04.

## P2.8 CI quality gate (2026-12-11)

**Built.** `evaluation/gate.py`, `issuescout gate`, `.github/workflows/gate.yml`, `eval/baseline.json`. It runs the full pipeline on the 23 development issues and exits with code 3 if Recall@10 is more than 2 points below the baseline.

**Decisions.**
- **Cache the index, test the search.** Indexing is the slow part, so it is saved once as a Qdrant snapshot (509 MB, 90,626 chunks). The cache key is a hash of the indexing code and settings, so a chunker change rebuilds it and a search change does not.
- **Development issues only**, so the gate can run on every pull request without touching the test split.
- Creating the snapshot needs a longer client timeout than Qdrant's default 5 seconds; the first build failed on this.

**Done-when evidence (TC-22), run locally.**

| Code | Recall@10 | Baseline | Exit code |
| --- | --- | --- | --- |
| `p2.8-ci-quality-gate` | 0.913 | 0.913 | 0, passed |
| `demo/broken-retriever` (`538d108`, file order reversed) | 0.478 | 0.913 | 3, failed |

A normal run takes about two and a half minutes on the laptop with the index cached.

## P2.9 Gate review (2026-12-11)

**Done.** Configuration frozen as tag `phase2-v1` (`0bb5eb3`), headline table in the README, resume bullets in `docs/resume-bullets.md`, checklist in `docs/gate-2.md`. G2 is met; G1 (0.81 against 0.85) and confidence precision (38% against 70%) are not.

**Done-when evidence.** `docs/resume-bullets.md` maps every measured number to its place in `eval/report.md`.

## P3.1 State store (2026-12-11)

**Built.** `storage/mongo.py`: `StateStore`, the only code that talks to MongoDB, with the eight collections of SRS 6.3 and the indexes of 6.4. New settings `delivery_ttl_days` (7) and `job_ttl_days` (30). CI now runs a MongoDB service.

**Decisions (interview material).**
- **The database blocks duplicates, not the code.** The delivery GUID is the primary key and responses have a unique index, so two workers racing on the same webhook cannot both win. "Check, then insert" has a gap between the two steps.
- **Claim before replying.** A worker reserves (repository, issue, kind) before generating a comment, which is what makes "one comment per issue" hold under retries.
- **TTL only on `finished_at` for jobs**, so MongoDB never deletes a job that is still queued or running.
- **Added `pymongo`**, the official driver for MongoDB, which is in the fixed stack.

**Not built yet.** Reducing 180-day-old responses and feedback to counts (SRS 6.5) is a scheduled job, left for when the scheduler exists.

**Done-when evidence.** `test_the_same_delivery_id_cannot_be_inserted_twice` and the other state store tests pass against a real MongoDB.

## P3.2 GitHub client (2026-12-11)

**Built.** `github/auth.py` (app JWT), `github/client.py` (installation tokens, rate limits, pagination, GraphQL, post and edit comment, dry run), and a fake GitHub server in `tests/stubs/github.py`. New dependencies: `pyjwt[crypto]` (approved by the owner), `fastapi` and `uvicorn` (already in the stack).

**Decisions (interview material).**
- **Tokens only in a Python dictionary**, in a class with no `repr`, so a traceback or log line cannot print one. A test runs a whole flow with debug logging and searches the output for the token and the key.
- **Dry run lives in the client**, in the two methods that write, so no caller can forget it.
- **A fake server that speaks HTTP** rather than mocked methods: it checks the JWT signature, so a broken login fails in tests.
- The key in `.env` had both real newlines and `\n` written out, which leaves blank lines that make a PEM key unreadable. The loader now drops them.

**Done-when evidence.** The app (`issuescout-dev-khwaishag[bot]`) posted and edited [a comment on the sandbox](https://github.com/KhwaishAg/issuescout-sandbox/issues/1#issuecomment-7621962813), with the owner's approval. `test_no_token_or_key_reaches_the_logs` passes.

## P3.3 Webhook gateway (2026-12-11)

**Built.** `api/app.py` (`POST /webhooks/github`, `/healthz`, `/readyz`), `api/routing.py` (event to jobs), `workers/jobs.py` (the job envelope of SRS 8.4). New setting `webhook_max_bytes`.

**Decisions (interview material).**
- **Verify the signature on the raw bytes, with a constant-time comparison**, before parsing anything.
- **Record the delivery, then queue; undo the record if queueing fails** and answer 503. Otherwise GitHub's redelivery would be dropped as a repeat and the event lost (NFR-REL-01).
- **Routing is a pure function**, so each row of the event table is tested without a server.
- **Job IDs derive from the delivery ID**, so the same webhook always makes the same job.

**Done-when evidence.** `test_tc01_...` and `test_tc02_...` pass in `tests/unit/test_webhook_gateway.py`.

## P3.4 Queue and workers (2026-12-11)

**Built.** `workers/runner.py` (record, lock, retry, dead-letter), `workers/queue.py` (Celery on RabbitMQ, the queues of SRS 8.4), a lock in MongoDB. CI now runs a RabbitMQ service.

**Decisions (interview material).**
- **The rules live outside Celery.** `JobRunner` is plain Python, so retry and lock behaviour is tested without a broker; Celery only delivers messages.
- **Priority by separate workers.** AMQP has no priority between queues, so one worker serves only the reply queues and a long index never delays a comment.
- **No acknowledged job is lost:** persistent messages, publisher confirms, and a message is removed only after the job finishes.
- **A per-repository lock with an expiry**, renewed while the job runs, so a crashed worker cannot block a repository for ever. It adds a `locks` collection to those in SRS 6.3.
- **Retries:** FR-OPS-04 and NFR-REL-03 give three retries (after 30 s, 2 min, 10 min), so a job runs four times before the dead-letter queue. SRS 8.4 and the phase plan say "failed three times"; the requirement was followed.

**Done-when evidence.** `test_a_job_that_always_fails_lands_in_the_dead_letter_queue` passes against a real RabbitMQ.

## P3.5 Install and index flow (2026-12-11)

**Built.** `indexing/repository.py` (versioned full index with size limits), `workers/repositories.py` (install, re-index, delete), `workers/main.py` (the worker process). The git mirror code moved from `evaluation/` to `indexing/mirror.py`.

**Decisions (interview material).**
- **Blue-green indexing.** A rebuild writes version n+1 while searches use version n; one database write switches over. A crash leaves the old index serving.
- **Resume for free.** Point IDs are deterministic, so a retried build asks which chunks already exist and embeds only the rest.
- **The token goes to git through an environment variable**, so it is not in the command line, the clone URL or the mirror's config file.
- **Models load on first use**, so a worker that only deletes data stays small.

**Not built.** FR-IDX-19 asks for the old version to be deleted 24 hours after the switch; it is deleted at the start of the next rebuild, because there is no scheduler yet.

**Done-when evidence.** `test_tc17_uninstalling_deletes_points_records_and_the_mirror` and `test_tc24_a_failed_reindex_leaves_the_previous_index_in_use` pass against real Qdrant and MongoDB.

## P3.6 Incremental sync (2026-12-11)

**Built.** `sync_index` in `indexing/repository.py` and the `index.sync` handler: diff the indexed commit against the new head, rewrite changed files, delete what disappeared, and schedule a full index after a force push.

**Decisions (interview material).**
- **Rewrite every chunk of a changed file, embed only the changed ones.** An untouched function may have moved to other lines, and permalinks need the new numbers; the embedding cache makes rewriting it free.
- **Sync to the current head, not to the pushed commit**, and delay the job 60 seconds. A burst of pushes is handled once and the other jobs find nothing to do.
- **A force push is detected with `git merge-base --is-ancestor`**; patching with a diff from a commit that is no longer in history would corrupt the index.

**Not built.** The daily check that the index matches the branch head (FR-SYN-08) needs the scheduler.

**Done-when evidence.** TC-07, TC-08 and TC-09 pass in `tests/integration/test_incremental_sync.py`.

## P3.7 Live history (2026-12-11)

**Built.** `github/history.py` (GraphQL queries), `workers/history.py` (ingest after install, add on close), and the `issues` collection of SRS 6.2.

**Decisions (interview material).**
- **GraphQL, not REST:** one query returns 50 issues with their closing pull requests and changed files; REST would take several calls per issue.
- **A second search function, with the same rule.** Past issues live in their own collection and are searched only by `search_issues`, which requires a repository ID like `search_code`. The security test covers both.
- **History is fetched by a separate job after indexing**, so a failure there does not stop the code index from being usable.

**Done-when evidence.** Tested against the fake GitHub in `tests/integration/test_live_history.py`. **Not yet checked on the real sandbox**, which has no closed issues with merged pull requests.

## P3.8 Response flow (2026-12-11)

**Built.** `workers/respond.py` (the gates, abstention, daily cap, `/issuescout locate`, dry run, one record per decision) and `workers/config.py` (per-repository settings). The comment renderer is a placeholder until P3.10.

**Decisions (interview material).**
- **Posting once is protected three ways:** a lock per issue, a unique record per issue, and a hidden marker in the comment. The marker covers the gap the database cannot: the worker dies after GitHub accepts the comment but before the ID is saved.
- **Silence is recorded too**, with its reason, so "why did the bot not reply?" has an answer and the abstention rate can be measured.
- **A direct request skips the automatic gates** (short body, excluded label, auto-comment off) but not "paused", and is limited to 3 runs per issue.
- **An edited issue gets one more try**, and only if the bot stayed silent the first time.

**Done-when evidence.** TC-12, TC-16 and TC-23 pass in `tests/integration/test_response_flow.py` (14 tests), against real Qdrant and MongoDB and the fake GitHub.

## P3.10 Comment renderer (2026-12-11)

**Built.** `rendering/comment.py`: a pure function from data to Markdown.

**Decisions (interview material).**
- **Permalinks use the indexed commit SHA**, not the branch, so they still point at the right lines after later pushes.
- **Every link is built by the renderer.** Old issue titles are untrusted too, so they are stripped of links, HTML and mentions.
- **One link per function, none on the file name.** Linking both made five files overflow the 4,000-character limit by themselves.
- **Snapshot tests are plain files** in `tests/unit/snapshots/`; a snapshot library would be one more dependency for a string comparison.

**Done-when evidence.** TC-16 (`tests/integration/test_response_flow.py`) and TC-19 plus two snapshots (`tests/unit/test_comment.py`) pass.

## P3.9 Generator (2026-12-11)

**Built.** `generation/llm.py` (one OpenAI-compatible call: Groq first, Ollama as fallback, waits out rate limits within the deadline) and `generation/generator.py` (prompt, Pydantic schema, one repair attempt, verification).

**Decisions (interview material).**
- **A sentence survives only if every citation it gives was supplied.** A model that invents one source is not trusted about the rest of that sentence.
- **Prompt injection is limited by design, not by the prompt.** The model has no tools, its output is stripped of links, HTML, mentions and issue references, and the renderer builds every link. TC-15 uses a fake model that obeys the attacker completely.
- **Failure is cheap:** timeout, bad JSON twice, or no model configured all give the comment with files and no prose.

**Model comparison** (`scripts/compare_llms.py`, 5 cases, MLflow experiment `generator-comparison`, RTX 3050 4 GB):

| Local model | Usable answers | Sentences kept | Median time | Within 20 s |
| --- | --- | --- | --- | --- |
| qwen3.5 | 3 of 5 | 90% | 79 s | 0 of 5 |
| deepseek-coder-v2 | 3 of 5 | 100% | 47 s | 0 of 5 |

Neither local model is usable within the 20-second limit on this machine. **Not yet done:** the same comparison on Groq, which needs an API key. The default `LLM_MODEL` is therefore unverified.

**Done-when evidence.** TC-13, TC-14 and TC-15 pass (`tests/unit/test_generator.py`, `tests/integration/test_response_flow.py`).

## P3.11 End-to-end run (2026-12-11, sandbox part still open)

**Built.** `tests/integration/test_end_to_end.py`: signed webhooks into the real gateway, RabbitMQ, a Celery worker, MongoDB, Qdrant and git, with a fake GitHub and fake models. It runs in CI. `api/main.py` starts the gateway.

**Bug it found.** The embedding cache's SQLite connection could only be used by the thread that created it, so every index job failed on a worker thread. Fixed with a shared connection and a lock. No unit test had crossed a thread.

**Local rehearsal** (`python -m scripts.rehearse_sandbox`: sample project in `eval/sandbox/`, real embedding model and reranker, dry run): 7 of 10 as expected. All 3 vague issues got silence. All 7 clear issues had the right file ranked first, but 3 of them scored below the confidence threshold, so nothing would be posted. The threshold was calibrated on large SWE-bench repositories; it was **not** changed to fit this sample.

## First run against real GitHub (2026-12-11, dry run)

The real gateway and worker started, signed in to GitHub with the app key, accepted signed webhooks and cloned from github.com. The sandbox repository has no commits, which crashed the index job on every retry and left the repository stuck. Now it is marked failed with the reason, and the first push indexes it (`test_an_empty_repository_is_indexed_once_code_is_pushed`). The webhooks were built locally; delivery from GitHub itself is still untested.

With sample code added to the sandbox: 9 files and 30 chunks indexed from github.com; the ten scripted issues in dry run gave 7 of 10, the same as the local rehearsal; 29 of 29 permalinks resolved to existing lines.

## Webhooks from the real GitHub (2026-12-11, dry run)

A Cloudflare quick tunnel (`cloudflared`, no account) forwards GitHub's webhooks to the local gateway; chosen over smee.io, which needs Node. The signature check passes with the real webhook secret and unsigned requests get 401. A real delivery resent twice by GitHub was processed once. Retrieval quality gate passed on GitHub ([run 48806449050](https://github.com/KhwaishAg/IssueScout/actions/runs/48806449050), 72 minutes).
