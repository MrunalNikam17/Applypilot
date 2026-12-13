"""Hand-checked metric, bootstrap, and deterministic split tests."""

from __future__ import annotations

import pytest
from scripts.phase37_evaluate import fit_oof_calibration

from app.eval.extraction_metrics import field_metrics
from app.eval.label_quality import label_agreement
from app.eval.metrics import (
    auc_binary,
    bootstrap_confidence_intervals,
    calibration_table,
    ndcg_at_k,
    ndcg_baseline_gate,
    precision_at_k,
    ranking_metrics,
    spearman_correlation,
    stratified_folds,
)


def test_ndcg_matches_hand_calculated_graded_example() -> None:
    assert ndcg_at_k([2, 1, 0], [3.0, 2.0, 1.0], k=3) == pytest.approx(1.0)
    expected = (3 / 1.584962500721156 + 1 / 2) / (3 + 1 / 1.584962500721156)
    assert ndcg_at_k([0, 2, 1], [3.0, 2.0, 1.0], k=3) == pytest.approx(expected)


def test_ndcg_returns_zero_when_no_positive_relevance() -> None:
    assert ndcg_at_k([0, 0, 0], [3.0, 2.0, 1.0]) == 0.0


def test_precision_at_five_uses_relevance_at_least_one() -> None:
    assert precision_at_k([1, 0, 2, 0, 1, 2], [6, 5, 4, 3, 2, 1]) == pytest.approx(0.6)


def test_precision_at_five_can_require_strong_relevance() -> None:
    assert precision_at_k(
        [1, 0, 2, 0, 1, 2],
        [6, 5, 4, 3, 2, 1],
        positive_label=2,
    ) == pytest.approx(0.2)


def test_auc_matches_hand_calculated_order_and_ties() -> None:
    assert auc_binary([0, 1, 0, 1], [1.0, 3.0, 2.0, 4.0]) == pytest.approx(1.0)
    assert auc_binary([0, 1], [1.0, 1.0]) == pytest.approx(0.5)
    assert auc_binary([0, 2, 1], [1.0, 3.0, 2.0], positive_label=2) == pytest.approx(1.0)


def test_spearman_perfect_and_inverse_orderings() -> None:
    assert spearman_correlation([0, 1, 2], [2.0, 3.0, 4.0]) == pytest.approx(1.0)
    assert spearman_correlation([0, 1, 2], [4.0, 3.0, 2.0]) == pytest.approx(-1.0)


def test_spearman_uses_average_tie_ranks() -> None:
    assert spearman_correlation([0, 1, 1, 2], [1.0, 2.0, 2.0, 4.0]) == pytest.approx(1.0)


def test_calibration_buckets_include_upper_endpoint_once() -> None:
    table = calibration_table([0, 1, 2], [0.0, 20.0, 100.0])
    assert table[0]["count"] == 1
    assert table[1]["count"] == 1
    assert table[-1]["count"] == 1
    assert table[-1]["pct_label_2"] == 100.0


def test_stratified_folds_are_reproducible_and_disjoint() -> None:
    labels = [0, 1, 2] * 10
    first = stratified_folds(labels, seed=17)
    second = stratified_folds(labels, seed=17)
    assert first == second
    for train, test in first:
        assert not set(train).intersection(test)
        assert set(train) | set(test) == set(range(len(labels)))


def test_stratified_folds_reject_insufficient_class_counts() -> None:
    with pytest.raises(ValueError, match="at least n_splits"):
        stratified_folds([0, 0, 1, 1, 2], n_splits=3)


def test_required_skill_calibration_is_out_of_fold_and_preserves_nulls() -> None:
    labels = [label for label in (0, 1, 2) for _ in range(10)]
    raw_scores: list[float | None] = [
        score
        for score in (0.1, 0.3, 0.8)
        for _ in range(10)
    ]
    raw_scores[0] = None

    oof_scores, calibrator = fit_oof_calibration(labels, raw_scores)

    assert oof_scores[0] is None
    observed = [score for score in oof_scores if score is not None]
    assert len(observed) == 29
    assert all(0.0 <= score <= 100.0 for score in observed)
    assert list(calibrator.y_thresholds_) == sorted(calibrator.y_thresholds_)


def test_bootstrap_confidence_intervals_are_reproducible() -> None:
    labels = [0, 1, 2, 0, 1, 2, 1, 0]
    scores = [0.1, 0.9, 0.8, 0.2, 0.5, 0.7, 0.6, 0.3]
    first = bootstrap_confidence_intervals(labels, scores, n_bootstrap=80, seed=4)
    second = bootstrap_confidence_intervals(labels, scores, n_bootstrap=80, seed=4)
    assert first == second
    assert set(first) == {"ndcg_at_10", "precision_at_5", "spearman"}


def test_ranking_metrics_match_component_functions() -> None:
    labels = [0, 1, 2, 1, 0]
    scores = [1.0, 4.0, 5.0, 3.0, 2.0]
    results = ranking_metrics(labels, scores)
    assert results["ndcg_at_10"] == ndcg_at_k(labels, scores, 10)
    assert results["precision_at_5"] == precision_at_k(labels, scores, 5)
    assert results["spearman"] == spearman_correlation(labels, scores)


def test_ndcg_baseline_gate_allows_exact_tolerance_and_rejects_larger_drop() -> None:
    assert ndcg_baseline_gate(0.43, 0.46, 0.03)
    assert not ndcg_baseline_gate(0.429, 0.46, 0.03)


def test_ndcg_baseline_gate_rejects_invalid_values() -> None:
    with pytest.raises(ValueError, match="within"):
        ndcg_baseline_gate(1.1, 0.5, 0.1)
    with pytest.raises(ValueError, match="nonnegative"):
        ndcg_baseline_gate(0.5, 0.5, -0.1)


def test_metric_input_guards() -> None:
    with pytest.raises(ValueError):
        ndcg_at_k([], [])
    with pytest.raises(ValueError):
        precision_at_k([1], [1.0], k=0)
    with pytest.raises(ValueError):
        spearman_correlation([1], [1.0])


def test_label_agreement_and_cohen_kappa_match_hand_calculation() -> None:
    agreement, kappa = label_agreement([0, 1, 2], [0, 2, 2])
    assert agreement == pytest.approx(2 / 3)
    assert kappa == pytest.approx(0.5)


def test_perfect_agreement_has_kappa_one() -> None:
    assert label_agreement([0, 1, 2], [0, 1, 2]) == (1.0, 1.0)


def test_agreement_rejects_mismatched_labels() -> None:
    with pytest.raises(ValueError, match="same nonzero"):
        label_agreement([0], [])


def test_extraction_field_metrics_match_hand_calculated_example() -> None:
    result = field_metrics(
        [{"python", "sql"}, {"pytorch"}],
        [{"python"}, {"pytorch", "docker"}],
    )
    assert result["precision"] == pytest.approx(2 / 3)
    assert result["recall"] == pytest.approx(2 / 3)
    assert result["f1"] == pytest.approx(2 / 3)


def test_extraction_field_metrics_zero_division_is_zero() -> None:
    result = field_metrics([set()], [set()])
    assert result["precision"] == result["recall"] == result["f1"] == 0.0
