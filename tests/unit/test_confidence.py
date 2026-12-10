"""P2.5: confidence labels and threshold fitting (FR-RET-09, NFR-QLT-05)."""

from issuescout.evaluation.calibration import Calibration, Outcome, fit, summarise
from issuescout.retrieval.baseline import RankedFile
from issuescout.retrieval.confidence import label, signal
from issuescout.settings import Settings

SETTINGS = Settings(_env_file=None, conf_high=1.5, conf_medium=0.5)


def files(*scores: float) -> list[RankedFile]:
    return [RankedFile(f"f{i}.py", s, ()) for i, s in enumerate(scores)]


def test_signal_is_top_score_plus_lead_over_the_fifth() -> None:
    assert signal(files(1.0, 0.9, 0.8, 0.7, 0.4, 0.0)) == 1.0 + 0.6
    assert signal(files(1.0, 0.25)) == 1.75
    assert signal(files(0.5)) == 1.0
    assert signal([]) == 0.0


def test_labels_follow_the_thresholds() -> None:
    assert label(files(1.0, 0.1), SETTINGS) == "high"
    assert label(files(0.5, 0.4), SETTINGS) == "medium"
    assert label(files(0.2, 0.19), SETTINGS) == "low"
    assert label([], SETTINGS) == "low"


def test_a_degraded_result_is_at_most_medium() -> None:
    assert label(files(1.0, 0.1), SETTINGS, degraded=True) == "medium"


def test_fit_picks_the_lowest_threshold_that_is_precise_enough() -> None:
    wrong = [Outcome(i / 100, False) for i in range(20)]  # signals 0.00 to 0.19
    mixed = [Outcome(0.5 + i / 100, i % 5 == 0) for i in range(20)]  # one in five right
    right = [Outcome(1.0 + i / 100, True) for i in range(20)]
    result = fit(wrong + mixed + right)
    assert result.conf_high is not None and result.conf_medium is not None
    assert 0.5 <= result.conf_high <= 1.0
    assert result.conf_medium <= result.conf_high
    summary = summarise(wrong + mixed + right, result)
    assert summary["high_precision"] >= 0.70


def test_no_threshold_is_invented_when_the_precision_cannot_be_reached() -> None:
    outcomes = [Outcome(i / 10, False) for i in range(30)]
    assert fit(outcomes) == Calibration(None, None)
