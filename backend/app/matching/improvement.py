"""Demand-ranked, evidence-honest suggestions for missing required skills."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import distinct, func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import JobSkill, Match, SkillStats
from app.matching.scoring import clip_idf_weight


def rank_missing_skill_suggestions(
    missing_skills: Sequence[Mapping[str, Any]],
    demand_counts: Mapping[str, int],
    raw_idf_weights: Mapping[str, float],
    *,
    settings: Settings | None = None,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Rank missing required skills by top-match demand, then clipped IDF."""
    if limit < 0:
        raise ValueError("Suggestion limit must be nonnegative.")
    config = settings or get_settings()
    candidates: list[tuple[str, int, float]] = []
    seen: set[str] = set()
    for skill in missing_skills:
        canonical = skill.get("canonical")
        if skill.get("required") is not True or not isinstance(canonical, str):
            continue
        if canonical in seen:
            continue
        seen.add(canonical)
        if canonical not in raw_idf_weights:
            raise ValueError(f"Missing raw IDF weight for skill: {canonical}")
        demand = demand_counts.get(canonical, 0)
        if demand < 0:
            raise ValueError(f"Demand count cannot be negative for skill: {canonical}")
        candidates.append(
            (canonical, demand, clip_idf_weight(raw_idf_weights[canonical], config))
        )
    candidates.sort(key=lambda item: (-item[1], -item[2], item[0]))
    return [
        {
            "canonical": canonical,
            "demand": demand,
            "idf_weight": idf_weight,
            "suggestion": (
                f"Build a project using {canonical}, then add it to your profile only "
                "when you can link documented evidence."
            ),
        }
        for canonical, demand, idf_weight in candidates[:limit]
    ]


def improve_match(
    db: Session,
    match: Match,
    *,
    top_matches_limit: int = 100,
    suggestion_limit: int = 3,
    settings: Settings | None = None,
) -> list[dict[str, Any]]:
    """Use required-skill demand from the profile's current top matches."""
    if top_matches_limit < 1:
        raise ValueError("Top match demand window must be positive.")
    missing = match.components_json.get("missing_skills", [])
    if not isinstance(missing, list):
        raise ValueError("Match components contain an invalid missing_skills value.")
    required_missing = [
        skill
        for skill in missing
        if isinstance(skill, dict) and skill.get("required") is True
    ]
    if not required_missing:
        return []

    ranked_matches = db.scalars(
        select(Match)
        .where(
            Match.profile_id == match.profile_id,
            Match.profile_hash == match.profile_hash,
            Match.weights_version == match.weights_version,
        )
        .order_by(Match.score.desc().nullslast(), Match.job_id)
    ).all()
    candidate_set_hash = match.components_json.get("candidate_set_hash")
    top_job_ids = [
        row.job_id
        for row in ranked_matches
        if row.components_json.get("candidate_set_hash") == candidate_set_hash
    ][:top_matches_limit]
    if not top_job_ids:
        return []

    demand_rows = db.execute(
        select(
            JobSkill.skill_canonical,
            func.count(distinct(JobSkill.job_id)),
        )
        .where(
            JobSkill.job_id.in_(top_job_ids),
            JobSkill.required.is_(True),
        )
        .group_by(JobSkill.skill_canonical)
    ).all()
    demand_counts = {canonical: int(count) for canonical, count in demand_rows}

    skill_names = sorted(
        {
            str(skill["canonical"])
            for skill in required_missing
            if isinstance(skill.get("canonical"), str)
        }
    )
    weight_rows = db.execute(
        select(SkillStats.skill_canonical, SkillStats.idf_weight).where(
            SkillStats.skill_canonical.in_(skill_names)
        )
    ).all()
    raw_idf_weights = {canonical: float(weight) for canonical, weight in weight_rows}
    return rank_missing_skill_suggestions(
        required_missing,
        demand_counts,
        raw_idf_weights,
        settings=settings,
        limit=suggestion_limit,
    )
