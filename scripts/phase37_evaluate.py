"""Fit the Phase 3.7 required-skill display calibration and report its OOF metrics."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from sklearn.isotonic import IsotonicRegression  # type: ignore[import-untyped]  # noqa: E402
from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.db.models import Job, Label, Match, Profile  # noqa: E402
from app.db.session import get_session_factory  # noqa: E402
from app.eval.metrics import (  # noqa: E402
    auc_binary,
    calibration_table,
    ndcg_at_k,
    spearman_correlation,
    stratified_folds,
)
from app.profile.routes import DEFAULT_PROFILE_USER_ID  # noqa: E402

CALIBRATION_PATH = REPO_ROOT / "data" / "skill_match_calibration_v2.json"
EXPLANATION_AUDIT_PATH = REPO_ROOT / "data" / "phase37_explanation_audit.json"
REPORT_PATH = REPO_ROOT / "docs" / "eval_results.md"
SECTION_START = "## Phase 3.7 - Required-skill match_pct"
ROUGH_SCALE_NOTE = "Rough display scale only; not a calibrated probability."


def fit_oof_calibration(
    labels: list[int],
    raw_scores: list[float | None],
) -> tuple[list[float | None], IsotonicRegression]:
    """Fit isotonic mapping on available required-skill scores and return OOF display values."""
    if len(labels) != len(raw_scores) or not labels:
        raise ValueError("Labels and required-skill scores must have the same nonzero length.")
    valid_indices = [index for index, score in enumerate(raw_scores) if score is not None]
    valid_labels = [labels[index] for index in valid_indices]
    valid_scores = [score for score in raw_scores if score is not None]
    folds = stratified_folds(valid_labels, n_splits=5, seed=42)
    oof_valid = [0.0] * len(valid_labels)

    for train_indices, test_indices in folds:
        model = IsotonicRegression(y_min=0.0, y_max=2.0, out_of_bounds="clip")
        model.fit(
            [valid_scores[index] for index in train_indices],
            [valid_labels[index] for index in train_indices],
        )
        for index in test_indices:
            oof_valid[index] = float(model.predict([valid_scores[index]])[0]) * 50.0

    final_model = IsotonicRegression(y_min=0.0, y_max=2.0, out_of_bounds="clip")
    final_model.fit(valid_scores, valid_labels)
    oof: list[float | None] = [None] * len(labels)
    for index, score in zip(valid_indices, oof_valid, strict=True):
        oof[index] = score
    return oof, final_model


def _load_label_rows(db: Session, profile: Profile) -> list[dict[str, Any]]:
    rows = db.execute(
        select(Label.relevance, Match.components_json, Job)
        .join(
            Match,
            (Match.profile_id == Label.profile_id) & (Match.job_id == Label.job_id),
        )
        .join(Job, Job.id == Label.job_id)
        .where(Label.profile_id == profile.id)
        .order_by(Job.id)
    ).all()
    if len(rows) != 100:
        raise RuntimeError(
            f"Expected the 100 existing labels and saved matches; found {len(rows)}."
        )
    return [
        {
            "label": int(label),
            "raw_score": (
                float(components["required_skill_coverage"])
                if components.get("required_skill_coverage") is not None
                else None
            ),
            "components": dict(components),
            "job": job,
        }
        for label, components, job in rows
    ]


def _calibration_payload(
    labels: list[int],
    raw_scores: list[float | None],
    calibrator: IsotonicRegression,
) -> dict[str, Any]:
    return {
        "version": "phase37-required-skill-isotonic-v2",
        "method": "isotonic_on_out_of_fold_required_skill_coverage",
        "calibration_date": datetime.now(UTC).date().isoformat(),
        "n": len(labels),
        "fit_n": sum(score is not None for score in raw_scores),
        "positive_label_definition": "relevance_0_1_2",
        "note": ROUGH_SCALE_NOTE,
        "x_thresholds": [float(value) for value in calibrator.X_thresholds_],
        "y_thresholds": [float(value) for value in calibrator.y_thresholds_],
    }


def _render_report(
    labels: list[int],
    raw_scores: list[float | None],
    oof_scores: list[float | None],
    calibrated_table: list[dict[str, float | int | str]],
    explanation_audit: dict[str, Any] | None,
    tech_total: int,
) -> str:
    valid = [
        (label, score)
        for label, score in zip(labels, oof_scores, strict=True)
        if score is not None
    ]
    valid_labels = [label for label, _ in valid]
    valid_scores = [float(score) for _, score in valid]
    null_count = sum(score is None for score in raw_scores)
    metric_values = {
        "AUC (label >= 1)": auc_binary(valid_labels, valid_scores, positive_label=1),
        "AUC (label == 2)": auc_binary(valid_labels, valid_scores, positive_label=2),
        "Spearman": spearman_correlation(valid_labels, valid_scores),
        "nDCG@10": ndcg_at_k(valid_labels, valid_scores, k=10),
    }
    lines = [
        SECTION_START,
        "",
        "Displayed `match_pct` is calibrated IDF-weighted required-skill coverage only. "
        "Each required skill's IDF weight is clipped to `[0.5, 3.0]` before coverage is "
        "calculated. Semantic fit has score weight 0 but remains stored and available to "
        "retrieval; nice-to-have skills are excluded and returned as `bonus_skills_matched`.",
        "The isotonic mapping is fitted to out-of-fold predictions from the existing "
        "stratified 100-label sample. No other scoring parameter is fitted on labels. "
        f"The versioned mapping note is: {ROUGH_SCALE_NOTE}",
        "",
        "All TECH jobs are scored. `GET /jobs` applies the configured domain filter by default; "
        "pass `domain_filter=false` to disable it.",
        "",
        "### Required-skill match_pct metrics (out-of-fold calibration)",
        "",
        f"Labels: **{len(labels)}**; scored: **{len(valid_labels)}**; "
        f"null `match_pct`: **{null_count}**.",
        "",
        "| Metric | Value | n |",
        "|---|---:|---:|",
    ]
    lines.extend(
        f"| {name} | {value:.3f} | {len(valid_labels)} |"
        for name, value in metric_values.items()
    )
    lines.extend(
        [
            "",
            "### Calibration table",
            "",
            "| Calibrated match_pct band | Jobs | Mean match_pct | Mean label | % label 2 |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for row in calibrated_table:
        lines.append(
            f"| {row['bucket']} | {row['count']} | {row['mean_score']:.2f} | "
            f"{row['mean_label']:.3f} | {row['pct_label_2']:.1f}% |"
        )
    lines.extend(["", "### Explanation provenance and faithfulness", ""])
    if explanation_audit is None:
        lines.append("Explanation audit is pending.")
    else:
        counts = explanation_audit["provenance_counts"]
        lines.extend(
            [
                f"Seeded sample: **{explanation_audit['sample_size']}**; "
                f"LLM provenance: **{counts['llm']}**; template provenance: "
                f"**{counts['template']}**.",
            ]
        )
        if explanation_audit["llm_rate_limited"]:
            lines.append(
                "Groq rate-limited the sample; LLM-only rejection and ungrounded-skill "
                "faithfulness numbers are **N/A**."
            )
        elif counts["llm"]:
            lines.extend(
                [
                    f"LLM-only validator rejection rate: "
                    f"**{explanation_audit['llm_rejection_rate_pct']:.1f}%** "
                    f"({explanation_audit['llm_validator_rejections']} / "
                    f"{explanation_audit['llm_validator_attempts']} validator attempts); "
                    f"ungrounded-skill share: "
                    f"**{explanation_audit['llm_ungrounded_skill_share_pct']:.1f}%**.",
                ]
            )
        else:
            lines.append(
                "LLM-only rejection and ungrounded-skill rates are N/A because no LLM "
                "explanations were generated."
            )
    lines.extend(
        [
            "",
            "### Limitations",
            "",
            "- Single labeler; N=100; stratified sample; no held-out set.",
            "- Semantic fit and nice-to-have showed no signal and are not part of `match_pct`.",
            "- Calibration is a rough display scale conditional on this sample, not a population "
            "probability.",
            f"- TECH jobs in the current corpus: {tech_total}; null scores remain unavailable "
            "rather than being replaced with zero.",
            "",
        ]
    )
    section = "\n".join(lines)
    original = REPORT_PATH.read_text(encoding="utf-8")
    if SECTION_START in original:
        original = original[: original.index(SECTION_START)].rstrip() + "\n\n"
    return original + section


def run() -> None:
    with get_session_factory()() as db:
        profile = db.scalar(select(Profile).where(Profile.user_id == DEFAULT_PROFILE_USER_ID))
        if profile is None:
            raise RuntimeError("The default profile is not seeded.")
        rows = _load_label_rows(db, profile)
        labels = [row["label"] for row in rows]
        raw_scores = [row["raw_score"] for row in rows]
        oof_scores, calibrator = fit_oof_calibration(labels, raw_scores)
        tech_total = int(
            db.scalar(select(func.count(Job.id)).where(Job.is_tech.is_(True)))
            or 0
        )
    payload = _calibration_payload(labels, raw_scores, calibrator)
    CALIBRATION_PATH.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    valid = [
        (label, score)
        for label, score in zip(labels, oof_scores, strict=True)
        if score is not None
    ]
    table = calibration_table(
        [label for label, _ in valid],
        [float(score) for _, score in valid],
    )
    try:
        audit_payload = json.loads(EXPLANATION_AUDIT_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        audit_payload = None
    REPORT_PATH.write_text(
        _render_report(labels, raw_scores, oof_scores, table, audit_payload, tech_total),
        encoding="utf-8",
    )
    print(
        f"Wrote calibration for n={len(labels)} labels ({payload['fit_n']} scored) "
        f"and OOF metrics to {REPORT_PATH.relative_to(REPO_ROOT)}."
    )


if __name__ == "__main__":
    run()
