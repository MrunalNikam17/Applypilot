"""Tests for the curated skills taxonomy and boundary-aware normalizer."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.db.base import Base
from app.db.models import SkillsTaxonomy
from app.extraction.taxonomy import SkillNormalizer, seed_taxonomy_db
from app.ingestion.schemas import (
    infer_domain,
    infer_role_type,
    infer_seniority,
    is_target_tech_role,
    is_tech_role,
)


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


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        ("Angular 17", "Angular"),
        ("Node.js", "Node.js"),
        ("Express", "Express.js"),
        ("SQL Server", "Microsoft SQL Server"),
        ("TypeScript", "TypeScript"),
        ("Redis", "Redis"),
        ("Lua", "Lua"),
        ("Nginx", "Nginx"),
        ("Docker", "Docker"),
        ("FastAPI", "FastAPI"),
        ("RAG", "RAG"),
        ("FAISS", "FAISS"),
        ("BM25", "BM25"),
        ("Groq", "Groq"),
        ("React", "React"),
        ("DistilBERT", "BERT"),
        ("LangGraph", "LangGraph"),
        ("Mistral-7B", "Mistral"),
        ("Whisper", "Speech Recognition"),
        ("Streamlit", "Streamlit"),
        ("Pandas", "Pandas"),
        ("Scikit-learn", "scikit-learn"),
        ("Isolation Forest", "Anomaly Detection"),
    ],
)
def test_profile_seed_technologies_map_to_canonical_skills(raw: str, canonical: str) -> None:
    assert SkillNormalizer.from_yaml().normalize(raw) == canonical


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


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("We are an equal opportunity employer. Security and compliance matter.", False),
        ("We need a Security Engineer with IAM experience.", True),
        ("Our hiring processes are evolving.", False),
        ("Knowledge of operating systems and kernel internals.", True),
        ("Attend networking events and visit http://example.com.", False),
        ("Experience with TCP/IP and network protocols.", True),
        ("We make decisions by consensus.", False),
        ("Build distributed systems using Raft.", True),
        ("Strong problem-solving skills.", False),
        ("Strong data structures and algorithms knowledge.", True),
    ],
)
def test_context_gates_noisy_fundamental_skills(text: str, expected: bool) -> None:
    extracted = set(SkillNormalizer.from_yaml().extract_from_text(text))
    assert ("Security" in extracted) is (
        expected if any(term in text.lower() for term in ("security", "iam")) else False
    )
    if "processes" in text.lower() or "operating system" in text.lower():
        assert ("Operating Systems" in extracted) is expected
    if any(term in text.lower() for term in ("networking", "tcp/ip", "http")):
        assert ("Computer Networks" in extracted) is expected
    if "consensus" in text.lower() or "distributed systems" in text.lower():
        assert ("Distributed Systems" in extracted) is expected
    if "problem-solving" in text.lower() or "data structures" in text.lower():
        assert ("Data Structures & Algorithms" in extracted) is expected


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
        ("iOS Engineer", True),
        ("Android Developer", True),
        ("Frontend Engineer", True),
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


@pytest.mark.parametrize("title", ["iOS Engineer", "Android Developer", "Mobile Engineer"])
def test_target_filter_includes_mobile_engineering_roles(title: str) -> None:
    assert is_target_tech_role(title)


def test_seniority_separates_junior_from_new_grad() -> None:
    assert infer_seniority("Junior Software Engineer") == "junior"
    assert infer_seniority("Entry-Level Data Analyst") == "junior"
    assert infer_seniority("New Grad Software Engineer") == "new_grad"
    assert infer_seniority("Campus ML Engineer") == "new_grad"


@pytest.mark.parametrize(
    ("title", "min_exp", "expected"),
    [
        ("Member of Technical Staff - Machines", None, "mid"),
        ("Member of Technical Staff - Machines", 5.0, "senior"),
        ("Member of Technical Staff - Machines", 8.0, "staff"),
        ("Senior Member of Technical Staff", None, "senior"),
        ("Databricks Staff Software Engineer - Databases", None, "staff"),
        ("Senior / Staff Machine Learning Engineer - 3D Sensor Simulation", None, "staff"),
        ("Software Engineer, Technical Staff Team", None, "mid"),
        ("Senior Software Engineer, Ads", None, "senior"),
        ("Applied AI Architect, Beneficial Deployments", 3.0, "senior"),
        ("Senior Solutions Architect (EDW Migrations)", 8.0, "senior"),
        ("Principal Software Architect", None, "staff"),
    ],
)
def test_seniority_distinguishes_mts_from_staff_level_titles(
    title: str, min_exp: float | None, expected: str
) -> None:
    assert infer_seniority(title, min_exp) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Software Engineer", "sde"),
        ("ML Research Scientist", "research"),
        ("Technical Recruiter", "other"),
        ("Sales Engineer", "other"),
        ("Finance Analyst Intern", "other"),
    ],
)
def test_non_technical_jobs_use_other_role_type(title: str, expected: str) -> None:
    assert infer_role_type(title) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("DevOps Engineer", "devops"),
        ("Security Engineer", "security"),
        ("AI Hardware Engineer", "hardware"),
        ("FPGA Engineer", "hardware"),
        ("iOS Engineer", "mobile"),
        ("Frontend Engineer", "frontend"),
        ("Full Stack Engineer", "fullstack"),
        ("Backend Engineer", "backend"),
    ],
)
def test_infer_domain_classifies_engineering_domains(title: str, expected: str) -> None:
    assert infer_domain(title) == expected
