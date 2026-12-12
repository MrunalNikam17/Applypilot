"""Tests for guarded logistic fit-weight training."""

from __future__ import annotations

import pytest
from scripts.fit_weights import fit_component_weights, fit_regularized_component_weights


def test_fit_component_weights_requires_fifty_labeled_matches() -> None:
    with pytest.raises(ValueError, match="At least 50"):
        fit_component_weights([({"level_fit": 0.5}, 1)] * 49)


def test_fit_component_weights_cross_validates_and_normalizes_positive_weights() -> None:
    samples = []
    for index in range(60):
        strong = index % 2 == 1
        samples.append(
            (
                {
                    "required_skill_coverage": 0.9 if strong else 0.1,
                    "nice_to_have_coverage": 0.7 if strong else 0.2,
                    "semantic_fit": 0.85 if strong else 0.2,
                    "level_fit": 0.8 if strong else 0.3,
                    "location_fit": 0.9 if strong else 0.2,
                },
                2 if strong else 0,
            )
        )

    weights, coefficients, auc = fit_component_weights(samples)

    assert auc == pytest.approx(1.0)
    assert sum(weights.values()) == pytest.approx(1.0)
    assert all(value >= 0.0 for value in weights.values())
    assert set(coefficients) == set(weights)


def test_regularized_weights_are_nonnegative_and_cross_validated() -> None:
    samples = []
    for index in range(50):
        strong = index % 2 == 1
        samples.append(
            (
                {
                    "required_skill_coverage": 0.9 if strong else 0.1,
                    "nice_to_have_coverage": 0.1,
                    "semantic_fit": 0.1,
                    "level_fit": 0.1,
                    "location_fit": 0.1,
                },
                2 if strong else 0,
            )
        )

    weights, auc = fit_regularized_component_weights(samples)

    assert sum(weights.values()) == pytest.approx(1.0)
    assert all(value >= 0.0 for value in weights.values())
    assert auc == pytest.approx(1.0)
