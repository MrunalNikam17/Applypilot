"""API-level tests for resumable match computation and cached breakdowns."""

from __future__ import annotations

from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.main import create_app
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.models import (
    Job,
    JobSkill,
    Match,
    MatchRecomputeStatus,
    Profile,
    ProfileSkill,
    SkillStats,
    SkillsTaxonomy,
)
from app.db.session import get_db
from app.matching.embeddings import embedding_fingerprint, profile_embedding_text
from app.matching.recompute import run_profile_match_recompute
from app.matching.routes import _eligibility
from app.matching.scoring import MatchComputation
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
            is_owner=True,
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
        no_required_skills_job = Job(
            source="test",
            external_id="match-job-no-skills",
            company="Other Example",
            title="Data Scientist",
            description_raw="",
            location="London",
            is_tech=True,
            remote_type="onsite",
            role_type="other",
            seniority="mid",
            domain="other",
            min_exp=None,
            url="https://example.test/jobs/2",
            dedupe_hash="match-job-no-skills",
            embedding=[0.0, 1.0] + [0.0] * 382,
            embedding_hash="job-vector-no-skills-v1",
        )
        db.add_all(
            [
                profile,
                job,
                no_required_skills_job,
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
    assert first.json()["processed"] == 2
    assert first.json()["complete"] is True
    assert replay.status_code == 200
    assert replay.json()["processed"] == 0
    assert replay.json()["skipped_cached"] == 2


def test_match_sorted_jobs_accepts_allowlisted_json_filters(
    matching_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = matching_client
    assert client.post("/matches/compute").status_code == 200

    response = client.get(
        "/jobs",
        params={"sort": "match", "filters": '{"location_bucket":"india"}'},
    )
    without_domain_filter = client.get("/jobs?domain_filter=false")
    invalid = client.get(
        "/jobs",
        params={"sort": "match", "filters": '{"raw_sql":"DROP TABLE jobs"}'},
    )

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["company"] == "Example"
    assert response.json()["items"][0]["eligibility"] == {
        "location_bucket": "india",
        "remote_type": "onsite",
        "level_fit": "Good",
        "min_exp": 1.0,
        "seniority": "junior",
    }
    assert without_domain_filter.status_code == 200
    assert without_domain_filter.json()["total"] == 2
    assert invalid.status_code == 422


def test_match_detail_returns_components_explanation_and_suggestions(
    matching_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = matching_client
    assert client.post("/matches/compute").status_code == 200

    response = client.get("/jobs/1/match")

    assert response.status_code == 200
    payload = response.json()
    assert payload["match_pct"] > 0.0
    assert payload["reason"] is None
    assert payload["components"]["required_skill_coverage"] == 1.0
    assert "nice_to_have_coverage" not in payload["components"]
    assert payload["eligibility"] == {
        "location_bucket": "india",
        "remote_type": "onsite",
        "level_fit": "Good",
        "min_exp": 1.0,
        "seniority": "junior",
    }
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


def test_jobs_are_available_as_computing_before_first_match(
    matching_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = matching_client

    response = client.get("/jobs?sort=recent&domain_filter=false")

    assert response.status_code == 200
    assert response.json()["total"] == 2
    assert all(item["match_band"] == "computing" for item in response.json()["items"])
    assert all(item["reason"] == "computing" for item in response.json()["items"])


def test_profile_update_schedules_and_completes_match_recompute(
    matching_client: tuple[TestClient, sessionmaker[Session]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.matching.recompute as recompute

    client, factory = matching_client
    original_compute = recompute.compute_profile_matches
    compute_calls = 0

    def count_compute(
        db: Session,
        profile: Profile,
        *,
        settings: Settings | None = None,
        job_ids: set[int] | None = None,
    ) -> list[MatchComputation]:
        nonlocal compute_calls
        compute_calls += 1
        return original_compute(
            db,
            profile,
            settings=settings,
            job_ids=job_ids,
        )

    monkeypatch.setattr(recompute, "compute_profile_matches", count_compute)

    profile_payload = {
        "education": [],
        "experience": [],
        "projects": [],
        "sections": {},
        "skills": [
            {
                "canonical": "Python",
                "source_terms": ["py"],
                "evidence_refs": [],
            }
        ],
    }
    response = client.put("/profile", json=profile_payload)
    repeated = client.put("/profile", json=profile_payload)

    assert response.status_code == 200
    assert repeated.status_code == 200
    assert client.get("/matches/status").json()["state"] == "done"
    assert compute_calls == 1
    with factory() as db:
        profile = db.query(Profile).filter_by(user_id=DEFAULT_PROFILE_USER_ID).one()
        assert db.query(ProfileSkill).filter_by(profile_id=profile.id).count() == 1
        assert db.query(Match).filter_by(profile_id=profile.id).count() == 2


def test_match_status_reports_running_then_done(
    matching_client: tuple[TestClient, sessionmaker[Session]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.matching.routes as matching_routes

    client, factory = matching_client
    monkeypatch.setattr(matching_routes, "run_profile_match_recompute", lambda *_args: None)

    scheduled = client.post("/matches/recompute")

    assert scheduled.status_code == 202
    assert scheduled.json()["state"] == "running"
    assert client.get("/matches/status").json()["state"] == "running"
    with factory() as db:
        profile = db.query(Profile).filter_by(user_id=DEFAULT_PROFILE_USER_ID).one()
        status = db.query(MatchRecomputeStatus).one()
        run_profile_match_recompute(profile.id, db.get_bind(), status.run_id)
    assert client.get("/matches/status").json()["state"] == "done"


def test_jobs_keep_stale_matches_visible_during_profile_recompute(
    matching_client: tuple[TestClient, sessionmaker[Session]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.profile.routes as profile_routes

    client, _ = matching_client
    assert client.post("/matches/compute").status_code == 200
    monkeypatch.setattr(profile_routes, "run_profile_match_recompute", lambda *_args: None)

    update = client.put(
        "/profile",
        json={
            "education": [],
            "experience": [],
            "projects": [],
            "sections": {},
            "skills": [
                {
                    "canonical": "Go",
                    "source_terms": [],
                    "evidence_refs": [],
                }
            ],
        },
    )
    jobs = client.get("/jobs?sort=recent&domain_filter=false")

    assert update.status_code == 200
    assert client.get("/matches/status").json()["state"] == "running"
    assert jobs.status_code == 200
    assert jobs.json()["total"] == 2
    assert all(item["is_stale"] for item in jobs.json()["items"])
    assert any(item["match_pct"] is not None for item in jobs.json()["items"])


def test_compute_matches_can_stop_and_resume_by_max_jobs(
    matching_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = matching_client

    response = client.post("/matches/compute?max_jobs=1")

    assert response.status_code == 200
    assert response.json()["complete"] is False
    assert response.json()["processed"] == 1
    assert response.json()["remaining"] == 1


def test_eligibility_is_presented_in_words_and_remote_restrictions() -> None:
    good = _eligibility(
        {
            "location_bucket": "remote",
            "remote_type": "remote",
            "level_fit": 0.95,
            "min_exp": 1.0,
            "seniority": "junior",
            "location": "United States",
        }
    )
    us_only = _eligibility(
        {
            "location_bucket": "remote",
            "remote_type": "remote",
            "level_fit": 0.2,
            "min_exp": 10.0,
            "seniority": "staff",
            "location": "US only",
        }
    )

    assert good["level_fit"] == "Good"
    assert good["remote_type"] == "remote_check_eligibility"
    assert us_only["level_fit"] == "Unlikely"
    assert us_only["remote_type"] == "us_only"


def test_no_required_skills_returns_null_score_and_reason(
    matching_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = matching_client
    assert client.post("/matches/compute").status_code == 200

    response = client.get("/jobs/2/match")

    assert response.status_code == 200
    payload = response.json()
    assert payload["match_pct"] is None
    assert payload["reason"] == "insufficient_data"


def test_jobs_search_location_remote_seniority_and_domain_filters(
    matching_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = matching_client
    assert client.post("/matches/compute").status_code == 200

    searched = client.get("/jobs?q=Python")
    location = client.get("/jobs?location_bucket=india")
    remote = client.get("/jobs?remote_type=remote")
    seniority = client.get("/jobs?seniority=mid&domain_filter=false")
    unfiltered_domain = client.get("/jobs?domain_filter=false")

    assert searched.json()["total"] == 1
    assert location.json()["items"][0]["company"] == "Example"
    assert remote.json()["total"] == 0
    assert seniority.json()["total"] == 1
    assert unfiltered_domain.json()["total"] == 2


def test_jobs_sort_recent_and_paginate(
    matching_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = matching_client
    assert client.post("/matches/compute").status_code == 200

    page = client.get("/jobs?domain_filter=false&sort=recent&limit=1&offset=1")

    assert page.status_code == 200
    assert page.json()["total"] == 2
    assert len(page.json()["items"]) == 1


def test_job_detail_returns_posting_match_and_eligibility(
    matching_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = matching_client
    assert client.post("/matches/compute").status_code == 200

    response = client.get("/jobs/1")

    assert response.status_code == 200
    payload = response.json()
    assert payload["url"] == "https://example.test/jobs/1"
    assert payload["description"] == "Build APIs."
    assert payload["match_band"] == "strong"
    assert payload["eligibility"]["location_bucket"] == "india"
    assert payload["explanation"]


def test_profile_get_and_put_json(
    matching_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = matching_client

    current = client.get("/profile")
    updated = client.put(
        "/profile",
        json={
            "skills": [{"canonical": "Python", "source_terms": ["py"]}],
            "sections": {"skills": "Python"},
        },
    )

    assert current.status_code == 200
    assert updated.status_code == 200
    assert "verification_status" not in updated.json()["skills"][0]


def test_profile_resume_upload_parses_pdf_into_editable_profile(
    matching_client: tuple[TestClient, sessionmaker[Session]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.profile.routes as profile_routes

    client, _ = matching_client
    monkeypatch.setattr(profile_routes, "extract_pdf_text", lambda _: "Skills\nPython")

    response = client.post(
        "/profile/resume",
        content=b"%PDF-1.4 test document",
        headers={"content-type": "application/pdf"},
    )

    assert response.status_code == 200
    assert response.json()["skills"][0]["canonical"] == "Python"


def test_dashboard_returns_band_distribution(
    matching_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = matching_client
    assert client.post("/matches/compute").status_code == 200

    response = client.get("/dashboard")

    assert response.status_code == 200
    assert response.json()["total_matches"] == 2
    assert response.json()["band_distribution"]["insufficient_data"] == 1


def test_dashboard_skill_gaps_are_demand_ranked(
    matching_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, factory = matching_client
    with factory() as db:
        db.add_all(
            [
                SkillsTaxonomy(canonical="SQL", aliases=[], category="database"),
                SkillStats(
                    skill_canonical="SQL",
                    tech_job_count=1,
                    total_tech_jobs=2,
                    idf_weight=1.5,
                ),
            ]
        )
        db.flush()
        job = Job(
            source="test",
            external_id="sql-gap-job",
            company="Gap Example",
            title="Data Engineer",
            description_raw="Build data pipelines.",
            location="Remote",
            is_tech=True,
            remote_type="remote",
            role_type="data",
            seniority="junior",
            domain="data",
            min_exp=1.0,
            url="https://example.test/jobs/sql",
            dedupe_hash="sql-gap-job",
            embedding=[0.0, 1.0] + [0.0] * 382,
        )
        db.add(job)
        db.flush()
        db.add(JobSkill(job_id=job.id, skill_canonical="SQL", required=True, source="rule"))
        db.commit()
    assert client.post("/matches/compute").status_code == 200

    response = client.get("/dashboard/skill-gaps?top_matches=3")

    assert response.status_code == 200
    assert response.json()["items"][0]["canonical"] == "SQL"
    assert response.json()["items"][0]["demand"] == 1
    assert "Build a project" in response.json()["items"][0]["suggestion"]


def test_application_tracker_create_patch_and_filter(
    matching_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = matching_client

    created = client.post("/applications", json={"job_id": 1, "notes": "Review role"})
    assert created.status_code == 201
    application_id = created.json()["id"]
    patched = client.patch(
        f"/applications/{application_id}",
        json={"status": "applied", "notes": "Submitted application"},
    )
    filtered = client.get("/applications?status=applied")
    invalid_status = client.patch(
        f"/applications/{application_id}",
        json={"status": "auto_submitted"},
    )

    assert patched.status_code == 200
    assert patched.json()["status"] == "applied"
    assert filtered.status_code == 200
    assert filtered.json()["items"][0]["notes"] == "Submitted application"
    assert invalid_status.status_code == 422


def test_application_duplicate_is_rejected(
    matching_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = matching_client

    assert client.post("/applications", json={"job_id": 1}).status_code == 201
    assert client.post("/applications", json={"job_id": 1}).status_code == 409


def test_add_numpy_to_profile_recomputes_and_lists_numpy_in_matched_skills(
    matching_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, factory = matching_client
    with factory() as db:
        db.add_all(
            [
                SkillsTaxonomy(canonical="NumPy", aliases=[], category="data_eng"),
                SkillStats(
                    skill_canonical="NumPy",
                    tech_job_count=1,
                    total_tech_jobs=2,
                    idf_weight=1.5,
                ),
            ]
        )
        numpy_job = Job(
            source="test",
            external_id="numpy-job",
            company="ML Labs",
            title="ML Intern",
            description_raw="Requires Python and NumPy.",
            location="Remote",
            is_tech=True,
            remote_type="remote",
            role_type="intern",
            seniority="intern",
            domain="ai_ml",
            min_exp=0.0,
            url="https://example.test/jobs/numpy",
            dedupe_hash="numpy-job",
            embedding=[0.0, 1.0] + [0.0] * 382,
        )
        db.add(numpy_job)
        db.flush()
        db.add_all(
            [
                JobSkill(
                    job_id=numpy_job.id, skill_canonical="Python", required=True, source="rule"
                ),
                JobSkill(
                    job_id=numpy_job.id, skill_canonical="NumPy", required=True, source="rule"
                ),
            ]
        )
        db.commit()
        numpy_job_id = numpy_job.id

    assert client.post("/matches/compute").status_code == 200
    before = client.get(f"/jobs/{numpy_job_id}").json()
    assert [s["canonical"] for s in before["components"]["missing_skills"]] == ["NumPy"]

    updated = client.put(
        "/profile",
        json={
            "education": [],
            "experience": [],
            "projects": [],
            "sections": {},
            "skills": [
                {"canonical": "Python", "source_terms": [], "evidence_refs": []},
                {"canonical": "NumPy", "source_terms": [], "evidence_refs": []},
            ],
        },
    )
    assert updated.status_code == 200
    assert client.get("/matches/status").json()["state"] == "done"

    after = client.get(f"/jobs/{numpy_job_id}").json()
    matched_names = [s["canonical"] for s in after["components"]["matched_skills"]]
    missing_names = [s["canonical"] for s in after["components"]["missing_skills"]]
    assert "NumPy" in matched_names
    assert "NumPy" not in missing_names


def test_stale_job_detail_refreshes_immediately_even_while_recompute_is_pending(
    matching_client: tuple[TestClient, sessionmaker[Session]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.profile.routes as profile_routes

    client, factory = matching_client
    with factory() as db:
        db.add_all(
            [
                SkillsTaxonomy(canonical="NumPy", aliases=[], category="data_eng"),
                SkillStats(
                    skill_canonical="NumPy",
                    tech_job_count=1,
                    total_tech_jobs=2,
                    idf_weight=1.5,
                ),
            ]
        )
        numpy_job = Job(
            source="test",
            external_id="numpy-stale-job",
            company="ML Labs",
            title="ML Intern",
            description_raw="Requires NumPy.",
            location="Remote",
            is_tech=True,
            remote_type="remote",
            role_type="intern",
            seniority="intern",
            domain="ai_ml",
            min_exp=0.0,
            url="https://example.test/jobs/numpy-stale",
            dedupe_hash="numpy-stale-job",
        )
        db.add(numpy_job)
        db.flush()
        db.add(JobSkill(job_id=numpy_job.id, skill_canonical="NumPy", required=True, source="rule"))
        db.commit()
        numpy_job_id = numpy_job.id

    assert client.post("/matches/compute").status_code == 200
    monkeypatch.setattr(profile_routes, "run_profile_match_recompute", lambda *_args: None)

    assert (
        client.put(
            "/profile",
            json={
                "skills": [{"canonical": "NumPy", "source_terms": [], "evidence_refs": []}],
            },
        ).status_code
        == 200
    )

    detail = client.get(f"/jobs/{numpy_job_id}").json()
    assert detail["is_stale"] is False
    assert [s["canonical"] for s in detail["components"]["matched_skills"]] == ["NumPy"]
    assert detail["components"]["missing_skills"] == []
