"""Evaluate saved human relevance labels without recomputing labeled match scores."""

from __future__ import annotations

import math
import statistics
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.db.models import Job, JobSkill, Label, Match, Profile, SkillsTaxonomy  # noqa: E402
from app.db.session import get_session_factory  # noqa: E402
from app.eval.metrics import (  # noqa: E402
    bootstrap_confidence_intervals,
    calibration_table,
    ndcg_at_k,
    precision_at_k,
    ranking_metrics,
    spearman_correlation,
    stratified_folds,
)
from app.matching.embeddings import job_embedding_text, profile_embedding_text  # noqa: E402
from app.matching.explanations import validate_explanation  # noqa: E402
from app.matching.filters import classify_job_location, target_domains  # noqa: E402
from app.matching.retrieval import reciprocal_rank_fusion, tokenize  # noqa: E402
from app.matching.scoring import (  # noqa: E402
    calculate_weighted_score,
    cosine_similarity,
)
from app.profile.routes import DEFAULT_PROFILE_USER_ID  # noqa: E402
from fit_weights import COMPONENTS, fit_component_weights  # noqa: E402

BOOTSTRAP_REPLICATES = 1000
BOOTSTRAP_SEED = 42
ABLATION_NAMES = (
    "Keyword-only (BM25)",
    "Dense-only",
    "Hybrid RRF",
    "Hybrid + cross-encoder",
    "Full component score (default weights)",
    "Full component score (learned weights, OOF)",
)


def _percentile_interval(values: list[float]) -> tuple[float, float]:
    ordered = sorted(values)
    low = ordered[max(0, math.floor(0.025 * (len(ordered) - 1)))]
    high = ordered[min(len(ordered) - 1, math.ceil(0.975 * (len(ordered) - 1)))]
    return low, high


def _paired_difference_interval(
    labels: list[int],
    left: list[float],
    right: list[float],
    metric_name: str,
) -> tuple[float, float]:
    import numpy as np

    rng = np.random.default_rng(BOOTSTRAP_SEED)
    differences: list[float] = []
    for indices in rng.integers(0, len(labels), size=(BOOTSTRAP_REPLICATES, len(labels))):
        y = [labels[int(index)] for index in indices]
        a = [left[int(index)] for index in indices]
        b = [right[int(index)] for index in indices]
        if metric_name == "ndcg_at_10":
            differences.append(ndcg_at_k(y, a) - ndcg_at_k(y, b))
        elif metric_name == "precision_at_5":
            differences.append(precision_at_k(y, a) - precision_at_k(y, b))
        else:
            differences.append(spearman_correlation(y, a) - spearman_correlation(y, b))
    return _percentile_interval(differences)


def _score_with_weights(
    components: dict[str, Any],
    weights: dict[str, float],
) -> float:
    active = [
        (float(components[name]), weight)
        for name, weight in weights.items()
        if components.get(name) is not None
    ]
    denominator = sum(weight for _, weight in active)
    if denominator <= 0.0:
        raise ValueError("A labeled match has no positively weighted components.")
    return 100.0 * sum(value * weight for value, weight in active) / denominator


def _load_rows(db: Session, profile: Profile) -> list[dict[str, Any]]:
    rows = db.execute(
        select(Label.relevance, Match.score, Match.components_json, Job)
        .join(
            Match,
            (Match.profile_id == Label.profile_id) & (Match.job_id == Label.job_id),
        )
        .join(Job, Job.id == Label.job_id)
        .where(Label.profile_id == profile.id)
        .order_by(Label.job_id)
    ).all()
    if not rows:
        raise RuntimeError("No labeled jobs with saved matches were found.")
    skill_rows = db.execute(
        select(JobSkill.job_id, JobSkill.skill_canonical)
        .where(
            JobSkill.required.is_(True),
            JobSkill.job_id.in_([job.id for _, _, _, job in rows]),
        )
        .order_by(JobSkill.job_id, JobSkill.skill_canonical)
    ).all()
    skills_by_job: dict[int, set[str]] = {}
    for job_id, skill in skill_rows:
        skills_by_job.setdefault(job_id, set()).add(skill)

    return [
        {
            "label": int(label),
            "score": float(score),
            "components": dict(components),
            "job": job,
            "document": job_embedding_text(job, sorted(skills_by_job.get(job.id, set()))),
        }
        for label, score, components, job in rows
    ]


def _retrieval_ablations(
    profile: Profile,
    rows: list[dict[str, Any]],
) -> tuple[dict[str, list[float]], float]:
    from rank_bm25 import BM25Okapi
    from sentence_transformers import CrossEncoder

    if profile.embedding is None:
        raise ValueError("The profile embedding is missing; evaluation cannot run dense-only.")
    query = profile_embedding_text(profile)
    documents = [row["document"] for row in rows]
    model = BM25Okapi([tokenize(document) for document in documents])
    keyword_scores = [float(value) for value in model.get_scores(tokenize(query))]
    dense_scores = [
        cosine_similarity(profile.embedding, row["job"].embedding)
        if row["job"].embedding is not None
        else -1.0
        for row in rows
    ]
    indices = list(range(len(rows)))
    keyword_ranking = sorted(indices, key=lambda index: (-keyword_scores[index], index))
    dense_ranking = sorted(indices, key=lambda index: (-dense_scores[index], index))
    rrf_scores_by_index = dict(
        reciprocal_rank_fusion([keyword_ranking, dense_ranking], limit=len(rows))
    )
    rrf_scores = [rrf_scores_by_index[index] for index in indices]

    rerank_order = sorted(indices, key=lambda index: (-rrf_scores[index], index))[:20]
    reranker = CrossEncoder(get_settings().retrieval_reranker_model)
    rerank_started = time.perf_counter()
    raw_reranker_scores = reranker.predict([(query, documents[index]) for index in rerank_order])
    cross_encoder_elapsed = (time.perf_counter() - rerank_started) * 1000
    tolist = getattr(raw_reranker_scores, "tolist", None)
    top_scores = [float(score) for score in (tolist() if callable(tolist) else raw_reranker_scores)]
    floor = min(top_scores) if top_scores else 0.0
    reranker_scores = [floor - (len(rows) + index) * 1e-6 for index in indices]
    for index, value in zip(rerank_order, top_scores, strict=True):
        reranker_scores[index] = value
    return (
        {
            "Keyword-only (BM25)": keyword_scores,
            "Dense-only": dense_scores,
            "Hybrid RRF": rrf_scores,
            "Hybrid + cross-encoder": reranker_scores,
        },
        cross_encoder_elapsed,
    )


def _learned_out_of_fold_scores(
    labels: list[int],
    components: list[dict[str, Any]],
) -> tuple[list[float], dict[str, float], float]:
    samples = list(zip(components, labels, strict=True))
    learned_weights, _, auc = fit_component_weights(samples)
    scores = [0.0] * len(labels)
    for train_indices, test_indices in stratified_folds(labels, n_splits=5, seed=42):
        train_samples = [samples[index] for index in train_indices]
        fold_weights, _, _ = fit_component_weights(train_samples)
        for index in test_indices:
            scores[index] = _score_with_weights(components[index], fold_weights)
    return scores, learned_weights, auc


def _latency_benchmark(db: Session, profile: Profile) -> dict[str, Any]:
    from app.matching.retrieval import retrieve_profile_jobs

    search_times: list[float] = []
    compute_times: list[float] = []
    settings = get_settings()
    retrieve_profile_jobs(db, profile)
    sample_job_ids = db.scalars(
        select(Match.job_id)
        .where(Match.profile_id == profile.id)
        .order_by(Match.job_id)
        .limit(100)
    ).all()
    if len(sample_job_ids) < 100:
        raise RuntimeError("At least 100 saved match components are required for latency.")
    for _ in range(100):
        started = time.perf_counter()
        retrieve_profile_jobs(db, profile)
        search_times.append((time.perf_counter() - started) * 1000)
    for job_id in sample_job_ids:
        started = time.perf_counter()
        components = db.scalar(
            select(Match.components_json).where(
                Match.profile_id == profile.id,
                Match.job_id == job_id,
            )
        )
        if components is None:
            raise RuntimeError(f"Saved match components are missing for job {job_id}.")
        calculate_weighted_score(components, settings)
        compute_times.append((time.perf_counter() - started) * 1000)

    def summary(values: list[float]) -> dict[str, float]:
        return {
            "p50_ms": statistics.median(values),
            "p95_ms": sorted(values)[math.ceil(0.95 * len(values)) - 1],
            "queries": len(values),
        }

    return {
        "search": summary(search_times),
        "match_compute_per_job": summary(compute_times),
    }


def _write_report(
    rows: list[dict[str, Any]],
    metric_results: dict[str, dict[str, float]],
    intervals: dict[str, dict[str, tuple[float, float]]],
    calibration: list[dict[str, float | int | str]],
    disagreements: list[dict[str, Any]],
    learned_weights: dict[str, float],
    default_weights: dict[str, float],
    auc: float,
    explanation_stats: dict[str, float | int],
    latency: dict[str, Any],
    cross_encoder_latency: dict[str, float],
    paired_differences: dict[str, tuple[float, float]],
    target_domain_counts: tuple[int, int],
) -> None:
    labels = [row["label"] for row in rows]
    classes = Counter(labels)
    buckets = Counter(
        classify_job_location(row["job"].location, row["job"].remote_type)
        for row in rows
    )
    remote_types = Counter(row["job"].remote_type for row in rows)
    domains = target_domains()
    labeled_outside = sum(
        row["job"].is_tech and row["job"].domain not in domains for row in rows
    )
    lines = [
        "# Phase 3 Evaluation Results",
        "",
        f"Labels evaluated: **{len(rows)}**.",
        "Existing stored matches were evaluated without recomputing the labeled sample.",
        "",
        "## Label audit and target-domain filter",
        "",
        "| Audit | Count |",
        "|---|---:|",
        f"| Total labels | {len(rows)} |",
        f"| Class 0 | {classes.get(0, 0)} |",
        f"| Class 1 | {classes.get(1, 0)} |",
        f"| Class 2 | {classes.get(2, 0)} |",
        f"| India bucket | {buckets.get('india', 0)} |",
        f"| Remote bucket | {buckets.get('remote', 0)} |",
        f"| outside_india_onsite bucket | {buckets.get('outside_india_onsite', 0)} |",
        f"| Labeled TECH outside target domains (unchanged) | "
        f"{labeled_outside} |",
        f"| All TECH jobs removed by target-domain filter | "
        f"{target_domain_counts[0] - target_domain_counts[1]} |",
        "",
        f"Remote types in the labeled sample (separate from location buckets): "
        f"`{dict(remote_types)}`.",
        "",
        "## Protocol and sample caveat",
        "",
        "The learned-weight model uses deterministic 5-fold stratified cross-validation (seed 42).",
        "Every learned score in the metrics table is out-of-fold; the final learned weights and",
        "cross-validated AUC are reported separately. Fixed retrieval ablations and default",
        "component scores are not tuned on these labels.",
        "The labels are a stratified, score-aware sample—not a probability sample of all jobs.",
        "nDCG, Precision@5, Spearman, calibration, AUC, and ablation comparisons are all",
        "conditional on these selection strata; none is a population-weighted estimate.",
        "In particular, calibration and precision reflect this sample's relevance prevalence.",
        "Target-domain filtering excludes some already-labeled TECH jobs from future results;",
        "their saved matches remain unchanged and are included in this evaluation.",
        "",
        "## Ranking metrics and paired bootstrap 95% confidence intervals",
        "",
        "| Model | nDCG@10 CI | Precision@5 CI | Spearman CI | Paired nDCG delta CI |",
        "|---|---:|---:|---:|---:|",
    ]
    for name in ABLATION_NAMES:
        values = metric_results[name]
        ci = intervals[name]
        delta = paired_differences.get(name)
        delta_text = "reference" if delta is None else f"[{delta[0]:.3f}, {delta[1]:.3f}]"
        marker = " (within CI)" if delta is not None and delta[0] <= 0.0 <= delta[1] else ""
        lines.append(
            f"| {name} | {values['ndcg_at_10']:.3f} "
            f"[{ci['ndcg_at_10'][0]:.3f}, {ci['ndcg_at_10'][1]:.3f}] | "
            f"{values['precision_at_5']:.3f} "
            f"[{ci['precision_at_5'][0]:.3f}, {ci['precision_at_5'][1]:.3f}] | "
            f"{values['spearman']:.3f} "
            f"[{ci['spearman'][0]:.3f}, {ci['spearman'][1]:.3f}] | "
            f"{delta_text}{marker} |"
        )
    lines.extend(
        [
            "",
            "Flag a difference when the paired 95% nDCG delta interval includes zero.",
            "",
            "## Calibration (default full component score)",
            "",
            "| Score bucket | Jobs | Mean score | Mean label | % label 2 |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for row in calibration:
        lines.append(
            f"| {row['bucket']} | {row['count']} | {row['mean_score']:.2f} | "
            f"{row['mean_label']:.3f} | {row['pct_label_2']:.1f}% |"
        )
    lines.extend(
        [
            "",
            "## Fit-weight model",
            "",
            f"Cross-validated AUC (relevance >= 1): **{auc:.3f}**.",
            "",
            "| Component | Default weight | Learned weight |",
            "|---|---:|---:|",
        ]
    )
    for component in COMPONENTS:
        lines.append(
            f"| {component} | {default_weights[component]:.4f} | {learned_weights[component]:.4f} |"
        )
    lines.extend(
        [
            "",
            "## Ten largest label/score disagreements",
            "",
            "Disagreement is `abs(label - 2*score/100)`; review the saved match and label.",
            "",
            "| Job ID | Company | Title | Label | Score | Disagreement |",
            "|---:|---|---|---:|---:|---:|",
        ]
    )
    for row in disagreements:
        lines.append(
            f"| {row['job_id']} | {row['company']} | {row['title']} | {row['label']} | "
            f"{row['score']:.2f} | {row['disagreement']:.3f} |"
        )
    lines.extend(
        [
            "",
            "## Explanation faithfulness",
            "",
            f"Revalidated explanations: {explanation_stats['sample_size']}; "
            f"validator rejection rate: "
            f"{explanation_stats['rejection_rate_pct']:.1f}%; share mentioning a skill absent from "
            f"`components_json`: {explanation_stats['unallowed_skill_share_pct']:.1f}%.",
            "",
            "## Latency",
            "",
            "| Path | Queries/candidates | p50 ms | p95 ms | Batch total ms |",
            "|---|---:|---:|---:|---:|",
            f"| Search | 100 | {latency['search']['p50_ms']:.2f} | "
            f"{latency['search']['p95_ms']:.2f} | - |",
            f"| Match compute (single-job DB + deterministic scoring) | 100 | "
            f"{latency['match_compute_per_job']['p50_ms']:.4f} | "
            f"{latency['match_compute_per_job']['p95_ms']:.4f} | - |",
            f"| Cross-encoder batch inference | 20 | - | - | "
            f"{cross_encoder_latency['batch_ms']:.2f} |",
            "",
            "## Skill-extraction annotation status",
            "",
            "Use `python scripts/label_extraction.py` to hand-label 50 random TECH jobs.",
            "Its `--report` mode computes required/nice-to-have field precision, recall, and F1",
            "for rule-only, LLM-only,",
            "and the union, using `JobSkill.source`.",
            "",
            "## Blind relabel agreement",
            "",
            "Second-pass labels are pending. Run `python scripts/relabel_check.py` to serve 20",
            "previously labeled jobs without exposing the original answers; the script reports",
            "agreement and Cohen's kappa after the second labels are entered.",
            "",
            "## Limitations",
            "",
            f"- Label count: {len(rows)} (minimum reached, but uncertainty remains substantial).",
            "- Single labeler; no inter-annotator reliability estimate is available.",
            "- Score-aware stratified sampling makes metrics sample-conditional.",
            "- Bootstrap intervals do not correct sampling bias.",
            "- Relevance >= 1 defines positives for AUC and Precision@5; nDCG uses graded labels.",
        ]
    )
    (REPO_ROOT / "docs" / "eval_results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_evaluation() -> None:
    with get_session_factory()() as db:
        profile = db.scalar(select(Profile).where(Profile.user_id == DEFAULT_PROFILE_USER_ID))
        if profile is None:
            raise RuntimeError("The default profile is missing.")
        rows = _load_rows(db, profile)
        domains = target_domains()
        total_tech_jobs = int(
            db.scalar(select(func.count(Job.id)).where(Job.is_tech.is_(True))) or 0
        )
        kept_tech_jobs = (
            int(
                db.scalar(
                    select(func.count(Job.id)).where(
                        Job.is_tech.is_(True),
                        Job.domain.in_(domains),
                    )
                )
                or 0
            )
            if domains
            else total_tech_jobs
        )
        labels = [row["label"] for row in rows]
        components = [row["components"] for row in rows]

        retrieval_scores, cross_encoder_elapsed = _retrieval_ablations(profile, rows)
        default_scores = [row["score"] for row in rows]
        learned_scores, learned_weights, auc = _learned_out_of_fold_scores(labels, components)
        model_scores = retrieval_scores | {
            "Full component score (default weights)": default_scores,
            "Full component score (learned weights, OOF)": learned_scores,
        }
        metric_results = {
            name: ranking_metrics(labels, scores) for name, scores in model_scores.items()
        }
        intervals = {
            name: bootstrap_confidence_intervals(
                labels, scores, n_bootstrap=BOOTSTRAP_REPLICATES, seed=BOOTSTRAP_SEED
            )
            for name, scores in model_scores.items()
        }
        paired_differences = {
            name: _paired_difference_interval(
                labels, model_scores[name], default_scores, "ndcg_at_10"
            )
            for name in ABLATION_NAMES
            if name != "Full component score (default weights)"
        }
        default_weights = {
            component: getattr(get_settings(), setting)
            for component, setting in zip(
                COMPONENTS,
                (
                    "match_required_skill_weight",
                    "match_nice_to_have_weight",
                    "match_semantic_weight",
                    "match_level_weight",
                    "match_location_weight",
                ),
                strict=True,
            )
        }
        default_total = sum(default_weights.values())
        default_weights = {name: weight / default_total for name, weight in default_weights.items()}
        explanation_rows = db.execute(
            select(Match.explanation, Match.components_json)
            .join(Label, (Label.profile_id == Match.profile_id) & (Label.job_id == Match.job_id))
            .where(Label.profile_id == profile.id)
            .order_by(Label.job_id)
            .limit(100)
        ).all()
        taxonomy = {row.canonical: row for row in db.scalars(select(SkillsTaxonomy)).all()}
        rejections = 0
        unallowed = 0
        for explanation, facts in explanation_rows:
            issues = validate_explanation(explanation, facts, taxonomy)
            if issues:
                rejections += 1
            if any(issue.startswith("Unallowed skills mentioned:") for issue in issues):
                unallowed += 1
        sample_count = len(explanation_rows)
        explanation_stats: dict[str, float | int] = {
            "sample_size": sample_count,
            "rejection_rate_pct": 100.0 * rejections / sample_count if sample_count else 0.0,
            "unallowed_skill_share_pct": 100.0 * unallowed / sample_count if sample_count else 0.0,
        }
        disagreements = sorted(
            [
                {
                    "job_id": row["job"].id,
                    "company": row["job"].company,
                    "title": row["job"].title,
                    "label": row["label"],
                    "score": row["score"],
                    "disagreement": abs(row["label"] - 2.0 * row["score"] / 100.0),
                }
                for row in rows
            ],
            key=lambda row: (-row["disagreement"], row["job_id"]),
        )[:10]
        latency = _latency_benchmark(db, profile)

    cross_encoder_latency = {
        "batch_ms": cross_encoder_elapsed,
    }
    _write_report(
        rows,
        metric_results,
        intervals,
        calibration_table(labels, default_scores),
        disagreements,
        learned_weights,
        default_weights,
        auc,
        explanation_stats,
        latency,
        cross_encoder_latency,
        paired_differences,
        (total_tech_jobs, kept_tech_jobs),
    )
    print(f"Wrote docs/eval_results.md for {len(rows)} labeled jobs.")


if __name__ == "__main__":
    run_evaluation()
