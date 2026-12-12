"""Batch computation and read APIs for component-based job matches."""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import Job, Match, Profile, SkillsTaxonomy
from app.db.session import get_db
from app.matching.explanations import get_or_generate_match_explanation
from app.matching.filters import build_hard_filters
from app.matching.improvement import improve_match
from app.matching.scoring import (
    compute_profile_matches,
    effective_weights_version,
    persist_match_computations,
    profile_hash_for,
)
from app.profile.routes import DEFAULT_PROFILE_USER_ID

logger = logging.getLogger(__name__)
router = APIRouter(tags=["matches"])


class JobListFilters(BaseModel):
    """Allowlisted hard-filter overrides for match-sorted job browsing."""

    model_config = ConfigDict(extra="forbid")

    location_bucket: Literal[
        "all", "india", "remote", "outside_india_onsite", "global"
    ] | None = None
    max_min_exp_years: float | None = Field(default=None, ge=0.0, le=30.0)
    include_unknown_experience: bool | None = None
    tech_only: bool | None = None
    exclude_staff: bool | None = None
    exclude_senior: bool | None = None


class MatchSummary(BaseModel):
    job_id: int
    title: str
    company: str
    location: str | None
    score: float
    eligibility: dict[str, float | None]
    bonus_skills_matched: list[str]
    computed_at: datetime


class MatchListResponse(BaseModel):
    items: list[MatchSummary]
    total: int
    limit: int
    offset: int


class MatchComputeResponse(BaseModel):
    total_jobs: int
    processed: int
    skipped_cached: int
    remaining: int
    progress_percent: float
    complete: bool
    total_time_seconds: float


class MatchBreakdownResponse(BaseModel):
    job_id: int
    title: str
    company: str
    location: str | None
    url: str
    score: float
    weights_version: str
    profile_hash: str
    computed_at: datetime
    components: dict[str, Any]
    eligibility: dict[str, float | None]
    bonus_skills_matched: list[str]
    explanation: str
    explanation_source: str | None
    improvement_suggestions: list[dict[str, Any]]


def _local_profile(db: Session) -> Profile:
    profile = db.scalar(
        select(Profile).where(Profile.user_id == DEFAULT_PROFILE_USER_ID)
    )
    if profile is None:
        raise HTTPException(status_code=404, detail="Profile not found.")
    return profile


def _settings_with_filters(
    settings: Settings,
    filters: JobListFilters | None,
) -> Settings:
    if filters is None:
        return settings
    updates: dict[str, Any] = {}
    if filters.location_bucket is not None:
        updates["retrieval_location_bucket"] = filters.location_bucket
    if filters.max_min_exp_years is not None:
        updates["retrieval_max_min_exp_years"] = filters.max_min_exp_years
    if filters.include_unknown_experience is not None:
        updates["retrieval_include_unknown_experience"] = filters.include_unknown_experience
    if filters.tech_only is not None:
        updates["retrieval_tech_only"] = filters.tech_only
    if filters.exclude_staff is not None:
        updates["retrieval_exclude_staff"] = filters.exclude_staff
    if filters.exclude_senior is not None:
        updates["retrieval_exclude_senior"] = filters.exclude_senior
    return settings.model_copy(update=updates)


def _eligibility(components: dict[str, Any]) -> dict[str, float | None]:
    return {
        name: round(float(value), 4) if value is not None else None
        for name in ("level_fit", "location_fit")
        if (value := components.get(name)) is None or isinstance(value, (int, float))
    }


def _bonus_skills(components: dict[str, Any]) -> list[str]:
    matched = components.get("matched_skills", [])
    if not isinstance(matched, list):
        return []
    return sorted(
        {
            entry["canonical"]
            for entry in matched
            if isinstance(entry, dict)
            and entry.get("required") is False
            and isinstance(entry.get("canonical"), str)
        }
    )


def _public_score_components(components: dict[str, Any]) -> dict[str, Any]:
    public = dict(components)
    public.pop("nice_to_have_coverage", None)
    public.pop("level_fit", None)
    public.pop("location_fit", None)
    for key in ("matched_skills", "missing_skills", "partial_matches"):
        entries = public.get(key)
        if isinstance(entries, list):
            public[key] = [
                entry for entry in entries
                if isinstance(entry, dict) and entry.get("required") is True
            ]
    return public


@router.post("/matches/compute", response_model=MatchComputeResponse)
def post_compute_matches(
    db: Session = Depends(get_db),
    batch_size: int = Query(default=100, ge=1, le=500),
    max_jobs: int | None = Query(default=None, ge=1),
    force: bool = Query(default=False),
) -> MatchComputeResponse:
    """Compute eligible matches in committed batches; repeated calls resume safely."""
    started = time.perf_counter()
    profile = _local_profile(db)
    settings = get_settings()
    try:
        computations = compute_profile_matches(db, profile, settings=settings)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    total_jobs = len(computations)
    if not computations:
        return MatchComputeResponse(
            total_jobs=0,
            processed=0,
            skipped_cached=0,
            remaining=0,
            progress_percent=100.0,
            complete=True,
            total_time_seconds=round(time.perf_counter() - started, 3),
        )

    profile_hash = computations[0].profile_hash
    weights_version = computations[0].weights_version
    candidate_set_hash = str(computations[0].components["candidate_set_hash"])
    cached_job_ids: set[int] = set()
    if not force:
        rows = db.scalars(
            select(Match).where(
                Match.profile_id == profile.id,
                Match.profile_hash == profile_hash,
                Match.weights_version == weights_version,
            )
        ).all()
        cached_job_ids = {
            row.job_id
            for row in rows
            if row.components_json.get("candidate_set_hash") == candidate_set_hash
        }

    pending = [
        item for item in computations
        if force or item.job_id not in cached_job_ids
    ]
    if max_jobs is not None:
        pending = pending[:max_jobs]
    processed = 0
    for offset in range(0, len(pending), batch_size):
        batch = pending[offset : offset + batch_size]
        processed += persist_match_computations(
            db, profile.id, batch, batch_size=batch_size
        )
        logger.info(
            "Match compute progress profile_id=%d processed=%d total=%d cached=%d",
            profile.id,
            len(cached_job_ids) + processed,
            total_jobs,
            len(cached_job_ids),
        )

    remaining = max(0, total_jobs - len(cached_job_ids) - processed)
    elapsed = time.perf_counter() - started
    return MatchComputeResponse(
        total_jobs=total_jobs,
        processed=processed,
        skipped_cached=len(cached_job_ids),
        remaining=remaining,
        progress_percent=round(
            100.0 * (total_jobs - remaining) / total_jobs, 2
        ),
        complete=remaining == 0,
        total_time_seconds=round(elapsed, 3),
    )


@router.get("/jobs", response_model=MatchListResponse)
def get_jobs(
    db: Session = Depends(get_db),
    sort: Literal["match"] = Query(default="match"),
    filters: str | None = Query(
        default=None,
        description="URL-encoded JSON object of supported hard-filter overrides.",
    ),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> MatchListResponse:
    """List current cached matches by score with optional hard-filter overrides."""
    del sort
    parsed_filters: JobListFilters | None = None
    if filters is not None:
        try:
            parsed_filters = JobListFilters.model_validate_json(filters)
        except ValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail="filters must be valid JSON with supported filter names.",
            ) from exc

    profile = _local_profile(db)
    profile_hash = profile_hash_for(db, profile)
    settings = _settings_with_filters(get_settings(), parsed_filters)
    weights_version = effective_weights_version(settings)
    match_query = (
        select(Match, Job)
        .join(Job, Job.id == Match.job_id)
        .where(
            Match.profile_id == profile.id,
            Match.profile_hash == profile_hash,
            Match.weights_version == weights_version,
            *build_hard_filters(settings),
        )
    )
    total = int(
        db.scalar(
            select(func.count())
            .select_from(match_query.subquery())
        )
        or 0
    )
    rows = db.execute(
        match_query.order_by(Match.score.desc(), Job.id).limit(limit).offset(offset)
    ).all()
    items = [
        MatchSummary(
            job_id=match.job_id,
            title=job.title,
            company=job.company,
            location=job.location,
            score=match.score,
            eligibility=_eligibility(match.components_json),
            bonus_skills_matched=_bonus_skills(match.components_json),
            computed_at=match.computed_at,
        )
        for match, job in rows
    ]
    return MatchListResponse(items=items, total=total, limit=limit, offset=offset)


@router.get("/jobs/{job_id}/match", response_model=MatchBreakdownResponse)
async def get_job_match(
    job_id: int,
    db: Session = Depends(get_db),
) -> MatchBreakdownResponse:
    """Return a current full match breakdown and lazily cache its explanation."""
    profile = _local_profile(db)
    settings = get_settings()
    profile_hash = profile_hash_for(db, profile)
    weights_version = effective_weights_version(settings)
    row = db.execute(
        select(Match, Job)
        .join(Job, Job.id == Match.job_id)
        .where(
            Match.profile_id == profile.id,
            Match.job_id == job_id,
            Match.profile_hash == profile_hash,
            Match.weights_version == weights_version,
        )
    ).first()
    if row is None:
        raise HTTPException(
            status_code=404,
            detail="No current match found; compute matches before requesting a breakdown.",
        )
    match, job = row
    taxonomy_rows = db.scalars(select(SkillsTaxonomy)).all()
    taxonomy = {entry.canonical: entry for entry in taxonomy_rows}
    explanation = await get_or_generate_match_explanation(
        db,
        match,
        taxonomy,
        settings=settings,
    )
    suggestions = improve_match(db, match, settings=settings)
    return MatchBreakdownResponse(
        job_id=job.id,
        title=job.title,
        company=job.company,
        location=job.location,
        url=job.url,
        score=match.score,
        weights_version=match.weights_version,
        profile_hash=match.profile_hash,
        computed_at=match.computed_at,
        components=_public_score_components(match.components_json),
        eligibility=_eligibility(match.components_json),
        bonus_skills_matched=_bonus_skills(match.components_json),
        explanation=explanation,
        explanation_source=match.explanation_source,
        improvement_suggestions=suggestions,
    )
