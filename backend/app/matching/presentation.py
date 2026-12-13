"""Presentation helpers for the calibrated skill-match score."""

from typing import Literal

MatchBand = Literal["strong", "moderate", "low", "insufficient_data", "computing"]


def match_band(
    match_pct: float | None,
    strong_threshold: float = 60.0,
    moderate_threshold: float = 30.0,
) -> MatchBand:
    """Map calibrated display scores to coarse bands; never convert null to a number."""
    if match_pct is None:
        return "insufficient_data"
    if match_pct >= strong_threshold:
        return "strong"
    if match_pct >= moderate_threshold:
        return "moderate"
    return "low"
