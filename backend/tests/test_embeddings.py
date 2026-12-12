"""Tests for embedding inputs and resumable content-hash behavior."""

from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.base import Base
from app.db.models import Job, JobSkill, Profile, ProfileProjectEmbedding, SkillsTaxonomy
from app.matching.embeddings import (
    embed_profile_projects,
    embed_profiles,
    embed_taxonomy,
    embed_tech_jobs,
    embedding_fingerprint,
    job_embedding_text,
)


class FakeEncoder:
    def __init__(self) -> None:
        self.encoded_count = 0

    def encode(
        self,
        texts: list[str],
        *,
        batch_size: int,
        normalize_embeddings: bool,
        show_progress_bar: bool,
    ) -> list[list[float]]:
        del batch_size, normalize_embeddings, show_progress_bar
        self.encoded_count += len(texts)
        return [[0.0] * 384 for _ in texts]


def test_job_embedding_text_contains_required_skills_and_strips_boilerplate() -> None:
    job = _job("tech", is_tech=True)
    job.description_raw = (
        "Build services with Python.\n\nBenefits\nUnlimited leave and wellness stipend.\n"
        "Equal opportunity employer."
    )
    text = job_embedding_text(job, ["Python", "FastAPI"])
    assert "Title: Engineer" in text
    assert "FastAPI, Python" in text
    assert "Unlimited leave" not in text
    assert "Equal opportunity employer" not in text


def test_embedding_fingerprint_changes_with_input_or_model() -> None:
    baseline = embedding_fingerprint("model-a", "Title: Engineer")
    assert embedding_fingerprint("model-a", "Title: Engineer") == baseline
    assert embedding_fingerprint("model-a", "Title: Senior Engineer") != baseline
    assert embedding_fingerprint("model-b", "Title: Engineer") != baseline


def test_tech_job_embeddings_skip_unchanged_and_reembed_changed_jobs() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    encoder = FakeEncoder()
    with Session(engine, expire_on_commit=False) as db:
        job = _job("tech", is_tech=True)
        non_tech = _job("non-tech", is_tech=False)
        db.add_all([job, non_tech])
        db.flush()
        db.add(JobSkill(job_id=job.id, skill_canonical="Python", required=True, source="rule"))
        db.commit()

        first = embed_tech_jobs(db, encoder, model_name="test-model")
        second = embed_tech_jobs(db, encoder, model_name="test-model")
        job.title = "Senior Engineer"
        db.commit()
        third = embed_tech_jobs(db, encoder, model_name="test-model")

    assert first.updated == 1 and first.skipped == 0
    assert second.updated == 0 and second.skipped == 1
    assert third.updated == 1 and third.skipped == 0
    assert encoder.encoded_count == 2


def test_taxonomy_and_profile_embeddings_skip_unchanged_inputs() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    encoder = FakeEncoder()
    with Session(engine, expire_on_commit=False) as db:
        skill = SkillsTaxonomy(
            canonical="Python",
            aliases=[],
            category="languages",
        )
        profile = Profile(
            user_id="test-profile",
            raw_resume_text="",
            parsed_json={"skills": ["Python"]},
        )
        db.add_all([skill, profile])
        db.commit()

        assert embed_taxonomy(db, encoder, model_name="test-model").updated == 1
        assert embed_profiles(db, encoder, model_name="test-model").updated == 1
        assert embed_taxonomy(db, encoder, model_name="test-model").updated == 0
        assert embed_profiles(db, encoder, model_name="test-model").updated == 0

        skill.aliases = ["py"]
        profile.raw_resume_text = "Python developer"
        db.commit()
        assert embed_taxonomy(db, encoder, model_name="test-model").updated == 1
        assert embed_profiles(db, encoder, model_name="test-model").updated == 1

    assert encoder.encoded_count == 4


def test_profile_project_embeddings_are_separate_and_resume_by_fingerprint() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    encoder = FakeEncoder()
    with Session(engine, expire_on_commit=False) as db:
        profile = Profile(
            user_id="project-profile",
            raw_resume_text="",
            parsed_json={
                "projects": [
                    {
                        "id": "ratelimitr",
                        "name": "RateLimitr",
                        "description": "Distributed rate limiter",
                        "tech_stack": ["TypeScript", "Redis"],
                        "metrics": [],
                    }
                ]
            },
        )
        db.add(profile)
        db.commit()

        assert embed_profile_projects(db, encoder, model_name="test-model").updated == 1
        assert embed_profile_projects(db, encoder, model_name="test-model").updated == 0
        vector = db.get(ProfileProjectEmbedding, (profile.id, "ratelimitr"))
        assert vector is not None
        assert len(vector.embedding) == 384

        profile.parsed_json["projects"][0]["description"] = "Updated description"
        db.commit()
        assert embed_profile_projects(db, encoder, model_name="test-model").updated == 1

    assert encoder.encoded_count == 2


def _job(external_id: str, *, is_tech: bool) -> Job:
    return Job(
        source="test",
        external_id=external_id,
        company="Example",
        title="Engineer",
        description_raw="Build software.",
        is_tech=is_tech,
        remote_type="unknown",
        role_type="sde" if is_tech else "other",
        seniority="unknown",
        domain="other",
        url=f"https://example.test/{external_id}",
        dedupe_hash=external_id,
    )
