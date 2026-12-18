"""Anonymous visitor profile resolution, IP caps, sample loading, and TTL cleanup."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, Request
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import (
    Application,
    Match,
    MatchRecomputeStatus,
    Profile,
    ProfileProjectEmbedding,
    ProfileSkill,
)
from app.profile.schema import ProfileSchema

DEFAULT_PROFILE_USER_ID = "phase2a-profile-seed"
PROFILE_ID_HEADER = "X-Profile-Id"

DEMO_SAMPLE_PROFILE_DATA: dict[str, object] = {
    "education": [],
    "experience": [],
    "projects": [
        {
            "id": "project-analytics",
            "name": "Community Insights Dashboard",
            "description": "Built a small analytics dashboard for public community datasets.",
            "tech_stack": ["Python", "SQL"],
            "metrics": [],
        }
    ],
    "skills": [
        {
            "canonical": "Python",
            "source_terms": ["Python 3"],
            "evidence_refs": ["Community Insights Dashboard"],
            "is_custom": False,
        },
        {
            "canonical": "SQL",
            "source_terms": [],
            "evidence_refs": ["Community Insights Dashboard"],
            "is_custom": False,
        },
    ],
    "sections": {},
}


def extract_client_ip(request: Request) -> str:
    """Extract caller IP, preferring X-Forwarded-For first hop when present."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        first_hop = forwarded.split(",", maxsplit=1)[0].strip()
        if first_hop:
            return first_hop[:64]
    if request.client and request.client.host:
        return request.client.host[:64]
    return "unknown"


def resolve_profile_user_id(
    request: Request,
    *,
    settings: Settings | None = None,
) -> tuple[str, bool]:
    """Return (user_id, is_visitor_header) or raise 400 for malformed/missing public IDs."""
    config = settings or get_settings()
    raw_header = request.headers.get(PROFILE_ID_HEADER)
    if raw_header is None or not raw_header.strip():
        if config.public_demo:
            raise HTTPException(
                status_code=400,
                detail="X-Profile-Id header with a valid UUID is required.",
            )
        return DEFAULT_PROFILE_USER_ID, False

    candidate = raw_header.strip()
    try:
        parsed = uuid.UUID(candidate)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail="Invalid X-Profile-Id header; expected a valid UUID.",
        ) from exc
    return str(parsed), True


def get_or_create_profile(
    db: Session,
    request: Request,
    *,
    create_visitor: bool = True,
    create_owner: bool = False,
    settings: Settings | None = None,
) -> Profile:
    """Fetch the caller's profile, creating an empty visitor profile on first use."""
    config = settings or get_settings()
    user_id, is_visitor = resolve_profile_user_id(request, settings=config)
    profile = db.scalar(select(Profile).where(Profile.user_id == user_id))
    now = datetime.now(UTC)
    if profile is not None:
        last_active = profile.last_active_at
        if last_active is None or (
            (last_active.replace(tzinfo=UTC) if last_active.tzinfo is None else last_active)
            < now - timedelta(seconds=60)
        ):
            profile.last_active_at = now
            db.flush()
        return profile

    if not is_visitor:
        if not create_owner:
            raise HTTPException(status_code=404, detail="Profile not found.")
        empty_owner = ProfileSchema()
        profile = Profile(
            user_id=user_id,
            raw_resume_text="",
            parsed_json=empty_owner.model_dump(mode="json"),
            is_owner=True,
            created_ip=None,
            last_active_at=now,
        )
        db.add(profile)
        db.commit()
        db.refresh(profile)
        return profile

    if not create_visitor:
        raise HTTPException(status_code=404, detail="Profile not found.")

    client_ip = extract_client_ip(request)
    since = now - timedelta(hours=24)
    recent_count = int(
        db.scalar(
            select(func.count(Profile.id)).where(
                Profile.is_owner.is_(False),
                Profile.created_ip == client_ip,
                Profile.created_at >= since,
            )
        )
        or 0
    )
    if recent_count >= config.max_profiles_per_ip_per_day:
        raise HTTPException(
            status_code=429,
            detail="Too many profiles created from this IP today. Try again tomorrow.",
        )

    empty_schema = ProfileSchema()
    profile = Profile(
        user_id=user_id,
        raw_resume_text="",
        parsed_json=empty_schema.model_dump(mode="json"),
        is_owner=False,
        created_ip=client_ip,
        last_active_at=now,
    )
    db.add(profile)
    db.commit()
    db.refresh(profile)
    return profile


def sync_profile_skills(db: Session, profile: Profile, profile_data: ProfileSchema) -> None:
    """Replace ProfileSkill rows for `profile` from validated `profile_data`."""
    db.execute(delete(ProfileSkill).where(ProfileSkill.profile_id == profile.id))
    for skill in {item.canonical: item for item in profile_data.skills}.values():
        db.add(
            ProfileSkill(
                profile_id=profile.id,
                skill_canonical=skill.canonical,
                level="unassessed",
                evidence_refs=skill.evidence_refs,
            )
        )


def reset_visitor_profile(db: Session, profile: Profile) -> ProfileSchema:
    """Clear skills, resume text, matches, and recompute status for a profile."""
    empty_schema = ProfileSchema()
    profile.raw_resume_text = ""
    profile.parsed_json = empty_schema.model_dump(mode="json")
    profile.last_active_at = datetime.now(UTC)
    db.execute(delete(ProfileSkill).where(ProfileSkill.profile_id == profile.id))
    db.execute(delete(Match).where(Match.profile_id == profile.id))
    status = db.get(MatchRecomputeStatus, profile.id)
    if status is not None:
        status.state = "idle"
        status.processed = 0
        status.total = 0
    db.commit()
    return empty_schema


def cleanup_inactive_visitor_profiles(
    db: Session,
    *,
    ttl_days: int | None = None,
    now: datetime | None = None,
) -> int:
    """Delete non-owner visitor profiles inactive for at least `ttl_days` days."""
    days = ttl_days if ttl_days is not None else get_settings().visitor_profile_ttl_days
    reference_now = now or datetime.now(UTC)
    cutoff = reference_now - timedelta(days=days)
    stale_ids = list(
        db.scalars(
            select(Profile.id).where(
                Profile.is_owner.is_(False),
                Profile.last_active_at < cutoff,
            )
        ).all()
    )
    if not stale_ids:
        return 0
    for model in (
        Application,
        Match,
        MatchRecomputeStatus,
        ProfileProjectEmbedding,
        ProfileSkill,
    ):
        db.execute(delete(model).where(model.profile_id.in_(stale_ids)))
    db.execute(delete(Profile).where(Profile.id.in_(stale_ids)))
    db.commit()
    return len(stale_ids)
