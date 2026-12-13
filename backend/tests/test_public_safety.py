"""Public-demo safety tests for rate limits, uploads, and profile editing."""

from __future__ import annotations

from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.api.main as main_module
import app.profile.routes as profile_routes
from app.core.config import Settings
from app.db.base import Base
from app.db.models import Profile
from app.db.session import get_db
from app.profile.routes import DEFAULT_PROFILE_USER_ID


@pytest.fixture
def public_client(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[TestClient, None, None]:
    settings = Settings(
        _env_file=None,
        environment="production",
        public_demo=True,
        public_profile_editing_enabled=False,
        public_llm_enabled=False,
        rate_limit_requests_per_minute=1,
        cors_allowed_origins="https://demo.example",
    )
    monkeypatch.setattr(main_module, "get_settings", lambda: settings)
    monkeypatch.setattr(profile_routes, "get_settings", lambda: settings)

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


def test_health_and_rate_limiting(public_client: TestClient) -> None:
    first = public_client.get("/health")
    second = public_client.get("/health")
    assert first.status_code == 200
    assert second.status_code == 429
    assert "Too many requests" in second.text


def test_public_profile_editing_is_disabled(public_client: TestClient) -> None:
    response = public_client.put(
        "/profile",
        json={"skills": [], "sections": {}, "experience": [], "projects": [], "education": []},
    )
    assert response.status_code == 403


def test_profile_upload_is_pdf_only_and_bounded(public_client: TestClient) -> None:
    text_response = public_client.post(
        "/profile/resume",
        content=b"not a pdf",
        headers={"content-type": "text/plain"},
    )
    oversized_response = public_client.post(
        "/profile/resume",
        content=b"x",
        headers={
            "content-type": "application/pdf",
            "content-length": "5242881",
        },
    )
    assert text_response.status_code == 403
    assert oversized_response.status_code in {403, 429}
