"""GET, PUT, resume upload, sample, and reset endpoints for visitor/owner profiles."""

from datetime import UTC, datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import Profile
from app.db.session import get_db
from app.extraction.llm_client import LLMClient
from app.extraction.taxonomy import get_skill_normalizer
from app.matching.recompute import (
    get_background_engine,
    run_profile_match_recompute,
    schedule_match_recompute,
)
from app.profile.parser import (
    MAX_RESUME_PDF_BYTES,
    ProfileParseError,
    ProfileParser,
    ResumeParseError,
    ResumeTooLargeError,
    extract_pdf_text,
)
from app.profile.schema import ProfileSchema
from app.profile.visitor import (
    DEFAULT_PROFILE_USER_ID,
    DEMO_SAMPLE_PROFILE_DATA,
    get_or_create_profile,
    reset_visitor_profile,
    sync_profile_skills,
)

__all__ = ["DEFAULT_PROFILE_USER_ID", "router"]

router = APIRouter(prefix="/profile", tags=["profile"])


class SkillTaxonomyResponse(BaseModel):
    """Canonical skill list and alias map for autocomplete and custom-skill hints."""

    skills: list[str]
    aliases: dict[str, str]


@router.get("/taxonomy", response_model=SkillTaxonomyResponse)
def get_profile_taxonomy() -> SkillTaxonomyResponse:
    """Return canonical taxonomy skills and aliases for UI autocomplete."""
    normalizer = get_skill_normalizer()
    return SkillTaxonomyResponse(
        skills=normalizer.canonical_names(),
        aliases=normalizer.alias_lookup(),
    )


async def _read_bounded_pdf_body(request: Request) -> bytes:
    """Read an uploaded PDF without buffering beyond the supported size."""
    content_length = request.headers.get("content-length")
    if content_length and content_length.isdigit() and int(content_length) > MAX_RESUME_PDF_BYTES:
        raise HTTPException(status_code=413, detail="The PDF exceeds the 5 MB size limit.")

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_RESUME_PDF_BYTES:
            raise HTTPException(status_code=413, detail="The PDF exceeds the 5 MB size limit.")
        body.extend(chunk)
    return bytes(body)


def _save_and_recompute(
    db: Session,
    background_tasks: BackgroundTasks,
    profile: Profile,
    profile_data: ProfileSchema,
    raw_resume_text: str,
) -> ProfileSchema:
    profile.raw_resume_text = raw_resume_text
    profile.parsed_json = profile_data.model_dump(mode="json")
    profile.last_active_at = datetime.now(UTC)
    db.flush()
    sync_profile_skills(db, profile, profile_data)
    db.flush()
    run_id = schedule_match_recompute(db, profile.id)
    background_tasks.add_task(
        run_profile_match_recompute,
        profile.id,
        get_background_engine(db),
        run_id,
    )
    return profile_data


@router.get("", response_model=ProfileSchema)
def get_profile(request: Request, db: Session = Depends(get_db)) -> ProfileSchema:
    """Return the caller's profile, creating an empty visitor profile on first use."""
    profile = get_or_create_profile(
        db,
        request,
        create_visitor=True,
        settings=get_settings(),
    )
    db.commit()
    return ProfileSchema.model_validate(profile.parsed_json)


@router.post("/resume", response_model=ProfileSchema)
async def upload_profile_resume(
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    use_llm: bool = Query(default=False),
) -> ProfileSchema:
    """Parse and save a text-based PDF resume for later editing."""
    return await put_profile(request, background_tasks, db, use_llm)


@router.post("/sample", response_model=ProfileSchema)
def load_sample_profile(
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> ProfileSchema:
    """Copy the fictitious demo profile into the caller's profile and recompute matches."""
    profile = get_or_create_profile(
        db,
        request,
        create_visitor=True,
        settings=get_settings(),
    )
    sample = ProfileSchema.model_validate(DEMO_SAMPLE_PROFILE_DATA)
    return _save_and_recompute(db, background_tasks, profile, sample, "")


@router.post("/reset", response_model=ProfileSchema)
def reset_profile(
    request: Request,
    db: Session = Depends(get_db),
) -> ProfileSchema:
    """Reset the caller's profile to empty and clear its matches."""
    profile = get_or_create_profile(
        db,
        request,
        create_visitor=True,
        settings=get_settings(),
    )
    return reset_visitor_profile(db, profile)


@router.put("", response_model=ProfileSchema)
async def put_profile(
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    use_llm: bool = Query(default=False),
) -> ProfileSchema:
    """Replace the caller's profile from JSON, or extract it from an application/pdf body."""
    settings = get_settings()
    if use_llm and settings.public_demo and not settings.public_llm_enabled:
        raise HTTPException(
            status_code=403,
            detail="LLM profile extraction is disabled on this public demo.",
        )
    content_type = request.headers.get("content-type", "").split(";", maxsplit=1)[0].strip()
    raw_resume_text = ""

    if content_type == "application/json":
        try:
            profile_data = ProfileSchema.model_validate_json(await request.body())
        except ValidationError as exc:
            errors = [{"loc": error["loc"], "msg": error["msg"]} for error in exc.errors()]
            raise HTTPException(status_code=422, detail=errors) from exc
    elif content_type == "application/pdf":
        pdf_bytes = await _read_bounded_pdf_body(request)
        try:
            raw_resume_text = extract_pdf_text(pdf_bytes)
            llm_client = LLMClient() if use_llm else None
            if use_llm and llm_client is not None and not llm_client.is_configured:
                raise HTTPException(
                    status_code=503,
                    detail="Optional LLM profile extraction is not configured.",
                )
            profile_data = await ProfileParser(llm_client=llm_client).parse_text(
                raw_resume_text,
                use_llm=use_llm,
            )
        except ResumeTooLargeError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except ResumeParseError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ProfileParseError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
    else:
        raise HTTPException(
            status_code=415,
            detail="Use application/json or application/pdf for profile updates.",
        )

    profile = get_or_create_profile(
        db,
        request,
        create_visitor=True,
        create_owner=True,
        settings=settings,
    )
    return _save_and_recompute(db, background_tasks, profile, profile_data, raw_resume_text)
