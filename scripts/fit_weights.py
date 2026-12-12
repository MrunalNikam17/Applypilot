"""Fit versioned match component weights from at least 50 human labels."""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
from scipy.optimize import minimize
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import StratifiedKFold, cross_val_score

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.db.models import Label, Match, Profile  # noqa: E402
from app.db.session import get_session_factory  # noqa: E402
from app.matching.scoring import component_weights  # noqa: E402
from app.profile.routes import DEFAULT_PROFILE_USER_ID  # noqa: E402

MINIMUM_LABELS = 50
COMPONENTS = (
    "required_skill_coverage",
    "nice_to_have_coverage",
    "semantic_fit",
    "level_fit",
    "location_fit",
)


def _feature_matrix(
    samples: Sequence[tuple[Mapping[str, Any], int]],
) -> tuple[list[list[float]], list[int]]:
    features: list[list[float]] = []
    labels: list[int] = []
    for components, relevance in samples:
        features.append(
            [
                0.0 if components.get(name) is None else float(components[name])
                for name in COMPONENTS
            ]
        )
        labels.append(1 if relevance >= 1 else 0)
    return features, labels


def fit_component_weights(
    samples: Sequence[tuple[Mapping[str, Any], int]],
) -> tuple[dict[str, float], dict[str, float], float]:
    """Cross-validate logistic regression, then normalize positive coefficients."""
    if len(samples) < MINIMUM_LABELS:
        raise ValueError(f"At least {MINIMUM_LABELS} labeled matches are required.")
    features, labels = _feature_matrix(samples)
    counts = Counter(labels)
    if len(counts) != 2 or min(counts.values()) < 2:
        raise ValueError("Cross-validated AUC requires at least two labels in each class.")

    folds = min(5, min(counts.values()))
    model = LogisticRegression(solver="lbfgs", max_iter=1000)
    cv = StratifiedKFold(n_splits=folds, shuffle=True, random_state=42)
    auc = float(cross_val_score(model, features, labels, cv=cv, scoring="roc_auc").mean())
    model.fit(features, labels)
    coefficients = {
        component: float(value)
        for component, value in zip(COMPONENTS, model.coef_[0], strict=True)
    }
    positive = {component: max(0.0, value) for component, value in coefficients.items()}
    total = sum(positive.values())
    if total <= 0.0:
        raise ValueError("Fitted coefficients contain no positive component weights.")
    weights = {component: value / total for component, value in positive.items()}
    return weights, coefficients, auc


def _fit_nonnegative_l2(
    features: list[list[float]],
    labels: list[int],
    *,
    l2: float,
) -> np.ndarray:
    matrix = np.asarray(features, dtype=float)
    target = np.asarray(labels, dtype=float)

    def objective(parameters: np.ndarray) -> tuple[float, np.ndarray]:
        coefficients = parameters[:-1]
        logits = matrix @ coefficients + parameters[-1]
        probabilities = 1.0 / (1.0 + np.exp(-np.clip(logits, -40.0, 40.0)))
        loss = np.logaddexp(0.0, logits).mean() - np.mean(target * logits)
        loss += 0.5 * l2 * float(coefficients @ coefficients)
        gradient = np.empty_like(parameters)
        gradient[:-1] = matrix.T @ (probabilities - target) / len(target) + l2 * coefficients
        gradient[-1] = float(np.mean(probabilities - target))
        return float(loss), gradient

    result = minimize(
        objective,
        np.zeros(matrix.shape[1] + 1),
        method="L-BFGS-B",
        jac=True,
        bounds=[(0.0, None)] * matrix.shape[1] + [(None, None)],
    )
    if not result.success:
        raise RuntimeError(f"Constrained weight fitting failed: {result.message}")
    coefficients = np.maximum(result.x[:-1], 0.0)
    total = float(coefficients.sum())
    if total <= 0.0:
        raise RuntimeError("Constrained fitting produced no positive component weights.")
    return coefficients / total


def fit_regularized_component_weights(
    samples: Sequence[tuple[Mapping[str, Any], int]],
    *,
    l2: float = 1.0,
) -> tuple[dict[str, float], float]:
    """Fit nonnegative L2-regularized weights and report stratified CV ROC AUC."""
    if len(samples) < MINIMUM_LABELS:
        raise ValueError(f"At least {MINIMUM_LABELS} labeled matches are required.")
    if l2 <= 0.0:
        raise ValueError("L2 strength must be positive.")
    features, labels = _feature_matrix(samples)
    counts = Counter(labels)
    if len(counts) != 2 or min(counts.values()) < 2:
        raise ValueError("Cross-validated AUC requires at least two labels in each class.")
    folds = min(5, min(counts.values()))
    cv = StratifiedKFold(n_splits=folds, shuffle=True, random_state=42)
    predictions = [0.0] * len(labels)
    for train_indices, test_indices in cv.split(features, labels):
        train_x = [features[index] for index in train_indices]
        train_y = [labels[index] for index in train_indices]
        weights = _fit_nonnegative_l2(train_x, train_y, l2=l2)
        for index in test_indices:
            predictions[index] = float(np.dot(features[index], weights))
    auc = float(roc_auc_score(labels, predictions))
    weights = _fit_nonnegative_l2(features, labels, l2=l2)
    return (
        {name: float(value) for name, value in zip(COMPONENTS, weights, strict=True)},
        auc,
    )


def _next_version(directory: Path) -> tuple[str, Path]:
    versions = [
        int(match.group(1))
        for path in directory.glob("fit_weights_v*.json")
        if (match := re.fullmatch(r"fit_weights_v(\d+)\.json", path.name))
    ]
    version_number = max(versions, default=1) + 1
    version = f"fit-v{version_number}"
    return version, directory / f"fit_weights_v{version_number}.json"


def _label_samples() -> list[tuple[Mapping[str, Any], int]]:
    with get_session_factory()() as db:
        profile = db.query(Profile).filter_by(user_id=DEFAULT_PROFILE_USER_ID).one_or_none()
        if profile is None:
            raise RuntimeError("The local profile is not seeded.")
        rows = (
            db.query(Match.components_json, Label.relevance)
            .join(
                Label,
                (Label.profile_id == Match.profile_id)
                & (Label.job_id == Match.job_id),
            )
            .filter(Label.profile_id == profile.id)
            .all()
        )
    return [(components, int(relevance)) for components, relevance in rows]


def main() -> None:
    """Fit weights only when there are enough labels to evaluate."""
    samples = _label_samples()
    if len(samples) < MINIMUM_LABELS:
        print(f"Insufficient labels: {len(samples)}; need {MINIMUM_LABELS}. No weights written.")
        return

    weights, coefficients, auc = fit_component_weights(samples)
    directory = REPO_ROOT / "data"
    directory.mkdir(parents=True, exist_ok=True)
    version, output_path = _next_version(directory)
    default_weights = component_weights()
    payload = {
        "version": version,
        "created_at": datetime.now(UTC).isoformat(),
        "label_count": len(samples),
        "positive_label_definition": "relevance >= 1",
        "cross_validated_auc": auc,
        "component_weights": weights,
        "logistic_coefficients": coefficients,
        "default_component_weights": default_weights,
    }
    output_path.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"Labels: {len(samples)}; cross-validated AUC: {auc:.4f}")
    for component in COMPONENTS:
        print(
            f"{component}: weight={weights[component]:.6f}, "
            f"logistic_coefficient={coefficients[component]:.6f}"
        )
    print(f"Saved fitted weights to {output_path.relative_to(REPO_ROOT)}")
    print(f"Activate with MATCH_WEIGHTS_FILE={output_path.relative_to(REPO_ROOT)}")
    print(f"and MATCH_WEIGHTS_VERSION={version}.")


if __name__ == "__main__":
    main()
