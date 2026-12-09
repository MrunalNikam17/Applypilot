"""Print data quality metrics for ingested jobs and extracted skills."""

from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import distinct, func, select
from sqlalchemy.orm import Session

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.db.models import IngestionRun, Job, JobSkill  # noqa: E402
from app.db.session import get_session_factory  # noqa: E402


def build_quality_report(db: Session) -> dict[str, object]:
    """Compute data quality metrics directly from database tables."""
    total_jobs = db.scalar(select(func.count(Job.id))) or 0

    jobs_per_source = dict(
        db.execute(
            select(Job.source, func.count(Job.id)).group_by(Job.source).order_by(Job.source)
        ).all()
    )

    jobs_with_any_skills = (
        db.scalar(select(func.count(distinct(JobSkill.job_id)))) or 0
    )
    jobs_with_rule_skills = (
        db.scalar(
            select(func.count(distinct(JobSkill.job_id))).where(JobSkill.source == "rule")
        )
        or 0
    )
    jobs_with_llm_skills = (
        db.scalar(
            select(func.count(distinct(JobSkill.job_id))).where(JobSkill.source == "llm")
        )
        or 0
    )
    jobs_with_exp = (
        db.scalar(
            select(func.count(Job.id)).where(
                (Job.min_exp.is_not(None)) | (Job.max_exp.is_not(None))
            )
        )
        or 0
    )

    role_dist = dict(
        db.execute(
            select(Job.role_type, func.count(Job.id))
            .group_by(Job.role_type)
            .order_by(Job.role_type)
        ).all()
    )
    seniority_dist = dict(
        db.execute(
            select(Job.seniority, func.count(Job.id))
            .group_by(Job.seniority)
            .order_by(Job.seniority)
        ).all()
    )

    fetched_sum = db.scalar(select(func.coalesce(func.sum(IngestionRun.fetched_count), 0))) or 0
    dup_sum = db.scalar(select(func.coalesce(func.sum(IngestionRun.duplicate_count), 0))) or 0
    duplicate_rate = (dup_sum / fetched_sum * 100.0) if fetched_sum > 0 else 0.0

    pct = lambda n: (n / total_jobs * 100.0) if total_jobs > 0 else 0.0  # noqa: E731

    return {
        "total_jobs": total_jobs,
        "jobs_per_source": jobs_per_source,
        "pct_with_skills": pct(jobs_with_any_skills),
        "pct_with_rule_skills": pct(jobs_with_rule_skills),
        "pct_with_llm_skills": pct(jobs_with_llm_skills),
        "pct_with_exp_range": pct(jobs_with_exp),
        "role_type_distribution": role_dist,
        "seniority_distribution": seniority_dist,
        "duplicate_rate_pct": duplicate_rate,
        "total_fetched_logged": fetched_sum,
        "total_duplicates_logged": dup_sum,
    }


def main() -> None:
    session_factory = get_session_factory()
    with session_factory() as db:
        report = build_quality_report(db)

    print("\n=== ApplyPilot Data Quality Report ===")
    print(f"Total jobs in DB          : {report['total_jobs']}")
    print(
        f"% with extracted skills   : {report['pct_with_skills']:.1f}% "
        f"(rule: {report['pct_with_rule_skills']:.1f}%, "
        f"llm: {report['pct_with_llm_skills']:.1f}%)"
    )
    print(f"% with experience range   : {report['pct_with_exp_range']:.1f}%")
    print(
        f"Logged duplicate rate     : {report['duplicate_rate_pct']:.2f}% "
        f"({report['total_duplicates_logged']}/{report['total_fetched_logged']} fetched)"
    )

    print("\nJobs per source:")
    for src, cnt in report["jobs_per_source"].items():  # type: ignore[union-attr]
        print(f"  - {src:12s}: {cnt}")

    print("\nrole_type distribution:")
    for role, cnt in report["role_type_distribution"].items():  # type: ignore[union-attr]
        print(f"  - {role:12s}: {cnt}")

    print("\nseniority distribution:")
    for sen, cnt in report["seniority_distribution"].items():  # type: ignore[union-attr]
        print(f"  - {sen:12s}: {cnt}")


if __name__ == "__main__":
    main()
