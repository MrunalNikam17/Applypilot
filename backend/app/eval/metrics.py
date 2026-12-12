"""Deterministic ranking metrics, stratified folds, and paired bootstrap intervals."""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Sequence

import numpy as np


def stratified_folds(
    labels: Sequence[int],
    *,
    n_splits: int = 5,
    seed: int = 42,
) -> list[tuple[list[int], list[int]]]:
    """Return reproducible stratified train/test index pairs."""
    if not labels:
        raise ValueError("At least one label is required.")
    if n_splits < 2:
        raise ValueError("At least two folds are required.")
    class_indices: dict[int, list[int]] = {}
    for index, value in enumerate(labels):
        class_indices.setdefault(value, []).append(index)
    if len(class_indices) < 2 or min(map(len, class_indices.values())) < n_splits:
        raise ValueError("Each label class must have at least n_splits examples.")
    rng = random.Random(seed)
    test_folds: list[list[int]] = [[] for _ in range(n_splits)]
    offset = 0
    for value in sorted(class_indices):
        indices = class_indices[value]
        rng.shuffle(indices)
        for position, index in enumerate(indices):
            test_folds[(offset + position) % n_splits].append(index)
        offset = (offset + len(indices)) % n_splits

    all_indices = set(range(len(labels)))
    folds = []
    for test in test_folds:
        test_set = set(test)
        train = sorted(all_indices - test_set)
        folds.append((train, sorted(test)))
    return folds


def _rankdata(values: Sequence[float]) -> list[float]:
    ordered = sorted(range(len(values)), key=lambda index: (values[index], index))
    ranks = [0.0] * len(values)
    start = 0
    while start < len(ordered):
        end = start + 1
        while end < len(ordered) and values[ordered[end]] == values[ordered[start]]:
            end += 1
        average_rank = (start + 1 + end) / 2.0
        for position in range(start, end):
            ranks[ordered[position]] = average_rank
        start = end
    return ranks


def ndcg_at_k(labels: Sequence[int], scores: Sequence[float], k: int = 10) -> float:
    """Compute graded nDCG using relevance 0/1/2 and deterministic score ties."""
    if len(labels) != len(scores) or not labels:
        raise ValueError("Labels and scores must have the same nonzero length.")
    if k < 1:
        raise ValueError("k must be positive.")
    order = sorted(range(len(scores)), key=lambda index: (-scores[index], index))[:k]
    ideal = sorted(labels, reverse=True)[:k]
    dcg = sum((2**labels[index] - 1) / math.log2(rank + 2) for rank, index in enumerate(order))
    idcg = sum((2**label - 1) / math.log2(rank + 2) for rank, label in enumerate(ideal))
    return dcg / idcg if idcg else 0.0


def precision_at_k(
    labels: Sequence[int],
    scores: Sequence[float],
    k: int = 5,
    *,
    positive_label: int = 1,
) -> float:
    """Return precision using >= positive_label as the binary-positive threshold."""
    if len(labels) != len(scores) or not labels:
        raise ValueError("Labels and scores must have the same nonzero length.")
    if k < 1:
        raise ValueError("k must be positive.")
    if positive_label not in {1, 2}:
        raise ValueError("positive_label must be 1 (relevance >= 1) or 2 (relevance == 2).")
    order = sorted(range(len(scores)), key=lambda index: (-scores[index], index))[:k]
    return sum(labels[index] >= positive_label for index in order) / len(order)


def auc_binary(
    labels: Sequence[int],
    scores: Sequence[float],
    *,
    positive_label: int = 1,
) -> float:
    """Compute binary ROC AUC with average-rank ties; all-one-class samples return 0.5."""
    if len(labels) != len(scores) or not labels:
        raise ValueError("Labels and scores must have the same nonzero length.")
    if positive_label not in {1, 2}:
        raise ValueError("positive_label must be 1 (relevance >= 1) or 2 (relevance == 2).")
    binary = [label >= positive_label for label in labels]
    positives = sum(binary)
    negatives = len(binary) - positives
    if positives == 0 or negatives == 0:
        return 0.5
    ranks = _rankdata(scores)
    positive_rank_sum = sum(
        rank
        for rank, is_positive in zip(ranks, binary, strict=True)
        if is_positive
    )
    return (positive_rank_sum - positives * (positives + 1) / 2) / (positives * negatives)


def spearman_correlation(labels: Sequence[int], scores: Sequence[float]) -> float:
    """Compute Spearman's rank correlation with average ranks for ties."""
    if len(labels) != len(scores) or len(labels) < 2:
        raise ValueError("Spearman correlation requires equally sized inputs of length >= 2.")
    label_ranks = _rankdata([float(value) for value in labels])
    score_ranks = _rankdata(scores)
    label_mean = sum(label_ranks) / len(label_ranks)
    score_mean = sum(score_ranks) / len(score_ranks)
    covariance = sum(
        (left - label_mean) * (right - score_mean)
        for left, right in zip(label_ranks, score_ranks, strict=True)
    )
    label_variance = sum((value - label_mean) ** 2 for value in label_ranks)
    score_variance = sum((value - score_mean) ** 2 for value in score_ranks)
    if label_variance == 0.0 or score_variance == 0.0:
        return 0.0
    return covariance / math.sqrt(label_variance * score_variance)


def calibration_table(
    labels: Sequence[int],
    scores: Sequence[float],
) -> list[dict[str, float | int | str]]:
    """Summarize mean score, mean label, and strong-label share in five score bands."""
    if len(labels) != len(scores) or not labels:
        raise ValueError("Labels and scores must have the same nonzero length.")
    bands = ((0.0, 20.0), (20.0, 40.0), (40.0, 60.0), (60.0, 80.0), (80.0, 100.0))
    table: list[dict[str, float | int | str]] = []
    for lower, upper in bands:
        indices = [
            index
            for index, score in enumerate(scores)
            if lower <= score <= upper
            and (score < upper or upper == 100.0)
        ]
        if not indices:
            table.append(
                {
                    "bucket": f"{lower:g}-{upper:g}",
                    "count": 0,
                    "mean_score": 0.0,
                    "mean_label": 0.0,
                    "pct_label_2": 0.0,
                }
            )
            continue
        table.append(
            {
                "bucket": f"{lower:g}-{upper:g}",
                "count": len(indices),
                "mean_score": sum(scores[index] for index in indices) / len(indices),
                "mean_label": sum(labels[index] for index in indices) / len(indices),
                "pct_label_2": (
                    100.0 * sum(labels[index] == 2 for index in indices) / len(indices)
                ),
            }
        )
    return table


def ranking_metrics(labels: Sequence[int], scores: Sequence[float]) -> dict[str, float]:
    """Return the requested aggregate metrics for one scored ranking."""
    return {
        "ndcg_at_10": ndcg_at_k(labels, scores, 10),
        "precision_at_5": precision_at_k(labels, scores, 5),
        "spearman": spearman_correlation(labels, scores),
    }


def ndcg_baseline_gate(
    current: float,
    baseline: float,
    tolerance: float,
) -> bool:
    """Return whether current nDCG stays within the configured absolute regression limit."""
    if not all(math.isfinite(value) for value in (current, baseline, tolerance)):
        raise ValueError("nDCG gate inputs must be finite.")
    if not 0.0 <= current <= 1.0 or not 0.0 <= baseline <= 1.0:
        raise ValueError("nDCG values must be within [0, 1].")
    if tolerance < 0.0:
        raise ValueError("nDCG tolerance must be nonnegative.")
    return current + 1e-12 >= baseline - tolerance


def bootstrap_confidence_intervals(
    labels: Sequence[int],
    scores: Sequence[float],
    *,
    n_bootstrap: int = 1000,
    seed: int = 42,
) -> dict[str, tuple[float, float]]:
    """Compute paired percentile bootstrap 95% intervals for all ranking metrics."""
    if len(labels) != len(scores) or len(labels) < 5:
        raise ValueError("Bootstrap requires equally sized inputs of length >= 5.")
    if n_bootstrap < 1:
        raise ValueError("n_bootstrap must be positive.")
    rng = np.random.default_rng(seed)
    samples: dict[str, list[float]] = {
        "ndcg_at_10": [],
        "precision_at_5": [],
        "spearman": [],
    }
    for indices in rng.integers(0, len(labels), size=(n_bootstrap, len(labels))):
        sample_labels = [labels[int(index)] for index in indices]
        sample_scores = [scores[int(index)] for index in indices]
        for name, value in ranking_metrics(sample_labels, sample_scores).items():
            samples[name].append(value)
    return {
        name: (
            float(np.quantile(values, 0.025)),
            float(np.quantile(values, 0.975)),
        )
        for name, values in samples.items()
    }


def bootstrap_interval(
    metric: Callable[[Sequence[int], Sequence[float]], float],
    labels: Sequence[int],
    scores: Sequence[float],
    *,
    n_bootstrap: int = 1000,
    seed: int = 42,
) -> tuple[float, float]:
    """Compute one paired percentile interval for custom metric functions."""
    if len(labels) != len(scores) or len(labels) < 5:
        raise ValueError("Bootstrap requires equally sized inputs of length >= 5.")
    if n_bootstrap < 1:
        raise ValueError("n_bootstrap must be positive.")
    rng = np.random.default_rng(seed)
    values = []
    for indices in rng.integers(0, len(labels), size=(n_bootstrap, len(labels))):
        sample_labels = [labels[int(index)] for index in indices]
        sample_scores = [scores[int(index)] for index in indices]
        values.append(metric(sample_labels, sample_scores))
    return float(np.quantile(values, 0.025)), float(np.quantile(values, 0.975))
