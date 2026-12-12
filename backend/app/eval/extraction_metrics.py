"""Field-level skill extraction metrics for human-labeled gold sets."""

from __future__ import annotations

from collections.abc import Sequence


def field_metrics(
    gold_sets: Sequence[set[str]],
    predicted_sets: Sequence[set[str]],
) -> dict[str, float | int]:
    """Return micro precision, recall, and F1 across paired skill sets."""
    if len(gold_sets) != len(predicted_sets) or not gold_sets:
        raise ValueError("Gold and predicted skill sets must have the same nonzero length.")
    true_positive = sum(
        len(gold.intersection(predicted))
        for gold, predicted in zip(gold_sets, predicted_sets, strict=True)
    )
    predicted_count = sum(len(predicted) for predicted in predicted_sets)
    gold_count = sum(len(gold) for gold in gold_sets)
    precision = true_positive / predicted_count if predicted_count else 0.0
    recall = true_positive / gold_count if gold_count else 0.0
    f1 = (
        2.0 * precision * recall / (precision + recall)
        if precision + recall
        else 0.0
    )
    return {
        "true_positive": true_positive,
        "predicted": predicted_count,
        "gold": gold_count,
        "precision": precision,
        "recall": recall,
        "f1": f1,
    }
