"""How much to trust a ranking (SRS 4.5 step 7; FR-RET-09).

Two things suggest a good result: the top file scores high, and it is clearly ahead of the
rest. The signal is their sum:

    signal = S(top) + (S(top) - S(fifth))

Two thresholds, fitted on the calibration set (evaluation/calibration.py), cut it into
high, medium and low. Low means the bot stays silent.
"""

from collections.abc import Sequence
from typing import Literal

from issuescout.retrieval.baseline import RankedFile
from issuescout.settings import Settings

Confidence = Literal["high", "medium", "low"]
MARGIN_RANK = 5


def signal(files: Sequence[RankedFile]) -> float:
    """Top score plus its lead over the fifth file (over the last one if fewer)."""
    if not files:
        return 0.0
    top = files[0].score
    other = files[min(MARGIN_RANK, len(files)) - 1].score if len(files) > 1 else 0.0
    return top + (top - other)


def label(files: Sequence[RankedFile], settings: Settings, *, degraded: bool = False) -> Confidence:
    """High, medium or low. A degraded result is at most medium (FR-RET-13)."""
    if not files:
        return "low"
    value = signal(files)
    if settings.conf_high is not None and value >= settings.conf_high:
        return "medium" if degraded else "high"
    if settings.conf_medium is None or value >= settings.conf_medium:
        return "medium"
    return "low"
