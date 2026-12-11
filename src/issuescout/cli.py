"""Command-line interface. Exit codes follow SRS 8.6: 0 success, 1 runtime failure, 2 usage."""

import json
import sys
from pathlib import Path
from typing import Annotated, Literal

import typer

from issuescout.doctor import all_reachable, run_checks
from issuescout.evaluation.commit_sync import SyncStats
from issuescout.evaluation.configs import CONFIGS
from issuescout.evaluation.gate import (
    MAX_DROP,
    build_bundle,
    index_key,
    read_baseline,
    run_gate,
)
from issuescout.evaluation.history_source import benchmark_history
from issuescout.evaluation.prepare import (
    PreparedInstance,
    gold_files_indexed,
    prepare_split,
    walk_split,
    write_instances_json,
)
from issuescout.evaluation.report import build_report, load_runs
from issuescout.evaluation.runner import RunResult, run_config
from issuescout.evaluation.sampling import stratified_sample
from issuescout.evaluation.swebench import load_instances
from issuescout.evaluation.tracking import (
    EvalGuardError,
    check_test_split_allowed,
    code_version,
    find_existing_runs,
    log_run,
)
from issuescout.indexing.dense import DenseEncoder, EmbeddingCache, SentenceTransformerEncoder
from issuescout.indexing.pipeline import (
    CLI_INDEX_VERSION,
    IndexStats,
    index_repository,
    repo_id_for_name,
)
from issuescout.indexing.source import SourceError, default_name, is_remote, resolve_source
from issuescout.logging import configure_logging
from issuescout.retrieval.baseline import RankedFile, search_files
from issuescout.retrieval.rerank import CrossEncoderReranker, Reranker
from issuescout.settings import Settings, get_settings
from issuescout.storage.qdrant import make_client

app = typer.Typer(help="IssueScout: find the code behind an issue.", no_args_is_help=True)

JsonOption = Annotated[bool, typer.Option("--json", help="Machine-readable output.")]

dataset_app = typer.Typer(
    help="SWE-bench Lite: prepare and index the evaluation data.", no_args_is_help=True
)
app.add_typer(dataset_app, name="dataset")


@app.callback()
def main() -> None:
    """IssueScout command-line tools."""
    # Windows consoles default to a legacy code page; never crash on a character (MLflow,
    # for one, prints emoji) just because the terminal cannot show it.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    configure_logging(get_settings().log_level)


def make_encoder(settings: Settings) -> DenseEncoder:
    """The dense encoder for this run. A function so tests can substitute a fake."""
    return SentenceTransformerEncoder.from_settings(settings)


def make_reranker(settings: Settings) -> Reranker:
    """The cross-encoder for this run. A function so tests can substitute a fake."""
    return CrossEncoderReranker.from_settings(settings)


@app.command()
def doctor(as_json: JsonOption = False) -> None:
    """Check that every service is reachable and report the model cache."""
    results = run_checks(get_settings())
    ok = all_reachable(results)
    if as_json:
        typer.echo(json.dumps({"ok": ok, "checks": [r.as_dict() for r in results]}, indent=2))
    else:
        for r in results:
            typer.echo(f"[{r.status.upper():<4}] {r.name:<12} {r.detail}")
        typer.echo("All services reachable." if ok else "Some services are unreachable.")
    raise typer.Exit(code=0 if ok else 1)


@app.command()
def index(
    source: Annotated[str, typer.Argument(help="Local directory or git URL to index.")],
    name: Annotated[
        str | None, typer.Option(help="Repository name (default: from source).")
    ] = None,
    sparse_only: Annotated[
        bool, typer.Option("--sparse-only", help="Skip embeddings; build a keyword-only index.")
    ] = False,
    chunking: Annotated[
        str, typer.Option(help="'ast' (functions and classes) or 'lines' (fixed windows).")
    ] = "ast",
    as_json: JsonOption = False,
) -> None:
    """Index a repository so it can be queried."""
    if chunking not in ("ast", "lines"):
        raise typer.BadParameter("must be 'ast' or 'lines'", param_hint="--chunking")
    settings = get_settings()
    try:
        root = resolve_source(source, settings)
    except SourceError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    repo_name = name or (default_name(source) if is_remote(source) else root.name)
    try:
        encoder = None if sparse_only else make_encoder(settings)
        cache = None if sparse_only else EmbeddingCache(settings.state_dir / "embeddings")
        stats = index_repository(
            root,
            name=repo_name,
            settings=settings,
            client=make_client(settings),
            encoder=encoder,
            cache=cache,
            ast=chunking == "ast",
        )
    except Exception as exc:  # network and model errors: report plainly, exit 1
        typer.echo(f"error: indexing failed: {type(exc).__name__}: {exc}", err=True)
        typer.echo("hint: is the stack running? try `issuescout doctor`", err=True)
        raise typer.Exit(code=1) from exc
    _print_stats(stats, as_json)


def _print_stats(stats: IndexStats, as_json: bool) -> None:
    payload = {
        "name": stats.name,
        "repo_id": stats.repo_id,
        "commit": stats.commit_sha,
        "files": stats.files,
        "chunks": stats.chunks,
        "removed_stale": stats.removed_stale,
        "skipped": stats.skipped,
        "seconds": round(stats.seconds, 2),
        "chunks_per_second": round(stats.chunks_per_second, 1),
        "embedding_cache_hits": stats.embed_cache_hits,
        "embedding_cache_misses": stats.embed_cache_misses,
    }
    if as_json:
        typer.echo(json.dumps(payload, indent=2))
        return
    skipped = ", ".join(f"{k}={v}" for k, v in sorted(stats.skipped.items())) or "none"
    typer.echo(f"indexed {stats.name} @ {stats.commit_sha[:7]}")
    typer.echo(f"  files {stats.files}, chunks {stats.chunks}, removed stale {stats.removed_stale}")
    typer.echo(f"  skipped: {skipped}")
    typer.echo(f"  {stats.seconds:.1f}s ({stats.chunks_per_second:.1f} chunks/s)")


@app.command()
def query(
    text: Annotated[str, typer.Argument(help="Issue text or question to search for.")],
    repo: Annotated[str, typer.Option(help="Repository name given to `index`.")],
    mode: Annotated[
        str, typer.Option(help="'sparse', 'dense', 'hybrid' or 'hybrid_rerank'.")
    ] = "sparse",
    top: Annotated[int, typer.Option(min=1, help="Files to show.")] = 10,
    as_json: JsonOption = False,
) -> None:
    """Print the files and functions most likely related to the text."""
    modes: dict[str, Literal["sparse", "dense", "hybrid", "hybrid_rerank"]] = {
        "sparse": "sparse",
        "dense": "dense",
        "hybrid": "hybrid",
        "hybrid_rerank": "hybrid_rerank",
    }
    if mode not in modes:
        raise typer.BadParameter(f"must be one of {', '.join(modes)}", param_hint="--mode")
    search_mode = modes[mode]
    settings = get_settings()
    try:
        files = search_files(
            text,
            client=make_client(settings),
            repo_id=repo_id_for_name(repo),
            index_version=CLI_INDEX_VERSION,
            mode=search_mode,
            settings=settings,
            encoder=make_encoder(settings) if search_mode != "sparse" else None,
            reranker=make_reranker(settings) if search_mode == "hybrid_rerank" else None,
            use_query_builder=True,
        )[:top]
    except Exception as exc:
        typer.echo(f"error: query failed: {type(exc).__name__}: {exc}", err=True)
        typer.echo("hint: has this repository been indexed? try `issuescout index`", err=True)
        raise typer.Exit(code=1) from exc
    _print_files(files, repo, as_json)


def _print_files(files: list[RankedFile], repo: str, as_json: bool) -> None:
    if as_json:
        payload = [
            {
                "rank": i,
                "path": f.path,
                "score": f.score,
                "symbols": [
                    {
                        "symbol": s.symbol,
                        "kind": s.kind,
                        "start_line": s.start_line,
                        "end_line": s.end_line,
                    }
                    for s in f.symbols
                ],
            }
            for i, f in enumerate(files, 1)
        ]
        typer.echo(json.dumps(payload, indent=2))
        return
    if not files:
        typer.echo(f"no results (is {repo!r} indexed? run `issuescout index <path> --name {repo}`)")
        return
    for i, f in enumerate(files, 1):
        typer.echo(f"{i:>2}. {f.path}  (score {f.score:.3f})")
        for s in f.symbols:
            typer.echo(f"      {s.symbol}  L{s.start_line}-{s.end_line}  [{s.kind}]")


def _check_split(split: str) -> Literal["dev", "test"]:
    if split not in ("dev", "test"):
        raise typer.BadParameter("must be 'dev' or 'test'", param_hint="--split")
    return "dev" if split == "dev" else "test"


@dataset_app.command("prepare")
def dataset_prepare(
    split: Annotated[str, typer.Option(help="'dev' (23 instances) or 'test' (300).")] = "dev",
    out: Annotated[Path | None, typer.Option(help="Write gold labels to this JSON file.")] = None,
) -> None:
    """Download a split, clone its repositories, order instances by commit, verify gold files."""
    settings = get_settings()
    try:
        prepared = prepare_split(_check_split(split), settings)
    except Exception as exc:
        typer.echo(f"error: prepare failed: {type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    missing = [p for p in prepared if not p.gold_files_present]
    current = ""
    for p in prepared:
        if p.instance.repo != current:
            current = p.instance.repo
            typer.echo(f"\n{current}")
        funcs = len(p.instance.gold_functions)
        ok = "ok" if p.gold_files_present else "GOLD FILE MISSING"
        typer.echo(
            f"  {p.order + 1:>2}. {p.instance.instance_id:<40} {p.instance.base_commit[:9]}  "
            f"gold files {len(p.instance.gold_files)}, functions {funcs}  [{ok}]"
        )
    typer.echo(f"\n{len(prepared)} instances; {len(missing)} with a missing gold file")
    if out is not None:
        write_instances_json(prepared, out)
        typer.echo(f"wrote {out}")
    raise typer.Exit(code=1 if missing else 0)


@dataset_app.command("index")
def dataset_index(
    split: Annotated[str, typer.Option(help="'dev' or 'test'.")] = "dev",
    config: Annotated[str, typer.Option(help="Ablation configuration: A0, A1 or A2.")] = "A1",
) -> None:
    """Index every instance of a split, one repository advancing commit by commit."""
    name = config.upper()
    if name not in CONFIGS:
        raise typer.BadParameter(f"choose one of {', '.join(CONFIGS)}", param_hint="--config")
    cfg = CONFIGS[name]
    settings = get_settings()
    client = make_client(settings)
    encoder = make_encoder(settings) if cfg.needs_dense else None
    cache = EmbeddingCache(settings.state_dir / "embeddings") if cfg.needs_dense else None
    bad: list[str] = []

    def visit(item: PreparedInstance, stats: SyncStats) -> None:
        ok = gold_files_indexed(item, client, cfg.collection)
        if not ok:
            bad.append(item.instance.instance_id)
        verdict = "yes" if ok else "NO"
        typer.echo(
            f"  {item.instance.instance_id:<40} {stats.mode:<11} files {stats.files_indexed:>5} "
            f"chunks {stats.chunks:>6}  {stats.seconds:>6.1f}s  gold indexed: {verdict}"
        )

    try:
        prepared = prepare_split(_check_split(split), settings)
        typer.echo(f"config {cfg.name}: {cfg.description} -> collection {cfg.collection}")
        walk_split(
            prepared,
            settings,
            config=cfg,
            client=client,
            encoder=encoder,
            cache=cache,
            visit=visit,
        )
    except Exception as exc:
        typer.echo(f"error: dataset index failed: {type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"\n{len(prepared)} instances indexed; {len(bad)} with a gold file not in the index")
    raise typer.Exit(code=1 if bad else 0)


@app.command("eval")
def eval_command(
    split: Annotated[str, typer.Option(help="'dev' (tune here) or 'test' (once per freeze).")] = (
        "dev"
    ),
    config: Annotated[str, typer.Option(help="A0 to A5, a variant such as A4Q, or all.")] = "all",
    sample: Annotated[
        int | None,
        typer.Option(help="Run a stratified sample of this many instances (fixed seed)."),
    ] = None,
    freeze_id: Annotated[
        str | None, typer.Option(help="Name of the frozen configuration; required for 'test'.")
    ] = None,
    no_log: Annotated[bool, typer.Option("--no-log", help="Do not write to MLflow.")] = False,
) -> None:
    """Index a split with each configuration, score every instance, and log to MLflow."""
    chosen = list(CONFIGS) if config.lower() == "all" else [config.upper()]
    unknown = [c for c in chosen if c not in CONFIGS]
    if unknown:
        raise typer.BadParameter(
            f"unknown {unknown}; choose from {list(CONFIGS)} or all", param_hint="--config"
        )
    split_name = _check_split(split)
    settings = get_settings()
    client = make_client(settings)
    _, dirty = code_version()
    try:
        check_runs = split_name == "test" and not no_log
        existing = find_existing_runs(settings.mlflow_tracking_uri) if check_runs else []
        for name in chosen:
            check_test_split_allowed(split_name, name, freeze_id, dirty, existing)
    except EvalGuardError as exc:
        typer.echo(f"refused: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    try:
        instances = None
        if sample is not None:
            instances = stratified_sample(load_instances(split_name), sample)
        prepared = prepare_split(split_name, settings, instances)
        for name in chosen:
            cfg = CONFIGS[name]
            encoder = make_encoder(settings) if cfg.needs_dense else None
            cache = EmbeddingCache(settings.state_dir / "embeddings") if cfg.needs_dense else None
            reranker = make_reranker(settings) if cfg.needs_reranker else None
            history_for = None
            if cfg.history and encoder is not None:
                repos = {p.instance.repo for p in prepared}
                history_for = benchmark_history(settings, encoder, cache, repos)
            typer.echo(
                f"\n=={cfg.name}: {cfg.description} ({split_name}, {len(prepared)} instances)"
            )
            result = run_config(
                prepared,
                settings,
                config=cfg,
                split=split_name,
                client=client,
                encoder=encoder,
                cache=cache,
                reranker=reranker,
                history_for=history_for,
            )
            result.sample_size = sample
            run_id = None
            if not no_log:
                run_id = log_run(
                    result,
                    settings,
                    model_id=encoder.model_id if encoder else None,
                    reranker_id=reranker.model_id if reranker else None,
                    freeze_id=freeze_id,
                )
            _print_run(result, run_id)
    except Exception as exc:
        typer.echo(f"error: eval failed: {type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command()
def report(
    freeze_id: Annotated[str | None, typer.Option(help="Frozen configuration to report.")] = None,
    split: Annotated[str, typer.Option(help="'test' or 'dev'.")] = "test",
    output: Annotated[Path, typer.Option(help="Markdown file to write.")] = Path("eval/report.md"),
) -> None:
    """Rebuild the evaluation report from the runs stored in MLflow."""
    split_name = _check_split(split)
    settings = get_settings()
    try:
        runs = load_runs(settings.mlflow_tracking_uri, split_name, freeze_id)
        text = build_report(runs, settings, split=split_name, freeze_id=freeze_id)
    except Exception as exc:
        typer.echo(f"error: report failed: {type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding="utf-8", newline="\n")
    typer.echo(f"wrote {output} from {len(runs)} runs: {', '.join(sorted(runs))}")


@app.command()
def gate(
    bundle: Annotated[Path, typer.Option(help="Where the prepared gate indexes live.")] = Path(
        ".gate"
    ),
    build: Annotated[bool, typer.Option("--build", help="Build the indexes (slow).")] = False,
    key: Annotated[bool, typer.Option("--key", help="Print the cache key and exit.")] = False,
) -> None:
    """Fail (exit code 3) if Recall@10 on the dev issues fell below the committed baseline."""
    settings = get_settings()
    if key:
        typer.echo(index_key(settings))
        return
    try:
        client = make_client(settings)
        encoder = make_encoder(settings)
        if build:
            cache = EmbeddingCache(settings.state_dir / "embeddings")
            build_bundle(bundle, settings, client=client, encoder=encoder, cache=cache)
            typer.echo(f"built the gate bundle in {bundle}")
            return
        result = run_gate(
            bundle,
            settings,
            client=client,
            encoder=encoder,
            reranker=make_reranker(settings),
            baseline=read_baseline(),
        )
    except Exception as exc:
        typer.echo(f"error: gate failed to run: {type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(
        f"Recall@10 {result.recall:.3f} on {result.n_instances} issues; "
        f"baseline {result.baseline:.3f}, allowed drop {MAX_DROP:.2f}"
    )
    typer.echo(f"issues with a file outside the top 10: {', '.join(result.misses) or 'none'}")
    if not result.passed:
        typer.echo("FAILED: retrieval quality fell below the baseline", err=True)
        raise typer.Exit(code=3)
    typer.echo("passed")


def _print_run(result: RunResult, run_id: str | None) -> None:
    m, ix, lat = result.metrics, result.indexing, result.latency_ms
    typer.echo(
        f"  Hit@1 {m['hit@1']:.3f}  Hit@5 {m['hit@5']:.3f}  Recall@10 {m['recall@10']:.3f}  "
        f"MRR {m['mrr']:.3f}  nDCG@10 {m['ndcg@10']:.3f}"
    )
    if "function_recall@10" in m:
        typer.echo(
            f"  function Recall@10 {m['function_recall@10']:.3f} "
            f"(on {int(m['n_with_gold_functions'])} instances with gold functions)"
        )
    if "rerank_p50" in lat:
        typer.echo(f"  rerank p50 {lat['rerank_p50']:.0f} ms, p95 {lat['rerank_p95']:.0f} ms")
    typer.echo(
        f"  search p50 {lat['search_p50']:.0f} ms, p95 {lat['search_p95']:.0f} ms | "
        f"indexed {int(ix['chunks_indexed'])} chunks in {ix['index_seconds']:.0f}s "
        f"({ix['chunks_per_second']:.1f}/s), index size mean {ix['index_points_mean']:.0f} "
        f"max {int(ix['index_points_max'])}"
    )
    for repo, rm in result.per_repo.items():
        typer.echo(
            f"    {repo:<32} n={int(rm['n_instances'])}  "
            f"Recall@10 {rm['recall@10']:.3f}  MRR {rm['mrr']:.3f}"
        )
    typer.echo(f"  logged to MLflow run {run_id}" if run_id else "  (not logged)")


if __name__ == "__main__":
    app()
