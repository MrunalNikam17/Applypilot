"""Tests for anonymous visitor isolation, normalization, caps, cleanup, and onboarding."""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.api.main as main_module
import app.profile.routes as profile_routes
import app.profile.visitor as visitor_module
from app.core.config import Settings
from app.db.base import Base
from app.db.models import (
    Application,
    Job,
    JobSkill,
    Match,
    Profile,
    SkillStats,
    SkillsTaxonomy,
)
from app.db.session import get_db
from app.profile.visitor import DEFAULT_PROFILE_USER_ID, cleanup_inactive_visitor_profiles

VISITOR_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
VISITOR_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
VISITOR_C = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"


@pytest.fixture
def visitor_client(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[tuple[TestClient, sessionmaker[Session]], None, None]:
    settings = Settings(
        _env_file=None,
        environment="production",
        public_demo=True,
        public_llm_enabled=False,
        rate_limit_requests_per_minute=200,
        rate_limit_per_profile_per_minute=200,
        max_profiles_per_ip_per_day=2,
        visitor_profile_ttl_days=14,
        cors_allowed_origins="https://demo.example",
    )
    monkeypatch.setattr(main_module, "get_settings", lambda: settings)
    monkeypatch.setattr(profile_routes, "get_settings", lambda: settings)
    monkeypatch.setattr(visitor_module, "get_settings", lambda: settings)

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

    app = main_module.create_app()
    app.dependency_overrides[get_db] = override_get_db

    with factory() as db:
        owner = Profile(
            user_id=DEFAULT_PROFILE_USER_ID,
            raw_resume_text="Owner resume",
            is_owner=True,
            last_active_at=datetime.now(UTC) - timedelta(days=90),
            parsed_json={
                "education": [],
                "experience": [],
                "projects": [],
                "sections": {},
                "skills": [{"canonical": "Python", "source_terms": [], "evidence_refs": []}],
            },
        )
        job = Job(
            source="test",
            external_id="visitor-job-1",
            company="Acme AI",
            title="ML Engineer",
            description_raw="Requires Python and NumPy.",
            location="Remote",
            is_tech=True,
            remote_type="remote",
            role_type="sde",
            seniority="junior",
            domain="ai_ml",
            min_exp=0.0,
            url="https://example.test/jobs/visitor-1",
            dedupe_hash="visitor-job-1",
        )
        db.add_all(
            [
                owner,
                job,
                SkillsTaxonomy(canonical="Python", aliases=["py"], category="languages"),
                SkillsTaxonomy(canonical="NumPy", aliases=["numpy"], category="data_eng"),
                SkillsTaxonomy(canonical="SQL", aliases=[], category="languages"),
                SkillStats(
                    skill_canonical="Python",
                    tech_job_count=1,
                    total_tech_jobs=1,
                    idf_weight=1.0,
                ),
                SkillStats(
                    skill_canonical="NumPy",
                    tech_job_count=1,
                    total_tech_jobs=1,
                    idf_weight=1.5,
                ),
                SkillStats(
                    skill_canonical="SQL",
                    tech_job_count=1,
                    total_tech_jobs=1,
                    idf_weight=1.2,
                ),
            ]
        )
        db.flush()
        db.add_all(
            [
                JobSkill(job_id=job.id, skill_canonical="Python", required=True, source="rule"),
                JobSkill(job_id=job.id, skill_canonical="NumPy", required=True, source="rule"),
            ]
        )
        db.commit()

    with TestClient(app) as client:
        yield client, factory
    app.dependency_overrides.clear()
    engine.dispose()


def test_profile_isolation_and_header_validation(
    visitor_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = visitor_client

    assert client.get("/profile").status_code == 400
    assert client.get("/profile", headers={"X-Profile-Id": "not-a-uuid"}).status_code == 400

    assert (
        client.put(
            "/profile",
            headers={"X-Profile-Id": VISITOR_A},
            json={"skills": [{"canonical": "Python", "evidence_refs": ["CLI tool"]}]},
        ).status_code
        == 200
    )
    app_a = client.post(
        "/applications",
        headers={"X-Profile-Id": VISITOR_A},
        json={"job_id": 1, "notes": "A's note"},
    )
    assert app_a.status_code == 201
    app_a_id = app_a.json()["id"]

    profile_b = client.get("/profile", headers={"X-Profile-Id": VISITOR_B})
    assert profile_b.status_code == 200
    assert profile_b.json()["skills"] == []
    assert client.get("/applications", headers={"X-Profile-Id": VISITOR_B}).json()["items"] == []
    assert (
        client.patch(
            f"/applications/{app_a_id}",
            headers={"X-Profile-Id": VISITOR_B},
            json={"status": "applied"},
        ).status_code
        == 404
    )


def test_visitor_skill_normalization_and_custom_flag(
    visitor_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = visitor_client
    resp = client.put(
        "/profile",
        headers={"X-Profile-Id": VISITOR_A},
        json={
            "skills": [
                {"canonical": "numpy", "evidence_refs": ["note-1"]},
                {"canonical": "NumPy", "evidence_refs": []},
                {"canonical": "Numpy", "evidence_refs": ["note-2"]},
                {"canonical": "InternalFrameworkX"},
            ]
        },
    )
    assert resp.status_code == 200
    skills = resp.json()["skills"]
    assert [s["canonical"] for s in skills] == ["NumPy", "InternalFrameworkX"]
    assert skills[0]["is_custom"] is False
    assert skills[0]["evidence_refs"] == ["note-1", "note-2"]
    assert skills[1]["is_custom"] is True


def test_no_unverified_behavior_counts_evidenceless_skills_equally(
    visitor_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = visitor_client
    resp = client.put(
        "/profile",
        headers={"X-Profile-Id": VISITOR_A},
        json={
            "skills": [
                {"canonical": "Python", "evidence_refs": []},
                {"canonical": "NumPy", "evidence_refs": ["Used in coursework"]},
            ]
        },
    )
    assert resp.status_code == 200
    for skill in resp.json()["skills"]:
        assert "verification_status" not in skill

    detail = client.get("/jobs/1", headers={"X-Profile-Id": VISITOR_A})
    assert detail.status_code == 200
    matched = {s["canonical"] for s in detail.json()["components"]["matched_skills"]}
    assert matched == {"Python", "NumPy"}
    assert detail.json()["components"]["missing_skills"] == []


def test_recompute_after_edit_is_cheap_and_scoped_to_visitor(
    visitor_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, factory = visitor_client
    assert (
        client.put(
            "/profile",
            headers={"X-Profile-Id": VISITOR_A},
            json={"skills": [{"canonical": "Python"}]},
        ).status_code
        == 200
    )
    before = client.get("/jobs/1", headers={"X-Profile-Id": VISITOR_A}).json()
    assert [s["canonical"] for s in before["components"]["missing_skills"]] == ["NumPy"]

    assert (
        client.put(
            "/profile",
            headers={"X-Profile-Id": VISITOR_A},
            json={"skills": [{"canonical": "Python"}, {"canonical": "NumPy"}]},
        ).status_code
        == 200
    )
    status = client.get("/matches/status", headers={"X-Profile-Id": VISITOR_A}).json()
    assert status["state"] == "done"

    after = client.get("/jobs/1", headers={"X-Profile-Id": VISITOR_A}).json()
    assert after["components"]["semantic_fit"] is None
    assert [s["canonical"] for s in after["components"]["matched_skills"]] == ["NumPy", "Python"]

    with factory() as db:
        owner = db.scalar(select(Profile).where(Profile.user_id == DEFAULT_PROFILE_USER_ID))
        assert owner is not None
        assert db.query(Match).filter_by(profile_id=owner.id).count() == 0


def test_visitor_skill_cap_enforced_at_100(
    visitor_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = visitor_client
    too_many = client.put(
        "/profile",
        headers={"X-Profile-Id": VISITOR_A},
        json={"skills": [{"canonical": f"Custom{i}"} for i in range(101)]},
    )
    at_limit = client.put(
        "/profile",
        headers={"X-Profile-Id": VISITOR_A},
        json={"skills": [{"canonical": f"Custom{i}"} for i in range(100)]},
    )
    assert too_many.status_code == 422
    assert at_limit.status_code == 200


def test_profile_per_ip_daily_cap_returns_429(
    visitor_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = visitor_client
    assert client.get("/profile", headers={"X-Profile-Id": VISITOR_A}).status_code == 200
    assert client.get("/profile", headers={"X-Profile-Id": VISITOR_B}).status_code == 200
    third = client.get("/profile", headers={"X-Profile-Id": VISITOR_C})
    assert third.status_code == 429


def test_inactive_visitor_cleanup_preserves_owner_and_active_visitors(
    visitor_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, factory = visitor_client
    assert client.get("/profile", headers={"X-Profile-Id": VISITOR_A}).status_code == 200
    assert client.get("/profile", headers={"X-Profile-Id": VISITOR_B}).status_code == 200
    assert (
        client.post(
            "/applications",
            headers={"X-Profile-Id": VISITOR_A},
            json={"job_id": 1},
        ).status_code
        == 201
    )

    with factory() as db:
        visitor_a = db.scalar(select(Profile).where(Profile.user_id == VISITOR_A))
        assert visitor_a is not None
        visitor_a.last_active_at = datetime.now(UTC) - timedelta(days=15)
        db.commit()

        deleted = cleanup_inactive_visitor_profiles(db, ttl_days=14)
        assert deleted == 1
        assert db.scalar(select(Profile).where(Profile.user_id == VISITOR_A)) is None
        assert db.scalar(select(Profile).where(Profile.user_id == VISITOR_B)) is not None
        assert db.scalar(select(Profile).where(Profile.user_id == DEFAULT_PROFILE_USER_ID))
        assert db.query(Application).count() == 0


def test_onboarding_sample_profile_and_reset(
    visitor_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = visitor_client
    initial = client.get("/profile", headers={"X-Profile-Id": VISITOR_A}).json()
    assert initial["skills"] == []

    sampled = client.post("/profile/sample", headers={"X-Profile-Id": VISITOR_A})
    assert sampled.status_code == 200
    assert [s["canonical"] for s in sampled.json()["skills"]] == ["Python", "SQL"]
    status_after_sample = client.get("/matches/status", headers={"X-Profile-Id": VISITOR_A})
    assert status_after_sample.json()["state"] == "done"

    reset = client.post("/profile/reset", headers={"X-Profile-Id": VISITOR_A})
    assert reset.status_code == 200
    assert reset.json()["skills"] == []
    status_after_reset = client.get("/matches/status", headers={"X-Profile-Id": VISITOR_A})
    assert status_after_reset.json()["state"] == "idle"
