"""API-level tests for resumable match computation and cached breakdowns."""

from __future__ import annotations

from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.main import create_app
from app.core.config import get_settings
from app.db.base import Base
from app.db.models import Job, JobSkill, Profile, ProfileSkill, SkillStats, SkillsTaxonomy
from app.db.session import get_db
from app.matching.embeddings import embedding_fingerprint, profile_embedding_text
from app.profile.routes import DEFAULT_PROFILE_USER_ID


@pytest.fixture
def matching_client(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[tuple[TestClient, sessionmaker[Session]], None, None]:
    import app.matching.explanations as explanations

    class UnconfiguredLLM:
        is_configured = False

    monkeypatch.setattr(explanations, "LLMClient", UnconfiguredLLM)
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def override_get_db() -> Generator[Session, None, None]:
        with factory() as db:
            yield db

    app = create_app()
    app.dependency_overrides[get_db] = override_get_db
    with factory() as db:
        profile = Profile(
            user_id=DEFAULT_PROFILE_USER_ID,
            raw_resume_text="",
            parsed_json={
                "skills": [
                    {
                        "canonical": "Python",
                        "source_terms": ["py"],
                        "evidence_refs": [],
                    }
                ]
            },
            embedding=[1.0] + [0.0] * 383,
        )
        job = Job(
            source="test",
            external_id="match-job",
            company="Example",
            title="Python Engineer",
            description_raw="Build APIs.",
            location="Bengaluru, India",
            is_tech=True,
            remote_type="onsite",
            role_type="sde",
            seniority="junior",
            domain="backend",
            min_exp=1.0,
            url="https://example.test/jobs/1",
            dedupe_hash="match-job",
            embedding=[1.0] + [0.0] * 383,
            embedding_hash="job-vector-v1",
        )
        db.add_all(
            [
                profile,
                job,
                SkillsTaxonomy(
                    canonical="Python",
                    aliases=["py"],
                    category="language",
                    embedding=[1.0] + [0.0] * 383,
                ),
                SkillStats(
                    skill_canonical="Python",
                    tech_job_count=1,
                    total_tech_jobs=1,
                    idf_weight=0.0,
                ),
            ]
        )
        db.flush()
        db.add_all(
            [
                ProfileSkill(
                    profile_id=profile.id,
                    skill_canonical="Python",
                    level="unassessed",
                    evidence_refs=[],
                ),
                JobSkill(
                    job_id=job.id,
                    skill_canonical="Python",
                    required=True,
                    source="rule",
                ),
            ]
        )
        settings = get_settings()
        profile.embedding_hash = embedding_fingerprint(
            settings.embedding_model, profile_embedding_text(profile)
        )
        db.commit()
    with TestClient(app) as client:
        yield client, factory
    app.dependency_overrides.clear()
    engine.dispose()


def test_compute_matches_is_resumable_and_skips_valid_cache(
    matching_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = matching_client

    first = client.post("/matches/compute?batch_size=1")
    replay = client.post("/matches/compute?batch_size=1")

    assert first.status_code == 200
    assert first.json()["processed"] == 1
    assert first.json()["complete"] is True
    assert replay.status_code == 200
    assert replay.json()["processed"] == 0
    assert replay.json()["skipped_cached"] == 1


def test_match_sorted_jobs_accepts_allowlisted_json_filters(
    matching_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = matching_client
    assert client.post("/matches/compute").status_code == 200

    response = client.get(
        "/jobs",
        params={"sort": "match", "filters": '{"location_bucket":"india"}'},
    )
    invalid = client.get(
        "/jobs",
        params={"sort": "match", "filters": '{"raw_sql":"DROP TABLE jobs"}'},
    )

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["company"] == "Example"
    assert response.json()["items"][0]["eligibility"] == {
        "level_fit": 0.95,
        "location_fit": 1.0,
    }
    assert invalid.status_code == 422


def test_match_detail_returns_components_explanation_and_suggestions(
    matching_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = matching_client
    assert client.post("/matches/compute").status_code == 200

    response = client.get("/jobs/1/match")

    assert response.status_code == 200
    payload = response.json()
    assert payload["score"] > 0.0
    assert payload["components"]["required_skill_coverage"] == 1.0
    assert "nice_to_have_coverage" not in payload["components"]
    assert payload["eligibility"] == {"level_fit": 0.95, "location_fit": 1.0}
    assert payload["bonus_skills_matched"] == []
    assert payload["components"]["semantic_best_project_id"] is None
    assert len(payload["explanation"].split(". ")) == 2
    assert payload["explanation_source"] == "template"
    assert payload["improvement_suggestions"] == []


def test_match_detail_requires_a_current_computed_match(
    matching_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = matching_client

    response = client.get("/jobs/1/match")

    assert response.status_code == 404


def test_compute_matches_can_stop_and_resume_by_max_jobs(
    matching_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = matching_client

    response = client.post("/matches/compute?max_jobs=1")

    assert response.status_code == 200
    assert response.json()["complete"] is True
    assert response.json()["remaining"] == 0
