"""Tests for the curated skills taxonomy and boundary-aware normalizer."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.db.base import Base
from app.db.models import SkillsTaxonomy
from app.extraction.taxonomy import SkillNormalizer, seed_taxonomy_db
from app.ingestion.schemas import infer_seniority, is_tech_role


def test_taxonomy_has_expected_size_and_unique_canonicals() -> None:
    norm = SkillNormalizer.from_yaml()
    assert len(norm.entries) >= 290
    canonicals = [e.canonical for e in norm.entries]
    assert len(canonicals) == len(set(canonicals))


def test_normalizer_maps_aliases_and_unknowns() -> None:
    norm = SkillNormalizer.from_yaml()
    assert norm.normalize("postgres") == "PostgreSQL"
    assert norm.normalize("PG") == "PostgreSQL"
    assert norm.normalize("k8s") == "Kubernetes"
    assert norm.normalize("sklearn") == "scikit-learn"
    assert norm.normalize("fastapi") == "FastAPI"
    assert norm.normalize("hf") == "Hugging Face"
    assert norm.normalize("cpp") == "C++"
    assert norm.normalize("unknown_xyz_framework") is None


def test_text_extraction_respects_boundaries_for_short_tokens() -> None:
    norm = SkillNormalizer.from_yaml()
    text = (
        "Google engineers build React and CI/CD tools in Python, C++, pgvector, "
        "and scikit-learn. Experience with Go and R is not required here."
    )
    extracted = set(norm.extract_from_text(text))
    assert {"Python", "C++", "pgvector", "scikit-learn", "React", "CI/CD", "Go", "R"} <= extracted

    # Ensure false positives do NOT trigger when only substring words appear
    noisy_text = (
        "We work at Google building React dashboards with CI/CD pipelines, "
        "C-level execs, Series C funding, and R&D teams."
    )
    noisy_extracted = set(norm.extract_from_text(noisy_text))
    assert "Go" not in noisy_extracted
    assert "R" not in noisy_extracted
    assert "C" not in noisy_extracted


def test_seed_taxonomy_db_is_idempotent() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    norm = SkillNormalizer.from_yaml()

    with Session(engine) as db:
        count1 = seed_taxonomy_db(db, norm)
        count2 = seed_taxonomy_db(db, norm)
        total_rows = db.scalar(select(func.count(SkillsTaxonomy.canonical)))

    assert count1 == len(norm.entries)
    assert count2 == len(norm.entries)
    assert total_rows == len(norm.entries)


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Software Engineer", True),
        ("Machine Learning Engineer", True),
        ("AI Research Scientist", True),
        ("Data Engineer", True),
        ("Data Analyst", True),
        ("Backend Developer", True),
        ("Full Stack Engineer", True),
        ("DevOps Engineer", True),
        ("ML Platform Engineer", True),
        ("QA Engineer", True),
        ("SDET", True),
        ("Site Reliability Engineer", True),
        ("Cloud Solutions Architect", True),
        ("Technical Recruiter", False),
        ("Sales Engineer", False),
        ("Solutions Architect", False),
        ("Finance Analyst", False),
        ("HR Business Partner", False),
        ("Marketing Manager", False),
        ("Legal Counsel", False),
        ("Customer Support Specialist", False),
        ("Support Engineer", False),
        ("Data Operations Analyst", False),
        ("Security Operations Analyst", False),
    ],
)
def test_is_tech_role_classifies_titles(title: str, expected: bool) -> None:
    assert is_tech_role(title) is expected


def test_seniority_separates_junior_from_new_grad() -> None:
    assert infer_seniority("Junior Software Engineer") == "junior"
    assert infer_seniority("Entry-Level Data Analyst") == "junior"
    assert infer_seniority("New Grad Software Engineer") == "new_grad"
    assert infer_seniority("Campus ML Engineer") == "new_grad"
