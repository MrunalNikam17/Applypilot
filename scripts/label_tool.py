"""Interactively label a stratified sample of current profile-job matches."""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.core.config import get_settings  # noqa: E402
from app.db.models import (  # noqa: E402
    FrozenTestLabel,
    Job,
    JobSkill,
    Label,
    LabelSkip,
    Match,
    Profile,
)
from app.db.session import get_session_factory  # noqa: E402
from app.matching.filters import normalize_location_bucket, target_domains  # noqa: E402
from app.matching.scoring import effective_weights_version, profile_hash_for  # noqa: E402
from app.profile.routes import DEFAULT_PROFILE_USER_ID  # noqa: E402


@dataclass(frozen=True)
class LabelCandidate:
    """Score-ranked sample input; the score is never printed by the CLI."""

    job_id: int
    score: float
    title: str
    company: str
    location: str | None
    remote_type: str
    domain: str
    location_bucket: str
    min_exp: float | None
    max_exp: float | None
    seniority: str
    required_skills: tuple[str, ...]


def _balanced_take(
    candidates: list[LabelCandidate],
    count: int,
    category_counts: dict[str, dict[str, int]],
) -> list[LabelCandidate]:
    remaining = list(candidates)
    selected: list[LabelCandidate] = []
    while remaining and len(selected) < count:
        candidate = min(
            remaining,
            key=lambda item: (
                category_counts["company"].get(item.company, 0),
                category_counts["domain"].get(item.domain, 0),
                category_counts["location"].get(item.location_bucket, 0),
                item.job_id,
            ),
        )
        remaining.remove(candidate)
        selected.append(candidate)
        for category, value in (
            ("company", candidate.company),
            ("domain", candidate.domain),
            ("location", candidate.location_bucket),
        ):
            category_counts[category][value] = category_counts[category].get(value, 0) + 1
    return selected


def stratified_label_sample(
    candidates: list[LabelCandidate],
    count: int,
) -> list[LabelCandidate]:
    """Sample about 60% from score top-30% and balance company/domain/location."""
    if count < 0:
        raise ValueError("Label sample count must be nonnegative.")
    if count == 0 or not candidates:
        return []
    ranked = sorted(candidates, key=lambda item: (-item.score, item.job_id))
    high_boundary = max(1, (len(ranked) * 3 + 9) // 10)
    high_scores = ranked[:high_boundary]
    remaining_scores = ranked[high_boundary:]
    target = min(count, len(ranked))
    high_target = min(len(high_scores), int(round(target * 0.6)))
    low_target = min(len(remaining_scores), target - high_target)
    high_target = min(len(high_scores), target - low_target)

    counts = {
        "company": defaultdict(int),
        "domain": defaultdict(int),
        "location": defaultdict(int),
    }
    selected = _balanced_take(high_scores, high_target, counts)
    selected.extend(_balanced_take(remaining_scores, low_target, counts))
    return selected


def save_label(db: Session, profile_id: int, job_id: int, relevance: int) -> None:
    """Persist one 0/1/2 label, rejecting invalid or duplicate decisions."""
    if relevance not in {0, 1, 2}:
        raise ValueError("Relevance must be 0 (not relevant), 1 (somewhat), or 2 (strong).")
    existing = db.scalar(
        select(Label).where(Label.profile_id == profile_id, Label.job_id == job_id)
    )
    if existing is not None:
        raise ValueError("This job already has a relevance label.")
    db.add(Label(profile_id=profile_id, job_id=job_id, relevance=relevance))
    db.commit()


def save_frozen_label(db: Session, profile_id: int, job_id: int, relevance: int) -> None:
    """Persist a holdout judgment without inserting it into the training labels table."""
    if relevance not in {0, 1, 2}:
        raise ValueError("Relevance must be 0 (not relevant), 1 (somewhat), or 2 (strong).")
    frozen = db.scalar(
        select(FrozenTestLabel).where(
            FrozenTestLabel.profile_id == profile_id,
            FrozenTestLabel.job_id == job_id,
        )
    )
    if frozen is None:
        raise ValueError("This job is not part of the frozen test sample.")
    if frozen.relevance is not None:
        raise ValueError("This frozen job already has a relevance label.")
    if db.scalar(
        select(Label).where(Label.profile_id == profile_id, Label.job_id == job_id)
    ) is not None:
        raise ValueError("A frozen test job cannot also be used as a training label.")
    frozen.relevance = relevance
    frozen.labeled_at = datetime.now(UTC)
    db.commit()


def save_skip(db: Session, profile_id: int, job_id: int) -> None:
    """Persist an explicit skip for resumable no-repeat labeling."""
    existing_label = db.scalar(
        select(Label).where(Label.profile_id == profile_id, Label.job_id == job_id)
    )
    if existing_label is not None:
        raise ValueError("A labeled job cannot also be skipped.")
    existing_skip = db.get(LabelSkip, (profile_id, job_id))
    if existing_skip is None:
        db.add(LabelSkip(profile_id=profile_id, job_id=job_id))
        db.commit()


def undo_label(db: Session, profile_id: int, job_id: int) -> bool:
    """Remove a label created in the current session so the job can be revisited."""
    label = db.scalar(
        select(Label).where(Label.profile_id == profile_id, Label.job_id == job_id)
    )
    if label is None:
        return False
    db.delete(label)
    db.commit()
    return True


def load_label_candidates(db: Session, profile: Profile) -> list[LabelCandidate]:
    """Load current unlabelled/unskipped matches and their required skills."""
    settings = get_settings()
    profile_hash = profile_hash_for(db, profile)
    weights_version = effective_weights_version(settings)
    labeled = set(
        db.scalars(select(Label.job_id).where(Label.profile_id == profile.id)).all()
    )
    skipped = set(
        db.scalars(select(LabelSkip.job_id).where(LabelSkip.profile_id == profile.id)).all()
    )
    rows = db.execute(
        select(Match, Job)
        .join(Job, Job.id == Match.job_id)
        .where(
            Match.profile_id == profile.id,
            Match.profile_hash == profile_hash,
            Match.weights_version == weights_version,
            *(
                [Job.domain.in_(domains)]
                if (domains := target_domains(settings))
                else []
            ),
        )
        .order_by(Match.score.desc(), Job.id)
    ).all()
    eligible = [
        (match, job)
        for match, job in rows
        if match.job_id not in labeled
        and match.job_id not in skipped
    ]
    job_ids = [job.id for _, job in eligible]
    required_by_job: dict[int, set[str]] = {}
    if job_ids:
        for job_id, skill in db.execute(
            select(JobSkill.job_id, JobSkill.skill_canonical)
            .where(JobSkill.job_id.in_(job_ids), JobSkill.required.is_(True))
            .order_by(JobSkill.job_id, JobSkill.skill_canonical)
        ).all():
            required_by_job.setdefault(job_id, set()).add(skill)

    return [
        LabelCandidate(
            job_id=job.id,
            score=match.score,
            title=job.title,
            company=job.company,
            location=job.location,
            remote_type=job.remote_type,
            domain=job.domain,
            location_bucket=normalize_location_bucket(
                str(match.components_json.get("location_bucket", "global"))
            ),
            min_exp=job.min_exp,
            max_exp=job.max_exp,
            seniority=job.seniority,
            required_skills=tuple(sorted(required_by_job.get(job.id, set()))),
        )
        for match, job in eligible
    ]


def _prompt(candidate: LabelCandidate, labeled: int, target: int) -> None:
    location = candidate.location or "Unknown"
    skills = ", ".join(candidate.required_skills[:10]) or "No required skills extracted"
    min_exp = "Unknown" if candidate.min_exp is None else f"{candidate.min_exp:g}"
    max_exp = "Unknown" if candidate.max_exp is None else f"{candidate.max_exp:g}"
    print(f"\nLabeled: {labeled} / {target}")
    print(candidate.title)
    print(f"Company: {candidate.company}")
    print(
        f"Location: {location} ({candidate.location_bucket}); "
        f"remote_type: {candidate.remote_type}"
    )
    print(
        f"Experience: min_exp={min_exp}, max_exp={max_exp}; "
        f"seniority={candidate.seniority}"
    )
    print(f"Key required skills: {skills}")
    print("0 = not relevant | 1 = somewhat | 2 = strong | s = skip | u = undo | q = quit")


def run_label_session(db: Session, profile: Profile, count: int) -> None:
    """Run one resumable interactive labeling session without displaying scores."""
    labeled_count = int(
        db.scalar(select(func.count(Label.id)).where(Label.profile_id == profile.id)) or 0
    )
    if labeled_count >= count:
        print(f"Labeled: {labeled_count} / {count}; target already reached.")
        return
    candidates = load_label_candidates(db, profile)
    sample = stratified_label_sample(candidates, count - labeled_count)
    if not sample:
        print("No unlabeled, unskipped current matches are available.")
        return
    print(f"Labeled: {labeled_count} / {count}")
    print(f"Prepared up to {len(sample)} jobs using the existing stratified sample.")
    queue = deque(sample)
    selected_by_id = {candidate.job_id: candidate for candidate in sample}
    label_history: list[int] = []
    while queue and labeled_count < count:
        candidate = queue.popleft()
        _prompt(candidate, labeled_count, count)
        choice = input("Decision: ").strip().casefold()
        if choice == "q":
            print("Labeling paused; saved decisions will be skipped on resume.")
            return
        if choice == "u":
            if not label_history:
                print("There is no label from this session to undo.")
                queue.appendleft(candidate)
                continue
            previous_job_id = label_history.pop()
            if not undo_label(db, profile.id, previous_job_id):
                raise RuntimeError("The previous label could not be undone.")
            labeled_count -= 1
            queue.appendleft(selected_by_id[previous_job_id])
            queue.appendleft(candidate)
            print(f"Labeled: {labeled_count} / {count}")
            print("Undid the previous label; that job is back in the queue.")
            continue
        if choice == "s":
            save_skip(db, profile.id, candidate.job_id)
            continue
        if choice not in {"0", "1", "2"}:
            print("Enter 0, 1, 2, s, u, or q.")
            queue.appendleft(candidate)
            continue
        save_label(db, profile.id, candidate.job_id, int(choice))
        label_history.append(candidate.job_id)
        labeled_count += 1
        print(f"Labeled: {labeled_count} / {count}")
    print(f"Session complete: Labeled {labeled_count} / {count}.")


def run_frozen_label_session(db: Session, profile: Profile) -> None:
    """Label only the frozen sample, without showing scores or primary labels."""
    rows = db.execute(
        select(FrozenTestLabel, Match, Job)
        .join(
            Match,
            (Match.profile_id == FrozenTestLabel.profile_id)
            & (Match.job_id == FrozenTestLabel.job_id),
        )
        .join(Job, Job.id == FrozenTestLabel.job_id)
        .where(FrozenTestLabel.profile_id == profile.id)
        .order_by(FrozenTestLabel.job_id)
    ).all()
    if len(rows) != 40:
        raise RuntimeError(f"Expected a frozen sample of 40 jobs; found {len(rows)}.")
    labeled_count = sum(frozen.relevance is not None for frozen, _, _ in rows)
    pending = [(frozen, match, job) for frozen, match, job in rows if frozen.relevance is None]
    for _frozen, match, job in pending:
        required = db.scalars(
            select(JobSkill.skill_canonical)
            .where(JobSkill.job_id == job.id, JobSkill.required.is_(True))
            .order_by(JobSkill.skill_canonical)
        ).all()
        candidate = LabelCandidate(
            job_id=job.id,
            score=match.score,
            title=job.title,
            company=job.company,
            location=job.location,
            remote_type=job.remote_type,
            domain=job.domain,
            location_bucket=normalize_location_bucket(
                str(match.components_json.get("location_bucket", "global"))
            ),
            min_exp=job.min_exp,
            max_exp=job.max_exp,
            seniority=job.seniority,
            required_skills=tuple(required),
        )
        while True:
            _prompt(candidate, labeled_count, 40)
            choice = input("Decision (0/1/2, q to pause): ").strip().casefold()
            if choice == "q":
                print("Frozen labeling paused; saved decisions will be skipped on resume.")
                return
            if choice in {"0", "1", "2"}:
                break
            print("Enter 0, 1, 2, or q.")
        save_frozen_label(db, profile.id, job.id, int(choice))
        labeled_count += 1
        print(f"Labeled: {labeled_count} / 40")
    print(f"Frozen-label session complete: Labeled {labeled_count} / 40.")


def main() -> None:
    """Start an interactive relevance labeling session."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--frozen",
        action="store_true",
        help="Label the separate frozen test sample instead of training labels",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=100,
        help="Target total number of saved labels for the profile",
    )
    args = parser.parse_args()
    if args.count < 1:
        parser.error("--count must be positive")

    with get_session_factory()() as db:
        profile = db.scalar(
            select(Profile).where(Profile.user_id == DEFAULT_PROFILE_USER_ID)
        )
        if profile is None:
            raise RuntimeError("The local profile is not seeded.")
        if args.frozen:
            run_frozen_label_session(db, profile)
        else:
            run_label_session(db, profile, args.count)


if __name__ == "__main__":
    main()
