"""Print data quality metrics for ingested jobs and extracted skills."""

from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import distinct, func, select
from sqlalchemy.orm import Session

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.db.models import IngestionRun, Job, JobSkill, Label, Profile  # noqa: E402
from app.db.session import get_session_factory  # noqa: E402
from app.matching.filters import classify_job_location, target_domains  # noqa: E402
from app.profile.routes import DEFAULT_PROFILE_USER_ID  # noqa: E402


def build_quality_report(db: Session) -> dict[str, object]:
    """Compute data quality metrics directly from database tables."""
    total_jobs = db.scalar(select(func.count(Job.id))) or 0
    tech_jobs = db.scalar(select(func.count(Job.id)).where(Job.is_tech.is_(True))) or 0
    non_tech_jobs = total_jobs - tech_jobs
    domains = target_domains()
    target_tech_jobs = (
        db.scalar(
            select(func.count(Job.id)).where(
                Job.is_tech.is_(True),
                Job.domain.in_(domains),
            )
        )
        if domains
        else tech_jobs
    ) or 0

    profile = db.scalar(
        select(Profile).where(Profile.user_id == DEFAULT_PROFILE_USER_ID)
    )
    labeled_outside_target_domains = 0
    if profile is not None and domains:
        labeled_outside_target_domains = (
            db.scalar(
                select(func.count(Label.id))
                .join(Job, Job.id == Label.job_id)
                .where(
                    Label.profile_id == profile.id,
                    Job.is_tech.is_(True),
                    ~Job.domain.in_(domains),
                )
            )
            or 0
        )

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

    top_skills = db.execute(
        select(JobSkill.skill_canonical, func.count(distinct(JobSkill.job_id)).label("cnt"))
        .group_by(JobSkill.skill_canonical)
        .order_by(func.count(distinct(JobSkill.job_id)).desc(), JobSkill.skill_canonical)
        .limit(20)
    ).all()

    india_location = (
        Job.location.ilike("%india%")
        | Job.location.ilike("%bengaluru%")
        | Job.location.ilike("%bangalore%")
        | Job.location.ilike("%hyderabad%")
        | Job.location.ilike("%pune%")
        | Job.location.ilike("%mumbai%")
        | Job.location.ilike("%delhi%")
        | Job.location.ilike("%gurgaon%")
        | Job.location.ilike("%gurugram%")
        | Job.location.ilike("%noida%")
        | Job.location.ilike("%chennai%")
    )
    india_jobs = db.scalar(select(func.count(Job.id)).where(india_location)) or 0
    remote_jobs = (
        db.scalar(select(func.count(Job.id)).where(Job.remote_type == "remote")) or 0
    )
    tech_india_jobs = (
        db.scalar(select(func.count(Job.id)).where(Job.is_tech.is_(True), india_location)) or 0
    )
    tech_remote_jobs = (
        db.scalar(
            select(func.count(Job.id)).where(
                Job.is_tech.is_(True),
                ~india_location,
                Job.remote_type == "remote",
            )
        )
        or 0
    )
    tech_global_only_jobs = (
        db.scalar(
            select(func.count(Job.id)).where(
                Job.is_tech.is_(True),
                ~india_location,
                Job.remote_type != "remote",
            )
        )
        or 0
    )
    remote_type_dist = dict(
        db.execute(
            select(Job.remote_type, func.count(Job.id))
            .group_by(Job.remote_type)
            .order_by(Job.remote_type)
        ).all()
    )
    tech_location_bucket_dist: dict[str, int] = {}
    for location, remote_type, count in db.execute(
        select(Job.location, Job.remote_type, func.count(Job.id))
        .where(Job.is_tech.is_(True))
        .group_by(Job.location, Job.remote_type)
    ).all():
        bucket = classify_job_location(location, remote_type)
        tech_location_bucket_dist[bucket] = tech_location_bucket_dist.get(bucket, 0) + count
    tech_seniority_dist = dict(
        db.execute(
            select(Job.seniority, func.count(Job.id))
            .where(Job.is_tech.is_(True))
            .group_by(Job.seniority)
            .order_by(Job.seniority)
        ).all()
    )
    domain_dist = dict(
        db.execute(
            select(Job.domain, func.count(Job.id))
            .group_by(Job.domain)
            .order_by(Job.domain)
        ).all()
    )

    fetched_sum = db.scalar(select(func.coalesce(func.sum(IngestionRun.fetched_count), 0))) or 0
    dup_sum = db.scalar(select(func.coalesce(func.sum(IngestionRun.duplicate_count), 0))) or 0
    skipped_limit_sum = (
        db.scalar(select(func.coalesce(func.sum(IngestionRun.skipped_limit), 0))) or 0
    )
    skipped_duplicate_sum = (
        db.scalar(select(func.coalesce(func.sum(IngestionRun.skipped_duplicate), 0))) or 0
    )
    skipped_by_source = {
        str(source): {
            "limit": int(limit_count),
            "duplicate": int(duplicate_count),
        }
        for source, limit_count, duplicate_count in db.execute(
            select(
                IngestionRun.source,
                func.sum(IngestionRun.skipped_limit),
                func.sum(IngestionRun.skipped_duplicate),
            ).group_by(IngestionRun.source).order_by(IngestionRun.source)
        ).all()
    }
    duplicate_rate = (dup_sum / fetched_sum * 100.0) if fetched_sum > 0 else 0.0

    pct = lambda n: (n / total_jobs * 100.0) if total_jobs > 0 else 0.0  # noqa: E731

    return {
        "total_jobs": total_jobs,
        "tech_jobs": tech_jobs,
        "non_tech_jobs": non_tech_jobs,
        "pct_tech_jobs": pct(tech_jobs),
        "pct_non_tech_jobs": pct(non_tech_jobs),
        "jobs_per_source": jobs_per_source,
        "pct_with_skills": pct(jobs_with_any_skills),
        "pct_with_rule_skills": pct(jobs_with_rule_skills),
        "pct_with_llm_skills": pct(jobs_with_llm_skills),
        "pct_with_exp_range": pct(jobs_with_exp),
        "role_type_distribution": role_dist,
        "seniority_distribution": seniority_dist,
        "tech_seniority_distribution": tech_seniority_dist,
        "domain_distribution": domain_dist,
        "india_jobs": india_jobs,
        "remote_jobs": remote_jobs,
        "tech_india_jobs": tech_india_jobs,
        "tech_remote_jobs": tech_remote_jobs,
        "tech_outside_india_onsite_jobs": tech_global_only_jobs,
        "tech_global_only_jobs": tech_global_only_jobs,
        "target_domain_tech_jobs": target_tech_jobs,
        "target_domain_removed_tech_jobs": tech_jobs - target_tech_jobs,
        "labeled_tech_jobs_outside_target_domains": labeled_outside_target_domains,
        "remote_type_distribution": remote_type_dist,
        "tech_location_bucket_distribution": tech_location_bucket_dist,
        "top_skills": [(str(s), int(c)) for s, c in top_skills],
        "duplicate_rate_pct": duplicate_rate,
        "total_fetched_logged": fetched_sum,
        "total_duplicates_logged": dup_sum,
        "total_skipped_limit_logged": skipped_limit_sum,
        "total_skipped_duplicate_logged": skipped_duplicate_sum,
        "skipped_counts_by_source": skipped_by_source,
    }


def main() -> None:
    session_factory = get_session_factory()
    with session_factory() as db:
        report = build_quality_report(db)

    print("\n=== ApplyPilot Data Quality Report ===")
    print(f"Total jobs in DB          : {report['total_jobs']}")
    print(
        f"Tech / non-tech jobs      : {report['tech_jobs']} ({report['pct_tech_jobs']:.1f}%) / "
        f"{report['non_tech_jobs']} ({report['pct_non_tech_jobs']:.1f}%)"
    )
    print(
        f"% with extracted skills   : {report['pct_with_skills']:.1f}% "
        f"(rule: {report['pct_with_rule_skills']:.1f}%, "
        f"llm: {report['pct_with_llm_skills']:.1f}%)"
    )
    print(f"% with experience range   : {report['pct_with_exp_range']:.1f}%")
    print(
        f"Geography summary         : India-tagged={report['india_jobs']}, "
        f"remote_type=='remote'={report['remote_jobs']}"
    )
    print(
        "TECH-only geography       : "
        f"India={report['tech_india_jobs']}, "
        f"Remote outside India={report['tech_remote_jobs']}, "
        f"Outside India onsite={report['tech_outside_india_onsite_jobs']}"
    )
    print(
        "Target-domain filter      : "
        f"kept={report['target_domain_tech_jobs']}, "
        f"removed TECH={report['target_domain_removed_tech_jobs']}, "
        f"labeled TECH outside={report['labeled_tech_jobs_outside_target_domains']}"
    )
    print("remote_type distribution:")
    for remote_type, count in report["remote_type_distribution"].items():  # type: ignore[union-attr]
        print(f"  - {remote_type:12s}: {count}")
    print(
        f"Logged duplicate rate     : {report['duplicate_rate_pct']:.2f}% "
        f"({report['total_duplicates_logged']}/{report['total_fetched_logged']} fetched)"
    )
    print(
        f"Logged skipped counts     : limit={report['total_skipped_limit_logged']}, "
        f"duplicate={report['total_skipped_duplicate_logged']}"
    )
    print("Skipped counts by source:")
    for src, counts in report["skipped_counts_by_source"].items():  # type: ignore[union-attr]
        print(f"  - {src:12s}: limit={counts['limit']}, duplicate={counts['duplicate']}")

    print("\nJobs per source:")
    for src, cnt in report["jobs_per_source"].items():  # type: ignore[union-attr]
        print(f"  - {src:12s}: {cnt}")

    print("\nrole_type distribution:")
    for role, cnt in report["role_type_distribution"].items():  # type: ignore[union-attr]
        print(f"  - {role:12s}: {cnt}")

    print("\nseniority distribution:")
    for sen, cnt in report["seniority_distribution"].items():  # type: ignore[union-attr]
        print(f"  - {sen:12s}: {cnt}")

    print("\nTECH-only seniority distribution:")
    for sen, cnt in report["tech_seniority_distribution"].items():  # type: ignore[union-attr]
        print(f"  - {sen:12s}: {cnt}")

    print("\ndomain distribution:")
    for dom, cnt in report["domain_distribution"].items():  # type: ignore[union-attr]
        print(f"  - {dom:12s}: {cnt}")

    print("\nTop 20 skills by job frequency:")
    for rank, (skill, cnt) in enumerate(report["top_skills"], start=1):  # type: ignore[arg-type]
        print(f"  {rank:2d}. {skill:26s}: {cnt}")


if __name__ == "__main__":
    main()
