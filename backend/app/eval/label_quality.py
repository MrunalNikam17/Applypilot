"""Agreement statistics for blind second-pass relevance labels."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence


def label_agreement(
    original: Sequence[int],
    second: Sequence[int],
) -> tuple[float, float | None]:
    """Return exact agreement and Cohen's kappa for 0/1/2 labels."""
    if len(original) != len(second) or not original:
        raise ValueError("Both label rounds must have the same nonzero length.")
    if any(label not in {0, 1, 2} for label in (*original, *second)):
        raise ValueError("Relevance labels must be 0, 1, or 2.")
    observed = sum(left == right for left, right in zip(original, second, strict=True))
    agreement = observed / len(original)
    original_counts = Counter(original)
    second_counts = Counter(second)
    expected = sum(
        original_counts[label] * second_counts[label] for label in (0, 1, 2)
    ) / (len(original) ** 2)
    if expected == 1.0:
        return agreement, 1.0 if agreement == 1.0 else None
    return agreement, (agreement - expected) / (1.0 - expected)
