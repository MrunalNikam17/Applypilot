"""Create a separate frozen test sample of new unlabeled TECH jobs."""

from __future__ import annotations

import random
import sys
from pathlib import Path

from sqlalchemy import select

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.db.models import FrozenTestLabel, Job, Label, Match, Profile  # noqa: E402
from app.db.session import get_session_factory  # noqa: E402
from app.matching.filters import classify_job_location  # noqa: E402
from app.profile.routes import DEFAULT_PROFILE_USER_ID  # noqa: E402

SAMPLE_SIZE = 40
SEED = 42035
ENTRY_LEVEL = {"intern", "new_grad"}


def select_frozen_jobs(
    candidates: list[tuple[int, str, str]],
    *,
    count: int = SAMPLE_SIZE,
    seed: int = SEED,
) -> list[int]:
    """Choose a reproducible sample with India and entry-level quotas."""
    if count < 2:
        raise ValueError("Frozen sample size must be at least two.")
    if len(candidates) < count:
        raise ValueError(f"Need {count} eligible unlabeled TECH jobs; found {len(candidates)}.")
    rng = random.Random(seed)
    india = [job_id for job_id, bucket, _ in candidates if bucket == "india"]
    entry = [job_id for job_id, _, seniority in candidates if seniority in ENTRY_LEVEL]
    quota = count // 2
    if len(india) < quota or len(entry) < quota:
        raise ValueError(
            f"Need at least {quota} India and {quota} entry-level candidates; "
            f"found {len(india)} and {len(entry)}."
        )
    selected = set(rng.sample(india, quota))
    selected.update(rng.sample(entry, quota))
    remaining = [job_id for job_id, _, _ in candidates if job_id not in selected]
    selected.update(rng.sample(remaining, count - len(selected)))
    if len(selected) != count:
        raise RuntimeError("Frozen sampler did not produce the requested unique sample size.")
    return sorted(selected)


def main() -> None:
    with get_session_factory()() as db:
        profile = db.scalar(select(Profile).where(Profile.user_id == DEFAULT_PROFILE_USER_ID))
        if profile is None:
            raise RuntimeError("The default profile is not seeded.")
        existing = db.scalar(
            select(FrozenTestLabel.id).where(FrozenTestLabel.profile_id == profile.id).limit(1)
        )
        if existing is not None:
            raise RuntimeError(
                "A frozen sample already exists for this profile; refusing to resample it."
            )
        rows = db.execute(
            select(Job.id, Job.location, Job.remote_type, Job.seniority)
            .join(Match, (Match.job_id == Job.id) & (Match.profile_id == profile.id))
            .where(
                Job.is_tech.is_(True),
                ~select(Label.id)
                .where(Label.profile_id == profile.id, Label.job_id == Job.id)
                .exists(),
            )
            .order_by(Job.id)
        ).all()
        candidates = [
            (
                int(job_id),
                classify_job_location(location, remote_type),
                seniority,
            )
            for job_id, location, remote_type, seniority in rows
        ]
        job_ids = select_frozen_jobs(candidates)
        db.add_all(
            FrozenTestLabel(profile_id=profile.id, job_id=job_id)
            for job_id in job_ids
        )
        db.commit()
        india_count = sum(
            1 for job_id, bucket, _ in candidates if job_id in job_ids and bucket == "india"
        )
        entry_count = sum(
            1 for job_id, _, level in candidates if job_id in job_ids and level in ENTRY_LEVEL
        )
        print(
            f"Frozen {len(job_ids)} new unlabeled TECH jobs in frozen_test_labels "
            f"(India={india_count}, entry-level={entry_count})."
        )
        print("Label them with: python scripts/label_tool.py --frozen")


if __name__ == "__main__":
    main()
