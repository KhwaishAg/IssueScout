"""Bootstrap confidence intervals (FR-EVL-10, NFR-QLT-02).

A score on 100 issues depends on which 100 they were. The bootstrap estimates how much:
draw 100 issues from the 100 with replacement, average, repeat many times, and take the
middle 95% of the averages.

To compare two configurations the draw is *paired*: the same issues are resampled for
both and the difference is averaged. Both saw the same easy and hard issues, so the
difference is much less noisy than either score.
"""

from collections.abc import Sequence

import numpy as np

from issuescout.evaluation.metrics import hit_at_k, ndcg_at_k, recall_at_k, reciprocal_rank
from issuescout.evaluation.runner import InstanceResult

RESAMPLES = 1_000  # SRS 10.6
SEED = 20261211


def per_instance_values(instances: Sequence[InstanceResult]) -> dict[str, list[float]]:
    """Each headline metric for each instance, in order."""
    pairs = [(i.ranked_files, set(i.gold_files)) for i in instances]
    return {
        "hit@1": [hit_at_k(r, g, 1) for r, g in pairs],
        "hit@5": [hit_at_k(r, g, 5) for r, g in pairs],
        "recall@10": [recall_at_k(r, g, 10) for r, g in pairs],
        "mrr": [reciprocal_rank(r, g) for r, g in pairs],
        "ndcg@10": [ndcg_at_k(r, g, 10) for r, g in pairs],
    }


def interval(
    values: Sequence[float], resamples: int = RESAMPLES, seed: int = SEED
) -> tuple[float, float]:
    """95% percentile interval of the mean."""
    if not values:
        raise ValueError("cannot bootstrap zero values")
    data = np.asarray(values, dtype=float)
    picks = np.random.default_rng(seed).integers(0, len(data), size=(resamples, len(data)))
    low, high = np.percentile(data[picks].mean(axis=1), [2.5, 97.5])
    return float(low), float(high)


def paired_difference(
    a: Sequence[float], b: Sequence[float], resamples: int = RESAMPLES, seed: int = SEED
) -> tuple[float, float, float]:
    """Mean of ``b - a`` over the same instances, with its 95% interval."""
    if len(a) != len(b):
        raise ValueError("paired comparison needs the same instances in both")
    diffs = [y - x for x, y in zip(a, b, strict=True)]
    low, high = interval(diffs, resamples, seed)
    return sum(diffs) / len(diffs), low, high


def intervals(instances: Sequence[InstanceResult]) -> dict[str, tuple[float, float]]:
    return {name: interval(values) for name, values in per_instance_values(instances).items()}
