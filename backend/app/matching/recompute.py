"""Background match recomputation and its persistent progress state."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from threading import Lock

from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.db.models import Job, Match, MatchRecomputeStatus, Profile
from app.matching.scoring import (
    compute_profile_matches,
    effective_weights_version,
    job_content_hashes,
    persist_match_computations,
    profile_cache_hash_for,
)

logger = logging.getLogger(__name__)
_run_lock = Lock()


def get_background_engine(db: Session) -> Engine:
    """Return the engine needed by a task that outlives its request session."""
    bind = db.get_bind()
    if not isinstance(bind, Engine):
        raise RuntimeError("Background match recomputation requires an engine-bound session.")
    return bind


def schedule_match_recompute(db: Session, profile_id: int) -> int:
    """Persist a new running status for `profile_id` and return its generation token."""
    total = int(
        db.scalar(select(func.count(Job.id)).where(Job.is_tech.is_(True))) or 0
    )
    status = db.get(MatchRecomputeStatus, profile_id)
    if status is None:
        status = MatchRecomputeStatus(
            profile_id=profile_id,
            run_id=0,
            state="idle",
            processed=0,
            total=0,
        )
        db.add(status)
        db.flush()
    status.run_id += 1
    status.state = "running"
    status.processed = 0
    status.total = total
    status.started_at = datetime.now(UTC)
    db.commit()
    return status.run_id


def _update_status(
    bind: Engine,
    profile_id: int,
    run_id: int,
    *,
    state: str | None = None,
    processed: int | None = None,
    total: int | None = None,
) -> bool:
    factory = sessionmaker(bind=bind, autoflush=False, expire_on_commit=False)
    with factory() as db:
        status = db.get(MatchRecomputeStatus, profile_id)
        if status is None or status.run_id != run_id:
            return False
        if state is not None:
            status.state = state
        if processed is not None:
            status.processed = processed
        if total is not None:
            status.total = total
        db.commit()
        return True


def _is_current_run(db: Session, profile_id: int, run_id: int) -> bool:
    result = db.execute(
        select(MatchRecomputeStatus.run_id, MatchRecomputeStatus.state).where(
            MatchRecomputeStatus.profile_id == profile_id
        )
    ).one_or_none()
    return result is not None and result.run_id == run_id and result.state == "running"


def run_profile_match_recompute(
    profile_id: int,
    bind: Engine,
    run_id: int,
) -> None:
    """Compute only changed job/profile pairs and publish the new set atomically."""
    with _run_lock:
        factory = sessionmaker(bind=bind, autoflush=False, expire_on_commit=False)
        try:
            with factory() as db:
                if not _is_current_run(db, profile_id, run_id):
                    return
                profile = db.get(Profile, profile_id)
                if profile is None:
                    _update_status(bind, profile_id, run_id, state="failed")
                    return
                settings = get_settings()
                jobs = db.scalars(
                    select(Job).where(Job.is_tech.is_(True)).order_by(Job.id)
                ).all()
                total = len(jobs)
                input_hashes = job_content_hashes(db, jobs)
                current_profile_hash = profile_cache_hash_for(db, profile)
                weights_version = effective_weights_version(settings)
                existing_matches = {
                    row.job_id: row
                    for row in db.scalars(
                        select(Match).where(Match.profile_id == profile_id)
                    ).all()
                }
                cached_job_ids = {
                    job.id
                    for job in jobs
                    if (
                        (row := existing_matches.get(job.id)) is not None
                        and row.profile_hash == current_profile_hash
                        and row.weights_version == weights_version
                        and row.components_json.get("job_content_hash")
                        == input_hashes[job.id]
                    )
                }
                pending_job_ids = {
                    job.id for job in jobs if job.id not in cached_job_ids
                }
                processed_before_compute = len(cached_job_ids)
                _update_status(
                    bind,
                    profile_id,
                    run_id,
                    processed=processed_before_compute,
                    total=total,
                )
                if not pending_job_ids:
                    _update_status(
                        bind,
                        profile_id,
                        run_id,
                        state="done",
                        processed=total,
                        total=total,
                    )
                    return

                if not profile.is_owner:
                    computations = compute_profile_matches(
                        db,
                        profile,
                        settings=settings,
                        job_ids=pending_job_ids,
                        skip_semantic=True,
                    )
                else:
                    computations = compute_profile_matches(
                        db,
                        profile,
                        settings=settings,
                        job_ids=pending_job_ids,
                    )
                if not _is_current_run(db, profile_id, run_id):
                    db.rollback()
                    return
                db.refresh(profile)
                if profile_cache_hash_for(db, profile) != current_profile_hash:
                    db.rollback()
                    return
                if len(computations) != len(pending_job_ids):
                    raise RuntimeError("Match recomputation returned an incomplete job set.")

                progress_callback = None
                if bind.dialect.name != "sqlite":
                    def progress_callback(count: int) -> None:
                        _update_status(
                            bind,
                            profile_id,
                            run_id,
                            processed=processed_before_compute + count,
                            total=total,
                        )
                persist_match_computations(
                    db,
                    profile_id,
                    computations,
                    commit=False,
                    progress_callback=progress_callback,
                )
                if not _is_current_run(db, profile_id, run_id):
                    db.rollback()
                    return
                db.commit()
                _update_status(
                    bind,
                    profile_id,
                    run_id,
                    state="done",
                    processed=total,
                    total=total,
                )
        except Exception:
            logger.exception(
                "Background match recomputation failed for profile_id=%d run_id=%d",
                profile_id,
                run_id,
            )
            _update_status(bind, profile_id, run_id, state="failed")
