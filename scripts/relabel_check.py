"""Blindly collect a separate second relevance label for 15–20 saved jobs."""

from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.db.models import Job, Label, LabelRecheck, Profile  # noqa: E402
from app.db.session import get_session_factory  # noqa: E402
from app.eval.label_quality import label_agreement  # noqa: E402
from app.profile.routes import DEFAULT_PROFILE_USER_ID  # noqa: E402


def _report(db: Session, profile_id: int) -> None:
    pairs = db.execute(
        select(Label.relevance, LabelRecheck.relevance)
        .join(
            LabelRecheck,
            (LabelRecheck.profile_id == Label.profile_id)
            & (LabelRecheck.job_id == Label.job_id),
        )
        .where(Label.profile_id == profile_id)
        .order_by(Label.job_id)
    ).all()
    if not pairs:
        print("No completed second-pass labels to compare.")
        return
    agreement, kappa = label_agreement(
        [int(first) for first, _ in pairs],
        [int(second) for _, second in pairs],
    )
    kappa_text = "undefined" if kappa is None else f"{kappa:.3f}"
    print(
        f"Relabel pairs: {len(pairs)}; agreement: {agreement * 100:.1f}%; "
        f"Cohen's kappa: {kappa_text}"
    )


def run(count: int, seed: int) -> None:
    if not 15 <= count <= 20:
        raise ValueError("Relabel sample count must be between 15 and 20.")
    with get_session_factory()() as db:
        profile = db.scalar(
            select(Profile).where(Profile.user_id == DEFAULT_PROFILE_USER_ID)
        )
        if profile is None:
            raise RuntimeError("The default profile is missing.")
        completed = set(
            db.scalars(
                select(LabelRecheck.job_id).where(LabelRecheck.profile_id == profile.id)
            ).all()
        )
        candidates = db.scalars(
            select(Job)
            .join(Label, Label.job_id == Job.id)
            .where(Label.profile_id == profile.id)
            .order_by(Job.id)
        ).all()
        pending = [job for job in candidates if job.id not in completed]
        random.Random(seed).shuffle(pending)
        sample = pending[:count]

        for index, job in enumerate(sample, start=1):
            print(f"\nBlind relabel {index}/{len(sample)}: {job.title}")
            print(f"Company: {job.company}")
            print(f"Location: {job.location or 'Unknown'}; remote_type: {job.remote_type}")
            print(
                f"Experience: min_exp={job.min_exp}, max_exp={job.max_exp}; "
                f"seniority={job.seniority}"
            )
            while True:
                choice = input("Second relevance (0/1/2, q to stop): ").strip().casefold()
                if choice == "q":
                    _report(db, profile.id)
                    return
                if choice not in {"0", "1", "2"}:
                    print("Enter 0, 1, 2, or q.")
                    continue
                db.add(
                    LabelRecheck(
                        profile_id=profile.id,
                        job_id=job.id,
                        relevance=int(choice),
                    )
                )
                db.commit()
                break

        if not sample:
            print("No un-rechecked labeled jobs remain.")
        _report(db, profile.id)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=20, help="Random jobs to relabel (15–20)")
    parser.add_argument("--seed", type=int, default=2026)
    args = parser.parse_args()
    run(args.count, args.seed)


if __name__ == "__main__":
    main()
