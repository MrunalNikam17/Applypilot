"""Public-demo safety tests for rate limits, uploads, and profile editing."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import cast

import pytest
import scripts.seed_demo as seed_demo_module
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.api.main as main_module
import app.profile.routes as profile_routes
import app.profile.visitor as visitor_module
from app.core.config import Settings
from app.db.base import Base
from app.db.models import Profile
from app.db.session import get_db
from app.extraction.llm_client import LLMClient
from app.matching.explanations import generate_grounded_explanation_with_source
from app.profile.routes import DEFAULT_PROFILE_USER_ID

VISITOR_UUID = "11111111-1111-4111-8111-111111111111"


@pytest.fixture
def public_client(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[TestClient, None, None]:
    settings = Settings(
        _env_file=None,
        environment="production",
        public_demo=True,
        public_profile_editing_enabled=True,
        public_llm_enabled=False,
        rate_limit_requests_per_minute=20,
        rate_limit_per_profile_per_minute=20,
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
        db.add(
            Profile(
                user_id=DEFAULT_PROFILE_USER_ID,
                raw_resume_text="",
                is_owner=True,
                parsed_json={
                    "skills": [],
                    "sections": {},
                    "experience": [],
                    "projects": [],
                    "education": [],
                },
            )
        )
        db.commit()
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()
    engine.dispose()


def test_health_and_rate_limiting(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(
        _env_file=None,
        environment="production",
        public_demo=True,
        rate_limit_requests_per_minute=1,
        rate_limit_per_profile_per_minute=5,
        cors_allowed_origins="https://demo.example",
    )
    monkeypatch.setattr(main_module, "get_settings", lambda: settings)
    app = main_module.create_app()
    with TestClient(app) as client:
        first = client.get("/health")
        second = client.get("/health")
    assert first.status_code == 200
    assert second.status_code == 429
    assert "Too many requests" in second.text


def test_public_demo_allows_profile_scoped_writes_and_blocks_global_compute(
    public_client: TestClient,
) -> None:
    allowed = public_client.put(
        "/profile",
        headers={"X-Profile-Id": VISITOR_UUID},
        json={"skills": [], "sections": {}, "experience": [], "projects": [], "education": []},
    )
    blocked = public_client.post(
        "/matches/compute",
        headers={"X-Profile-Id": VISITOR_UUID},
    )
    assert allowed.status_code == 200
    assert blocked.status_code == 403


def test_public_demo_explanation_never_calls_llm() -> None:
    class UnexpectedLLM:
        is_configured = True

        async def complete_json(self, **kwargs: object) -> object:
            del kwargs
            raise AssertionError("Public demo must not call an LLM.")

    settings = Settings(
        _env_file=None,
        public_demo=True,
        public_llm_enabled=False,
    )
    result = asyncio.run(
        generate_grounded_explanation_with_source(
            {
                "matched_skills": [{"canonical": "Python", "required": True}],
                "missing_skills": [],
                "required_skill_coverage": 1.0,
                "level_fit": 0.8,
                "location_fit": 1.0,
            },
            {},
            llm_client=cast(LLMClient, UnexpectedLLM()),
            settings=settings,
        )
    )

    assert result[1] == "template"


def test_normal_demo_seed_does_not_load_embedding_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_load(*args: object, **kwargs: object) -> object:
        del args, kwargs
        raise AssertionError("Normal demo seeding must not load Sentence Transformers.")

    monkeypatch.setattr(seed_demo_module, "load_embedding_model", unexpected_load)
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as db:
        assert seed_demo_module.seed_demo(db) is True
    engine.dispose()


def test_profile_upload_is_pdf_only_and_bounded(public_client: TestClient) -> None:
    text_response = public_client.post(
        "/profile/resume",
        content=b"not a pdf",
        headers={"content-type": "text/plain", "X-Profile-Id": VISITOR_UUID},
    )
    oversized_response = public_client.post(
        "/profile/resume",
        content=b"x",
        headers={
            "content-type": "application/pdf",
            "content-length": "5242881",
            "X-Profile-Id": VISITOR_UUID,
        },
    )
    assert text_response.status_code == 415
    assert oversized_response.status_code == 413
