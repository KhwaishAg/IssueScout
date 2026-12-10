"""P2.7: the report is built entirely from stored run records."""

import pytest

from issuescout.evaluation.report import StoredRun, build_report
from issuescout.settings import Settings

SETTINGS = Settings(_env_file=None, conf_high=1.0, conf_medium=0.5)


def run(config: str, hits: list[bool]) -> StoredRun:
    instances = [
        {
            "instance_id": f"repo-{n}",
            "gold_files": ["gold.py"],
            "top_files": ["gold.py"] if hit else ["other.py"],
            "gold_file_rank": 1 if hit else None,
            "confidence_signal": 1.5 if hit else 0.1,
        }
        for n, hit in enumerate(hits)
    ]
    score = sum(hits) / len(hits)
    metrics = dict.fromkeys(("hit_at_1", "hit_at_5", "recall_at_10", "mrr", "ndcg_at_10"), score)
    metrics |= {"recall_at_10_ci_low": 0.1, "recall_at_10_ci_high": 0.9}
    metrics |= {"latency_search_p50_ms": 1500.0, "latency_search_p95_ms": 2500.0}
    return StoredRun(
        config=config,
        run_id=f"id-{config}",
        commit="abcdef1234567",
        params={"config_description": f"about {config}", "sample_size": "10"},
        metrics=metrics,
        instances=instances,
        per_repo={"o/repo": {"n_instances": float(len(hits)), "recall@10": score}},
    )


RUNS = {
    "A0": run("A0", [True] * 5 + [False] * 5),
    "A4": run("A4", [True] * 8 + [False] * 2),
    "A5": run("A5", [True] * 9 + [False]),
}


def test_report_has_every_section_and_the_numbers() -> None:
    text = build_report(RUNS, SETTINGS, split="test", freeze_id="v1")
    for heading in ("## Ablation", "## Targets", "## Confidence", "## Recall@10 by repository",
                    "## Latency", "## Misses of A5", "## Runs"):  # fmt: skip
        assert heading in text
    assert "stratified sample of 10 instances" in text
    assert "0.900 (0.10-0.90)" in text
    assert "abcdef1234" in text and "`id-A4`" in text
    assert "1 of 10 issues have no correct file" in text


def test_targets_are_judged_honestly() -> None:
    text = build_report(RUNS, SETTINGS, split="test", freeze_id="v1")
    assert "A5 scores 0.900. Target met." in text
    assert "A4 beats the best keyword baseline (A0)" in text and "+30.0 points" in text
    weak = {"A0": RUNS["A0"], "A4": run("A4", [True] * 5 + [False] * 5)}
    text = build_report(weak, SETTINGS, split="test", freeze_id="v1")
    assert text.count("**not met**") == 2


def test_confidence_reports_precision_and_abstention() -> None:
    text = build_report(RUNS, SETTINGS, split="test", freeze_id="v1")
    assert "| high | 90% | 100% (9 of 9) |" in text
    assert "Abstention rate (low, no comment): 10%" in text


def test_the_same_runs_give_the_same_report() -> None:
    first = build_report(RUNS, SETTINGS, split="test", freeze_id="v1")
    assert first == build_report(RUNS, SETTINGS, split="test", freeze_id="v1")


def test_no_runs_is_an_error() -> None:
    with pytest.raises(ValueError, match="no finished runs"):
        build_report({}, SETTINGS, split="test", freeze_id="v1")
