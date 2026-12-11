"""Tests for the curated skills taxonomy and boundary-aware normalizer."""

from __future__ import annotations

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.db.base import Base
from app.db.models import SkillsTaxonomy
from app.extraction.taxonomy import SkillNormalizer, seed_taxonomy_db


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
