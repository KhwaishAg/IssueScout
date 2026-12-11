"""Build the evaluation report from stored runs (FR-EVL-09, FR-EVL-11, FR-EVL-14).

Everything in the report comes from what the runs logged to MLflow, so it can be rebuilt
at any time without indexing or searching anything again. ``build_report`` is a pure
function over ``StoredRun`` records; ``load_runs`` is the only part that talks to MLflow.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from issuescout.evaluation.bootstrap import interval, paired_difference
from issuescout.evaluation.metrics import hit_at_k, ndcg_at_k, recall_at_k, reciprocal_rank
from issuescout.settings import Settings

ABLATION = ("A0", "A1", "A2", "A3", "A4", "A5")
HEADLINE = ("hit_at_1", "hit_at_5", "recall_at_10", "mrr", "ndcg_at_10")
TITLES = {"hit_at_1": "Hit@1", "hit_at_5": "Hit@5", "recall_at_10": "Recall@10",
          "mrr": "MRR", "ndcg_at_10": "nDCG@10"}  # fmt: skip
TARGET_RECALL = 0.85  # G1 / NFR-QLT-01
TARGET_GAIN = 0.08  # G2 / NFR-QLT-02
TARGET_HIGH_PRECISION = 0.70  # NFR-QLT-05


@dataclass(frozen=True)
class StoredRun:
    config: str
    run_id: str
    commit: str
    params: Mapping[str, str]
    metrics: Mapping[str, float]
    instances: Sequence[Mapping[str, Any]]  # per_instance.json
    per_repo: Mapping[str, Mapping[str, float]]


def load_runs(tracking_uri: str, split: str, freeze_id: str | None) -> dict[str, StoredRun]:
    """The newest finished run of each configuration for this split (and freeze)."""
    import mlflow

    from issuescout.evaluation.tracking import find_existing_runs

    runs: dict[str, StoredRun] = {}
    client_runs = sorted(
        find_existing_runs(tracking_uri), key=lambda r: r.info.start_time, reverse=True
    )
    client = mlflow.MlflowClient(tracking_uri)
    for run in client_runs:
        tags = run.data.tags
        config = tags.get("config", "")
        if (
            run.info.status != "FINISHED"
            or tags.get("split") != split
            or (freeze_id and tags.get("freeze_id") != freeze_id)
            or config in runs
        ):
            continue

        def artifact(name: str, run_id: str = run.info.run_id) -> Any:
            return json.loads(Path(client.download_artifacts(run_id, name)).read_text("utf-8"))

        runs[config] = StoredRun(
            config=config,
            run_id=run.info.run_id,
            commit=tags.get("code_commit", "unknown"),
            params=run.data.params,
            metrics=run.data.metrics,
            instances=artifact("per_instance.json")["instances"],
            per_repo=artifact("per_repo.json"),
        )
    return runs


def _per_instance(run: StoredRun, k: int, hit: bool = False) -> dict[str, float]:
    score = hit_at_k if hit else recall_at_k
    return {i["instance_id"]: score(i["top_files"], set(i["gold_files"]), k) for i in run.instances}


def _compare(base: StoredRun, other: StoredRun) -> tuple[float, float, float]:
    """Paired Recall@10 gain of ``other`` over ``base`` on the instances both ran."""
    a, b = _per_instance(base, 10), _per_instance(other, 10)
    shared = sorted(set(a) & set(b))
    return paired_difference([a[i] for i in shared], [b[i] for i in shared])


def _table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + " --- |" * len(header)]
    return "\n".join(lines + ["| " + " | ".join(row) + " |" for row in rows])


def _values(run: StoredRun, metric: str) -> list[float]:
    """The metric for each issue, from the stored rankings."""
    pairs = [(i["top_files"], set(i["gold_files"])) for i in run.instances]
    if metric == "hit_at_1":
        return [hit_at_k(r, g, 1) for r, g in pairs]
    if metric == "hit_at_5":
        return [hit_at_k(r, g, 5) for r, g in pairs]
    if metric == "recall_at_10":
        return [recall_at_k(r, g, 10) for r, g in pairs]
    if metric == "ndcg_at_10":
        return [ndcg_at_k(r, g, 10) for r, g in pairs]
    # MRR needs the rank even beyond the top 10, which is stored separately.
    return [
        1.0 / i["gold_file_rank"] if i["gold_file_rank"] else reciprocal_rank(r, g)
        for i, (r, g) in zip(run.instances, pairs, strict=True)
    ]


def _with_interval(run: StoredRun, metric: str) -> str:
    low, high = interval(_values(run, metric))
    return f"{run.metrics[metric]:.3f} ({low:.2f}-{high:.2f})"


def ablation_table(runs: Mapping[str, StoredRun]) -> str:
    rows = []
    for name in ABLATION:
        if name not in runs:
            continue
        run = runs[name]
        rows.append(
            [name, run.params.get("config_description", "")]
            + [_with_interval(run, m) for m in HEADLINE]
        )
    return _table(["Config", "What it adds", *(TITLES[m] for m in HEADLINE)], rows)


def targets_section(runs: Mapping[str, StoredRun]) -> str:
    lines = []
    if "A4" not in runs:
        return "A4 has not been run, so the targets cannot be checked."
    best_name = "A5" if "A5" in runs else "A4"
    recall = runs[best_name].metrics["recall_at_10"]
    verdict = "met" if recall >= TARGET_RECALL else "**not met**"
    lines.append(
        f"* **G1, Recall@10 at least {TARGET_RECALL:.2f}:** {best_name} scores "
        f"{recall:.3f}. Target {verdict}."
    )
    keyword = [runs[n] for n in ("A0", "A1") if n in runs]
    if keyword:
        base = max(keyword, key=lambda r: r.metrics["recall_at_10"])
        for name in ("A4", "A5"):
            if name not in runs:
                continue
            gain, low, high = _compare(base, runs[name])
            verdict = "met" if gain >= TARGET_GAIN else "**not met**"
            lines.append(
                f"* **G2, {name} beats the best keyword baseline ({base.config}) by at least "
                f"{TARGET_GAIN * 100:.0f} points:** {gain * 100:+.1f} points "
                f"(95% interval {low * 100:+.1f} to {high * 100:+.1f}, paired). Target {verdict}."
            )
    return "\n".join(lines)


def confidence_section(run: StoredRun, settings: Settings) -> str:
    """NFR-QLT-05 and 06: how often each label is right, and how often the bot is silent."""
    high, medium = settings.conf_high, settings.conf_medium
    scored = [i for i in run.instances if i.get("confidence_signal") is not None]
    if not scored or high is None or medium is None:
        return "No confidence signal was recorded."
    groups: dict[str, list[Mapping[str, Any]]] = {"high": [], "medium": [], "low": []}
    for i in scored:
        value = i["confidence_signal"]
        groups["high" if value >= high else "medium" if value >= medium else "low"].append(i)
    rows = []
    for label, items in groups.items():
        right = sum(i["gold_file_rank"] == 1 for i in items)
        rows.append(
            [
                label,
                f"{len(items) / len(scored):.0%}",
                f"{right / len(items):.0%} ({right} of {len(items)})" if items else "n/a",
            ]
        )
    table = _table(["Label", "Share of issues", "Top file correct"], rows)
    return (
        f"{table}\n\nAbstention rate (low, no comment): "
        f"{len(groups['low']) / len(scored):.0%}. Thresholds were fitted on development "
        f"data only. NFR-QLT-05 asks for at least {TARGET_HIGH_PRECISION:.0%} at high."
    )


def per_repo_section(runs: Mapping[str, StoredRun]) -> str:
    names = [n for n in ABLATION if n in runs]
    repos = sorted({repo for n in names for repo in runs[n].per_repo})
    rows = []
    for repo in repos:
        count = next(
            int(runs[n].per_repo[repo]["n_instances"]) for n in names if repo in runs[n].per_repo
        )
        rows.append(
            [repo, str(count)]
            + [
                f"{runs[n].per_repo[repo]['recall@10']:.2f}" if repo in runs[n].per_repo else "-"
                for n in names
            ]
        )
    return _table(["Repository", "Issues", *names], rows)


def latency_section(runs: Mapping[str, StoredRun]) -> str:
    rows = []
    for name in ABLATION:
        if name not in runs:
            continue
        m = runs[name].metrics

        def seconds(key: str, metrics: Mapping[str, float] = m) -> str:
            return f"{metrics[key] / 1000:.2f} s" if key in metrics else "-"

        rows.append(
            [
                name,
                seconds("latency_search_p50_ms"),
                seconds("latency_search_p95_ms"),
                seconds("latency_rerank_p50_ms"),
                seconds("latency_rerank_p95_ms"),
            ]
        )
    return _table(["Config", "Search p50", "Search p95", "Rerank p50", "Rerank p95"], rows)


def misses_section(run: StoredRun) -> str:
    misses = [i for i in run.instances if i["gold_file_rank"] is None or i["gold_file_rank"] > 10]
    rows = [
        [
            i["instance_id"],
            ", ".join(f"`{g}`" for g in i["gold_files"]),
            str(i["gold_file_rank"] or "not retrieved"),
            f"`{i['top_files'][0]}`" if i["top_files"] else "-",
        ]
        for i in sorted(misses, key=lambda i: i["instance_id"])
    ]
    head = f"{len(misses)} of {len(run.instances)} issues have no correct file in the top 10."
    if not rows:
        return head
    return head + "\n\n" + _table(["Issue", "Correct file", "Its rank", "Ranked first"], rows)


def build_report(
    runs: Mapping[str, StoredRun], settings: Settings, *, split: str, freeze_id: str | None
) -> str:
    if not runs:
        raise ValueError(f"no finished runs found for split {split!r}")
    full = next(runs[n] for n in reversed(ABLATION) if n in runs)
    sample = full.params.get("sample_size")
    scope = (
        f"a stratified sample of {sample} instances of the SWE-bench Lite {split} split"
        if sample
        else f"the SWE-bench Lite {split} split"
    )
    commits = sorted({r.commit[:10] for r in runs.values()})
    parts = [
        "# IssueScout retrieval evaluation",
        f"Measured on {scope} ({len(full.instances)} issues). "
        f"Frozen configuration `{freeze_id}`, code commit {', '.join(commits)}. "
        "File-level metrics; the correct files are those the real fix changed. "
        "Brackets are 95% bootstrap intervals.",
        "## Ablation",
        ablation_table(runs),
        "## Targets",
        targets_section(runs),
        "## Confidence",
        confidence_section(full, settings),
        "## Recall@10 by repository",
        per_repo_section(runs),
        "## Latency",
        latency_section(runs)
        + "\n\nSearch time includes embedding the query and reranking. The reranker runs on "
        "the CPU.",
        f"## Misses of {full.config}",
        misses_section(full),
        "## Runs",
        _table(
            ["Config", "MLflow run"],
            [[n, f"`{runs[n].run_id}`"] for n in ABLATION if n in runs],
        ),
    ]
    return "\n\n".join(parts) + "\n"
