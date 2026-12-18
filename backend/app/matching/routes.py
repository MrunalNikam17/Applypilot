"""Batch computation and read APIs for component-based job matches."""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import Job, Match, MatchRecomputeStatus, Profile, SkillsTaxonomy
from app.db.session import get_db
from app.matching.explanations import get_or_generate_match_explanation
from app.matching.filters import build_hard_filters, classify_job_location
from app.matching.improvement import improve_match
from app.matching.presentation import MatchBand, match_band
from app.matching.recompute import (
    get_background_engine,
    run_profile_match_recompute,
    schedule_match_recompute,
)
from app.matching.scoring import (
    compute_level_fit,
    compute_profile_matches,
    effective_weights_version,
    job_content_hashes,
    persist_match_computations,
    profile_cache_hash_for,
)
from app.profile.visitor import get_or_create_profile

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
    match_pct: float | None
    match_band: MatchBand
    reason: Literal["insufficient_data", "computing"] | None
    is_stale: bool
    eligibility: dict[str, str | float | None]
    bonus_skills_matched: list[str]
    required_skills_total: int
    required_skills_matched: int
    computed_at: datetime | None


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


class MatchStatusResponse(BaseModel):
    state: Literal["idle", "running", "done", "failed"]
    processed: int
    total: int
    started_at: datetime | None


class MatchBreakdownResponse(BaseModel):
    job_id: int
    title: str
    company: str
    location: str | None
    url: str
    match_pct: float | None
    match_band: MatchBand
    reason: Literal["insufficient_data", "computing"] | None
    is_stale: bool
    weights_version: str
    profile_hash: str
    computed_at: datetime
    components: dict[str, Any]
    eligibility: dict[str, str | float | None]
    bonus_skills_matched: list[str]
    explanation: str
    explanation_source: str | None
    improvement_suggestions: list[dict[str, Any]]


class JobDetailResponse(MatchBreakdownResponse):
    description: str
    posted_at: datetime | None
    remote_type: str
    domain: str
    seniority: str
    min_exp: float | None


def _local_profile(db: Session, request: Request) -> Profile:
    profile = get_or_create_profile(
        db,
        request,
        create_visitor=True,
        settings=get_settings(),
    )
    db.commit()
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


def _eligibility(components: dict[str, Any]) -> dict[str, str | float | None]:
    level_fit = float(components["level_fit"])
    seniority = str(components["seniority"])
    min_exp = components["min_exp"]
    if seniority in {"staff", "principal"} or (
        isinstance(min_exp, (int, float)) and float(min_exp) >= 8.0
    ):
        level_word = "Unlikely"
    elif level_fit >= 0.75:
        level_word = "Good"
    elif level_fit >= 0.45:
        level_word = "Stretch"
    else:
        level_word = "Unlikely"
    remote_type = str(components["remote_type"])
    location = str(components.get("location") or "")
    if remote_type == "remote":
        location_folded = location.casefold()
        if re.search(r"\bus\s*(?:only|citizens|persons)\b", location_folded):
            remote_type = "us_only"
        elif any(term in location_folded for term in (
            "united states", "u.s.", "usa", "canada", "uk",
            "united kingdom", "india", "germany", "france", "singapore",
            "australia", "bengaluru", "bangalore", "london", "mumbai",
            "new york", "san francisco",
        )):
            remote_type = "remote_check_eligibility"
    return {
        "location_bucket": components["location_bucket"],
        "remote_type": remote_type,
        "level_fit": level_word,
        "min_exp": components["min_exp"],
        "seniority": components["seniority"],
    }


def _eligibility_for_job(
    job: Job,
    settings: Settings,
) -> dict[str, str | float | None]:
    level_fit = compute_level_fit(job, settings)
    if job.seniority in {"staff", "principal"} or (
        job.min_exp is not None and job.min_exp >= 8.0
    ):
        level_word = "Unlikely"
    elif level_fit >= 0.75:
        level_word = "Good"
    elif level_fit >= 0.45:
        level_word = "Stretch"
    else:
        level_word = "Unlikely"
    remote_type = job.remote_type
    location = (job.location or "").strip()
    if remote_type == "remote":
        if re.search(
            r"\b(?:united states|u\.s\.|usa|us only|canada|uk|united kingdom|"
            r"india|germany|france|singapore|australia)\b",
            location,
            re.IGNORECASE,
        ):
            remote_type = "remote_check_eligibility"
        if re.search(r"\bus\s*(?:only|citizens|persons)\b", location, re.IGNORECASE):
            remote_type = "us_only"
    return {
        "location_bucket": classify_job_location(job.location, job.remote_type),
        "remote_type": remote_type,
        "level_fit": level_word,
        "min_exp": job.min_exp,
        "seniority": job.seniority,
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


def _required_skill_counts(components: dict[str, Any]) -> tuple[int, int]:
    matched = {
        entry["canonical"]
        for entry in components.get("matched_skills", [])
        if isinstance(entry, dict)
        and entry.get("required") is True
        and isinstance(entry.get("canonical"), str)
    }
    missing = {
        entry["canonical"]
        for entry in components.get("missing_skills", [])
        if isinstance(entry, dict)
        and entry.get("required") is True
        and isinstance(entry.get("canonical"), str)
    }
    return len(matched | missing), len(matched)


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
    request: Request,
    db: Session = Depends(get_db),
    batch_size: int = Query(default=100, ge=1, le=500),
    max_jobs: int | None = Query(default=None, ge=1),
    force: bool = Query(default=False),
) -> MatchComputeResponse:
    """Compute eligible matches in committed batches; repeated calls resume safely."""
    started = time.perf_counter()
    profile = _local_profile(db, request)
    settings = get_settings()
    jobs = db.scalars(
        select(Job).where(Job.is_tech.is_(True)).order_by(Job.id)
    ).all()
    total_jobs = len(jobs)
    if not jobs:
        return MatchComputeResponse(
            total_jobs=0,
            processed=0,
            skipped_cached=0,
            remaining=0,
            progress_percent=100.0,
            complete=True,
            total_time_seconds=round(time.perf_counter() - started, 3),
        )

    profile_hash = profile_cache_hash_for(db, profile)
    weights_version = effective_weights_version(settings)
    content_hashes = job_content_hashes(db, jobs)
    cached_job_ids: set[int] = set()
    if not force:
        rows = db.scalars(
            select(Match).where(
                Match.profile_id == profile.id,
            )
        ).all()
        rows_by_job = {row.job_id: row for row in rows}
        cached_job_ids = {
            job.id
            for job in jobs
            if (
                (row := rows_by_job.get(job.id)) is not None
                and row.profile_hash == profile_hash
                and row.weights_version == weights_version
                and row.components_json.get("job_content_hash") == content_hashes[job.id]
            )
        }

    pending_job_ids = [job.id for job in jobs if job.id not in cached_job_ids]
    if max_jobs is not None:
        pending_job_ids = pending_job_ids[:max_jobs]
    try:
        pending = compute_profile_matches(
            db,
            profile,
            settings=settings,
            job_ids=set(pending_job_ids),
            skip_semantic=not profile.is_owner,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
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


@router.get("/matches/status", response_model=MatchStatusResponse)
def get_match_status(request: Request, db: Session = Depends(get_db)) -> MatchStatusResponse:
    profile = _local_profile(db, request)
    status = db.get(MatchRecomputeStatus, profile.id)
    if status is None:
        return MatchStatusResponse(
            state="idle",
            processed=0,
            total=0,
            started_at=None,
        )
    return MatchStatusResponse(
        state=status.state,
        processed=status.processed,
        total=status.total,
        started_at=status.started_at,
    )


@router.post(
    "/matches/recompute",
    response_model=MatchStatusResponse,
    status_code=202,
)
def post_recompute_matches(
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> MatchStatusResponse:
    profile = _local_profile(db, request)
    run_id = schedule_match_recompute(db, profile.id)
    background_tasks.add_task(
        run_profile_match_recompute,
        profile.id,
        get_background_engine(db),
        run_id,
    )
    status = db.get(MatchRecomputeStatus, profile.id)
    if status is None:
        raise RuntimeError("Recomputation status was not persisted.")
    return MatchStatusResponse(
        state=status.state,
        processed=status.processed,
        total=status.total,
        started_at=status.started_at,
    )


@router.get("/jobs", response_model=MatchListResponse)
def get_jobs(
    request: Request,
    db: Session = Depends(get_db),
    q: str | None = Query(default=None, max_length=200),
    location_bucket: Literal[
        "all", "india", "remote", "outside_india_onsite", "global"
    ] | None = Query(default=None),
    remote_type: Literal["remote", "hybrid", "onsite", "unknown"] | None = Query(default=None),
    seniority: Literal[
        "intern", "new_grad", "junior", "mid", "senior", "staff", "unknown"
    ] | None = Query(default=None),
    sort: Literal["match", "recent"] = Query(default="match"),
    show_senior_roles: bool = Query(
        default=False,
        description="Include staff/principal roles; hidden by default.",
    ),
    filters: str | None = Query(
        default=None,
        description="URL-encoded JSON object of supported hard-filter overrides.",
    ),
    domain_filter: bool = Query(
        default=True,
        description="Limit results to configured target domains.",
    ),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> MatchListResponse:
    """Search TECH jobs and include their latest score while matches are refreshed."""
    parsed_filters: JobListFilters | None = None
    if filters is not None:
        try:
            parsed_filters = JobListFilters.model_validate_json(filters)
        except ValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail="filters must be valid JSON with supported filter names.",
            ) from exc

    profile = _local_profile(db, request)
    profile_hash = profile_cache_hash_for(db, profile)
    settings = get_settings().model_copy(
        update={
            "retrieval_max_min_exp_years": None,
            "retrieval_include_unknown_experience": True,
            "retrieval_exclude_staff": not show_senior_roles,
            "retrieval_exclude_senior": False,
        }
    )
    settings = _settings_with_filters(settings, parsed_filters)
    weights_version = effective_weights_version(settings)
    match_query = (
        select(Job, Match)
        .outerjoin(
            Match,
            and_(Match.job_id == Job.id, Match.profile_id == profile.id),
        )
        .where(
            *build_hard_filters(
                settings,
                location_bucket=location_bucket,
                domain_filter=domain_filter,
            ),
        )
    )
    if remote_type is not None:
        match_query = match_query.where(Job.remote_type == remote_type)
    if seniority is not None:
        match_query = match_query.where(Job.seniority == seniority)
    if q and q.strip():
        term = f"%{q.strip()}%"
        match_query = match_query.where(
            or_(
                Job.title.ilike(term),
                Job.company.ilike(term),
                Job.description_raw.ilike(term),
            )
        )
    total = int(
        db.scalar(
            select(func.count())
            .select_from(match_query.subquery())
        )
        or 0
    )
    has_any_matches = bool(
        db.scalar(
            select(func.count(Match.id)).where(Match.profile_id == profile.id)
        )
    )
    if sort == "match" and has_any_matches:
        rows = db.execute(match_query).all()

        def match_sort_key(row: tuple[Job, Match | None]) -> tuple[float, float, float, int]:
            job, match = row
            if match is None or match.score is None:
                band_rank = 3.0
            else:
                if match.score >= settings.match_strong_band_threshold:
                    band_rank = 0.0
                elif match.score >= settings.match_moderate_band_threshold:
                    band_rank = 1.0
                else:
                    band_rank = 2.0
            level_fit = float(match.components_json.get("level_fit", 0.0)) if match else 0.0
            posted_rank = job.posted_at.timestamp() if job.posted_at is not None else 0.0
            return band_rank, -level_fit, -posted_rank, -job.id
        rows = sorted(rows, key=match_sort_key)
        rows = rows[offset : offset + limit]
    else:
        ordering = (Job.posted_at.desc().nullslast(), Job.id.desc())
        rows = db.execute(match_query.order_by(*ordering).limit(limit).offset(offset)).all()
    items = []
    for job, match in rows:
        is_stale = match is not None and (
            match.profile_hash != profile_hash
            or match.weights_version != weights_version
        )
        required_total, required_matched = (
            _required_skill_counts(match.components_json)
            if match is not None
            else (0, 0)
        )
        items.append(
            MatchSummary(
                job_id=job.id,
                title=job.title,
                company=job.company,
                location=job.location,
                match_pct=match.score if match is not None else None,
                match_band=(
                    match_band(
                        match.score,
                        strong_threshold=settings.match_strong_band_threshold,
                        moderate_threshold=settings.match_moderate_band_threshold,
                    )
                    if match is not None
                    else "computing"
                ),
                reason=(
                    "insufficient_data"
                    if match is not None and match.score is None
                    else "computing"
                    if match is None
                    else None
                ),
                is_stale=is_stale,
                eligibility=(
                    _eligibility(match.components_json)
                    if match is not None
                    else _eligibility_for_job(job, settings)
                ),
                bonus_skills_matched=(
                    _bonus_skills(match.components_json) if match is not None else []
                ),
                required_skills_total=required_total,
                required_skills_matched=required_matched,
                computed_at=match.computed_at if match is not None else None,
            )
        )
    return MatchListResponse(items=items, total=total, limit=limit, offset=offset)


@router.get("/jobs/{job_id}", response_model=JobDetailResponse)
async def get_job_detail(
    job_id: int,
    request: Request,
    db: Session = Depends(get_db),
) -> JobDetailResponse:
    """Return posting details, score components, eligibility, and explanation."""
    profile = _local_profile(db, request)
    settings = get_settings()
    profile_hash = profile_cache_hash_for(db, profile)
    weights_version = effective_weights_version(settings)
    row = db.execute(
        select(Match, Job)
        .join(Job, Job.id == Match.job_id)
        .where(
            Match.profile_id == profile.id,
            Match.job_id == job_id,
        )
    ).first()
    if row is None:
        raise HTTPException(
            status_code=404,
            detail="No current match found; compute matches before requesting a breakdown.",
        )
    match, job = row
    is_stale = (
        match.profile_hash != profile_hash
        or match.weights_version != weights_version
    )
    if is_stale and job.is_tech:
        refreshed = compute_profile_matches(
            db,
            profile,
            settings=settings,
            job_ids={job_id},
            skip_semantic=not profile.is_owner,
        )
        if refreshed:
            persist_match_computations(db, profile.id, refreshed)
            db.refresh(match)
            is_stale = False
    taxonomy_rows = db.scalars(select(SkillsTaxonomy)).all()
    taxonomy = {entry.canonical: entry for entry in taxonomy_rows}
    explanation = await get_or_generate_match_explanation(
        db,
        match,
        taxonomy,
        settings=settings,
    )
    suggestions = improve_match(db, match, settings=settings)
    return JobDetailResponse(
        job_id=job.id,
        title=job.title,
        company=job.company,
        location=job.location,
        url=job.url,
        description=job.description_raw,
        posted_at=job.posted_at,
        remote_type=job.remote_type,
        domain=job.domain,
        seniority=job.seniority,
        min_exp=job.min_exp,
        match_pct=match.score,
        match_band=match_band(
            match.score,
            strong_threshold=settings.match_strong_band_threshold,
            moderate_threshold=settings.match_moderate_band_threshold,
        ),
        reason="insufficient_data" if match.score is None else None,
        is_stale=is_stale,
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


@router.get("/jobs/{job_id}/match", response_model=MatchBreakdownResponse)
async def get_job_match(
    job_id: int,
    request: Request,
    db: Session = Depends(get_db),
) -> MatchBreakdownResponse:
    """Retain the original match-breakdown endpoint."""
    detail = await get_job_detail(job_id, request, db)
    return MatchBreakdownResponse(
        job_id=detail.job_id,
        title=detail.title,
        company=detail.company,
        location=detail.location,
        url=detail.url,
        match_pct=detail.match_pct,
        match_band=detail.match_band,
        reason=detail.reason,
        is_stale=detail.is_stale,
        weights_version=detail.weights_version,
        profile_hash=detail.profile_hash,
        computed_at=detail.computed_at,
        components=detail.components,
        eligibility=detail.eligibility,
        bonus_skills_matched=detail.bonus_skills_matched,
        explanation=detail.explanation,
        explanation_source=detail.explanation_source,
        improvement_suggestions=detail.improvement_suggestions,
    )
