"""P2.6: the stratified test sample and the bootstrap intervals."""

from collections import Counter

import pytest

from issuescout.evaluation.bootstrap import interval, paired_difference
from issuescout.evaluation.sampling import stratified_sample
from issuescout.evaluation.swebench import EvalInstance


def instances(**counts: int) -> list[EvalInstance]:
    return [
        EvalInstance(f"{repo}-{n}", repo, "c", "p", "2020", ("a.py",), "test")
        for repo, count in counts.items()
        for n in range(count)
    ]


POOL = instances(big=114, mid=77, small=103, tiny=3, one=3)


def test_each_repository_keeps_its_share_and_at_least_one() -> None:
    sample = stratified_sample(POOL, 100)
    counts = Counter(i.repo for i in sample)
    assert len(sample) == 100 and len({i.instance_id for i in sample}) == 100
    assert counts["big"] in (38, 39)
    assert counts["tiny"] >= 1 and counts["one"] >= 1


def test_the_sample_is_reproducible_and_ignores_input_order() -> None:
    first = [i.instance_id for i in stratified_sample(POOL, 50)]
    assert first == [i.instance_id for i in stratified_sample(list(reversed(POOL)), 50)]


def test_an_impossible_size_is_refused() -> None:
    with pytest.raises(ValueError, match="between"):
        stratified_sample(POOL, 4)


def test_interval_contains_the_mean_and_is_deterministic() -> None:
    values = [1.0] * 70 + [0.0] * 30
    low, high = interval(values)
    assert low < 0.7 < high
    assert low > 0.55 and high < 0.85
    assert interval(values) == (low, high)
    assert interval([1.0] * 10) == (1.0, 1.0)


def test_paired_difference_is_tighter_than_the_scores_themselves() -> None:
    a = [1.0] * 60 + [0.0] * 40
    b = [1.0] * 70 + [0.0] * 30  # wins 10 issues, loses none
    mean, low, high = paired_difference(a, b)
    assert mean == pytest.approx(0.10)
    assert low > 0  # a real gain, although the two separate intervals overlap
    assert interval(a)[1] > interval(b)[0]
    assert high < 0.2
