"""Local application-tracker endpoints."""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import Application, Job, Profile
from app.db.session import get_db
from app.profile.visitor import get_or_create_profile

ApplicationStatus = Literal["saved", "applied", "interview", "rejected"]

router = APIRouter(prefix="/applications", tags=["applications"])


class ApplicationCreate(BaseModel):
    job_id: int = Field(gt=0)
    status: ApplicationStatus = "saved"
    notes: str = Field(default="", max_length=10_000)


class ApplicationPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: ApplicationStatus | None = None
    notes: str | None = Field(default=None, max_length=10_000)


class ApplicationItem(BaseModel):
    id: int
    job_id: int
    title: str
    company: str
    url: str
    status: ApplicationStatus
    notes: str
    updated_at: datetime


class ApplicationListResponse(BaseModel):
    items: list[ApplicationItem]


def _profile(db: Session, request: Request) -> Profile:
    profile = get_or_create_profile(
        db,
        request,
        create_visitor=True,
        settings=get_settings(),
    )
    db.commit()
    return profile


def _item(application: Application, job: Job) -> ApplicationItem:
    return ApplicationItem(
        id=application.id,
        job_id=job.id,
        title=job.title,
        company=job.company,
        url=job.url,
        status=application.status,
        notes=application.notes,
        updated_at=application.updated_at,
    )


@router.get("", response_model=ApplicationListResponse)
def get_applications(
    request: Request,
    status: ApplicationStatus | None = Query(default=None),
    db: Session = Depends(get_db),
) -> ApplicationListResponse:
    profile = _profile(db, request)
    query = (
        select(Application, Job)
        .join(Job, Job.id == Application.job_id)
        .where(Application.profile_id == profile.id)
    )
    if status is not None:
        query = query.where(Application.status == status)
    rows = db.execute(query.order_by(Application.updated_at.desc(), Application.id)).all()
    return ApplicationListResponse(items=[_item(application, job) for application, job in rows])


@router.post("", response_model=ApplicationItem, status_code=201)
def save_application(
    request: Request,
    payload: ApplicationCreate,
    db: Session = Depends(get_db),
) -> ApplicationItem:
    profile = _profile(db, request)
    job = db.get(Job, payload.job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    existing = db.scalar(
        select(Application).where(
            Application.profile_id == profile.id,
            Application.job_id == job.id,
        )
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail="This job is already in your tracker.")
    application = Application(
        profile_id=profile.id,
        job_id=job.id,
        status=payload.status,
        notes=payload.notes,
    )
    db.add(application)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="This job is already in your tracker.") from exc
    db.refresh(application)
    return _item(application, job)


@router.patch("/{application_id}", response_model=ApplicationItem)
def update_application(
    application_id: int,
    request: Request,
    payload: ApplicationPatch,
    db: Session = Depends(get_db),
) -> ApplicationItem:
    profile = _profile(db, request)
    application = db.scalar(
        select(Application).where(
            Application.id == application_id,
            Application.profile_id == profile.id,
        )
    )
    if application is None:
        raise HTTPException(status_code=404, detail="Application not found.")
    if not payload.model_fields_set:
        raise HTTPException(status_code=422, detail="Provide status or notes to update.")
    if "status" in payload.model_fields_set and payload.status is not None:
        application.status = payload.status
    if "notes" in payload.model_fields_set and payload.notes is not None:
        application.notes = payload.notes
    db.commit()
    db.refresh(application)
    job = db.get(Job, application.job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Application job not found.")
    return _item(application, job)
