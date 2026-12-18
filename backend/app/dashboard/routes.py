"""Dashboard summaries for the current profile and its saved matches."""

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import Match, Profile, SkillStats
from app.db.session import get_db
from app.matching.improvement import rank_missing_skill_suggestions
from app.matching.presentation import MatchBand, match_band
from app.matching.scoring import effective_weights_version, profile_cache_hash_for
from app.profile.visitor import get_or_create_profile

router = APIRouter(tags=["dashboard"])


class DashboardBandDistribution(BaseModel):
    strong: int
    moderate: int
    low: int
    insufficient_data: int


class DashboardResponse(BaseModel):
    total_matches: int
    band_distribution: DashboardBandDistribution
    is_stale: bool


class SkillGapItem(BaseModel):
    canonical: str
    demand: int
    idf_weight: float
    suggestion: str


class SkillGapResponse(BaseModel):
    matches_considered: int
    items: list[SkillGapItem]


def _profile(db: Session, request: Request) -> Profile:
    profile = get_or_create_profile(
        db,
        request,
        create_visitor=True,
        settings=get_settings(),
    )
    db.commit()
    return profile


def _current_matches(db: Session, profile: Profile) -> list[Match]:
    return list(db.scalars(
        select(Match)
        .where(Match.profile_id == profile.id)
        .order_by(Match.score.desc().nullslast(), Match.job_id)
    ).all())


@router.get("/dashboard", response_model=DashboardResponse)
def get_dashboard(request: Request, db: Session = Depends(get_db)) -> DashboardResponse:
    profile = _profile(db, request)
    matches = _current_matches(db, profile)
    settings = get_settings()
    current_hash = profile_cache_hash_for(db, profile)
    weights_version = effective_weights_version(settings)
    distribution: dict[MatchBand, int] = {
        "strong": 0,
        "moderate": 0,
        "low": 0,
        "insufficient_data": 0,
    }
    for match in matches:
        distribution[
            match_band(
                match.score,
                strong_threshold=settings.match_strong_band_threshold,
                moderate_threshold=settings.match_moderate_band_threshold,
            )
        ] += 1
    return DashboardResponse(
        total_matches=len(matches),
        band_distribution=DashboardBandDistribution(**distribution),
        is_stale=any(
            match.profile_hash != current_hash
            or match.weights_version != weights_version
            for match in matches
        ),
    )


@router.get("/dashboard/skill-gaps", response_model=SkillGapResponse)
def get_skill_gaps(
    request: Request,
    limit: int = Query(default=10, ge=1, le=50),
    top_matches: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
) -> SkillGapResponse:
    matches = _current_matches(db, _profile(db, request))[:top_matches]
    missing_counts: dict[str, int] = {}
    missing_skills: list[dict[str, Any]] = []
    for match in matches:
        components = match.components_json
        missing = components.get("missing_skills", [])
        if not isinstance(missing, list):
            continue
        for item in missing:
            if (
                isinstance(item, dict)
                and item.get("required") is True
                and isinstance(item.get("canonical"), str)
            ):
                canonical = item["canonical"]
                missing_counts[canonical] = missing_counts.get(canonical, 0) + 1
                missing_skills.append(item)

    weights = {
        skill: float(weight)
        for skill, weight in db.execute(
            select(SkillStats.skill_canonical, SkillStats.idf_weight).where(
                SkillStats.skill_canonical.in_(missing_counts)
            )
        ).all()
    }
    ranked = rank_missing_skill_suggestions(
        missing_skills,
        missing_counts,
        weights,
        settings=get_settings(),
        limit=limit,
    )
    return SkillGapResponse(
        matches_considered=len(matches),
        items=[SkillGapItem.model_validate(item) for item in ranked],
    )
