"""Compute and persist IDF rarity weights from TECH job skill frequencies."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy import delete, distinct, func, select
from sqlalchemy.orm import Session

from app.db.models import Job, JobSkill, SkillStats, SkillsTaxonomy


@dataclass(frozen=True)
class SkillIdf:
    """IDF value and its underlying TECH-job document frequencies."""

    skill_canonical: str
    tech_job_count: int
    total_tech_jobs: int
    idf_weight: float


def compute_idf_weights(
    document_frequencies: Mapping[str, int],
    total_tech_jobs: int,
) -> list[SkillIdf]:
    """Compute smoothed natural-log IDF, using every TECH job as the denominator."""
    if total_tech_jobs < 0:
        raise ValueError("Total TECH job count cannot be negative.")

    statistics: list[SkillIdf] = []
    for canonical, document_frequency in sorted(document_frequencies.items()):
        if document_frequency < 0 or document_frequency > total_tech_jobs:
            raise ValueError(f"Invalid document frequency for {canonical}.")
        weight = math.log((total_tech_jobs + 1) / (document_frequency + 1))
        statistics.append(
            SkillIdf(
                skill_canonical=canonical,
                tech_job_count=document_frequency,
                total_tech_jobs=total_tech_jobs,
                idf_weight=weight,
            )
        )
    return statistics


def refresh_skill_stats(db: Session) -> list[SkillIdf]:
    """Recompute and atomically replace stats for every taxonomy skill."""
    total_tech_jobs = (
        db.scalar(select(func.count(Job.id)).where(Job.is_tech.is_(True))) or 0
    )
    frequency_rows = db.execute(
        select(
            JobSkill.skill_canonical,
            func.count(distinct(JobSkill.job_id)),
        )
        .join(Job, Job.id == JobSkill.job_id)
        .where(Job.is_tech.is_(True))
        .group_by(JobSkill.skill_canonical)
    ).all()
    frequencies = {canonical: int(count) for canonical, count in frequency_rows}
    taxonomy_skills = set(db.scalars(select(SkillsTaxonomy.canonical)).all())
    unknown_skills = set(frequencies) - taxonomy_skills
    if unknown_skills:
        names = ", ".join(sorted(unknown_skills))
        raise ValueError(f"TECH job skills missing from taxonomy: {names}")

    statistics = compute_idf_weights(
        {
            canonical: frequencies.get(canonical, 0)
            for canonical in sorted(taxonomy_skills)
        },
        total_tech_jobs,
    )
    db.execute(delete(SkillStats))
    db.add_all(
        [
            SkillStats(
                skill_canonical=item.skill_canonical,
                tech_job_count=item.tech_job_count,
                total_tech_jobs=item.total_tech_jobs,
                idf_weight=item.idf_weight,
            )
            for item in statistics
        ]
    )
    db.commit()
    return statistics
