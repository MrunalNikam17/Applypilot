"""Presentation helpers for the calibrated skill-match score."""

from typing import Literal

MatchBand = Literal["strong", "moderate", "low", "insufficient_data", "computing"]


def match_band(match_pct: float | None) -> MatchBand:
    """Map calibrated display scores to coarse bands; never convert null to a number."""
    if match_pct is None:
        return "insufficient_data"
    if match_pct >= 70.0:
        return "strong"
    if match_pct >= 40.0:
        return "moderate"
    return "low"
