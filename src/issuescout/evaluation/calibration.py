"""Fit the confidence thresholds (SRS 10.7; NFR-QLT-05, NFR-QLT-06).

Calibration set: the Lite development split plus 100 instances sampled from the full
SWE-bench development split that are not in Lite. They come from the same six
repositories, and none of them is in the test split.

A threshold is the lowest signal at which the results at or above it are right often
enough. Lowest, because every result below it is one the bot answers less confidently or
not at all.
"""

import random
from collections.abc import Sequence
from dataclasses import dataclass

from issuescout.evaluation.swebench import EvalInstance, gold_files_from_patch, load_instances

FULL_DATASET = "princeton-nlp/SWE-bench"
SAMPLE_SIZE = 100
SEED = 20261210
HIGH_PRECISION = 0.70  # NFR-QLT-05
MEDIUM_PRECISION = 0.45  # our choice: a medium comment should be right about half the time
MIN_SUPPORT = 10  # a precision measured on fewer results means nothing


@dataclass(frozen=True)
class Outcome:
    signal: float
    correct: bool  # the top file is a gold file


@dataclass(frozen=True)
class Calibration:
    conf_high: float | None  # None if no threshold reaches the precision
    conf_medium: float | None


def calibration_instances() -> list[EvalInstance]:
    """Lite dev plus a fixed random sample of other development instances."""
    from datasets import load_dataset  # type: ignore[import-untyped]

    lite = load_instances("dev")
    known = {i.instance_id for i in lite} | {i.instance_id for i in load_instances("test")}
    others = sorted(
        (
            r
            for r in load_dataset(FULL_DATASET, split="dev")
            if r["instance_id"] not in known and gold_files_from_patch(r["patch"])
        ),
        key=lambda r: r["instance_id"],
    )
    sample = random.Random(SEED).sample(others, min(SAMPLE_SIZE, len(others)))
    return lite + [
        EvalInstance(
            instance_id=r["instance_id"],
            repo=r["repo"],
            base_commit=r["base_commit"],
            problem_statement=r["problem_statement"],
            created_at=r["created_at"],
            gold_files=tuple(gold_files_from_patch(r["patch"])),
            split="dev",
            patch=r["patch"],
        )
        for r in sample
    ]


def precision_at(outcomes: Sequence[Outcome], threshold: float) -> tuple[float, int]:
    """Share correct among results at or above ``threshold``, and how many there are."""
    above = [o for o in outcomes if o.signal >= threshold]
    return (sum(o.correct for o in above) / len(above) if above else 0.0), len(above)


def lowest_threshold(
    outcomes: Sequence[Outcome], precision: float, min_support: int = MIN_SUPPORT
) -> float | None:
    for threshold in sorted({o.signal for o in outcomes}):
        found, support = precision_at(outcomes, threshold)
        if support >= min_support and found >= precision:
            return threshold
    return None


def fit(outcomes: Sequence[Outcome], min_support: int = MIN_SUPPORT) -> Calibration:
    high = lowest_threshold(outcomes, HIGH_PRECISION, min_support)
    medium = lowest_threshold(outcomes, MEDIUM_PRECISION, min_support)
    if high is not None and medium is not None:
        medium = min(medium, high)
    return Calibration(high, medium)


def summarise(outcomes: Sequence[Outcome], calibration: Calibration) -> dict[str, float]:
    """For each label: how many results get it and how often the top file was right."""
    high = calibration.conf_high if calibration.conf_high is not None else float("inf")
    medium = calibration.conf_medium if calibration.conf_medium is not None else float("-inf")
    groups = {
        "high": [o for o in outcomes if o.signal >= high],
        "medium": [o for o in outcomes if medium <= o.signal < high],
        "low": [o for o in outcomes if o.signal < medium],
    }
    total = len(outcomes) or 1
    summary: dict[str, float] = {"n": float(len(outcomes))}
    for name, items in groups.items():
        summary[f"{name}_share"] = len(items) / total
        summary[f"{name}_precision"] = sum(o.correct for o in items) / len(items) if items else 0.0
    summary["abstention_rate"] = summary["low_share"]
    return summary


def cross_validated_high(outcomes: Sequence[Outcome], folds: int = 5) -> tuple[float, int]:
    """Precision of "high" on results the threshold was not fitted on.

    Fitting and scoring on the same data flatters the threshold. Each fold is scored with a
    threshold fitted on the other folds.
    """
    shuffled = list(outcomes)
    random.Random(SEED).shuffle(shuffled)
    correct = total = 0
    for k in range(folds):
        train = [o for i, o in enumerate(shuffled) if i % folds != k]
        held_out = [o for i, o in enumerate(shuffled) if i % folds == k]
        threshold = fit(train).conf_high
        if threshold is None:
            continue
        picked = [o for o in held_out if o.signal >= threshold]
        correct += sum(o.correct for o in picked)
        total += len(picked)
    return (correct / total if total else 0.0), total
