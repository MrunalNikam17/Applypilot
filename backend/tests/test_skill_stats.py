"""Tests for skill IDF calculation and persistence."""

from __future__ import annotations

import math

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.base import Base
from app.db.models import Job, JobSkill, SkillStats, SkillsTaxonomy
from app.matching.skill_stats import compute_idf_weights, refresh_skill_stats


def test_idf_gives_lower_weight_to_common_skills() -> None:
    weights = {
        item.skill_canonical: item.idf_weight
        for item in compute_idf_weights(
            {"Common": 100, "Rare": 1, "Unseen": 0},
            total_tech_jobs=100,
        )
    }
    assert weights["Common"] == 0.0
    assert weights["Rare"] == pytest.approx(math.log(101 / 2))
    assert weights["Unseen"] == pytest.approx(math.log(101))


@pytest.mark.parametrize(
    ("frequencies", "total"),
    [
        ({"Python": -1}, 10),
        ({"Python": 11}, 10),
        ({}, -1),
    ],
)
def test_idf_rejects_invalid_document_frequencies(
    frequencies: dict[str, int], total: int
) -> None:
    with pytest.raises(ValueError):
        compute_idf_weights(frequencies, total)


def test_refresh_counts_distinct_tech_jobs_and_includes_unused_taxonomy_skills() -> None:
    from sqlalchemy import create_engine

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all(
            [
                SkillsTaxonomy(canonical="Python", aliases=[], category="languages"),
                SkillsTaxonomy(canonical="Rare", aliases=[], category="testing"),
                SkillsTaxonomy(canonical="Unused", aliases=[], category="testing"),
            ]
        )
        db.flush()
        tech_one = _job("tech-one", is_tech=True)
        tech_two = _job("tech-two", is_tech=True)
        non_tech = _job("non-tech", is_tech=False)
        db.add_all([tech_one, tech_two, non_tech])
        db.flush()
        db.add_all(
            [
                _job_skill(tech_one.id, "Python", "rule"),
                _job_skill(tech_one.id, "Python", "llm"),
                _job_skill(tech_two.id, "Python", "rule"),
                _job_skill(tech_one.id, "Rare", "rule"),
                _job_skill(non_tech.id, "Rare", "rule"),
            ]
        )
        db.commit()

        result = refresh_skill_stats(db)
        stored = {
            item.skill_canonical: item
            for item in db.scalars(select(SkillStats)).all()
        }

    assert len(result) == 3
    assert stored["Python"].tech_job_count == 2
    assert stored["Rare"].tech_job_count == 1
    assert stored["Unused"].tech_job_count == 0
    assert stored["Python"].total_tech_jobs == 2
    assert stored["Python"].idf_weight == 0.0
    assert stored["Unused"].idf_weight == pytest.approx(math.log(3))


def _job(external_id: str, *, is_tech: bool) -> Job:
    return Job(
        source="test",
        external_id=external_id,
        company="Example",
        title="Engineer",
        description_raw="",
        is_tech=is_tech,
        remote_type="unknown",
        role_type="sde" if is_tech else "other",
        seniority="unknown",
        domain="other",
        url=f"https://example.test/{external_id}",
        dedupe_hash=external_id,
    )


def _job_skill(job_id: int, canonical: str, source: str) -> JobSkill:
    return JobSkill(
        job_id=job_id,
        skill_canonical=canonical,
        required=True,
        source=source,
    )
