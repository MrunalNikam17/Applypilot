"""Tests for resume parsing and profile endpoints."""

from __future__ import annotations

from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.main import create_app
from app.db.base import Base
from app.db.models import Profile
from app.db.session import get_db
from app.profile.parser import (
    MAX_RESUME_PDF_BYTES,
    ProfileParseError,
    ProfileParser,
    ResumeParseError,
    ResumeTooLargeError,
    extract_pdf_text,
    split_resume_sections,
)
from app.profile.schema import ProfileSchema, ProfileSkillSchema


def _text_pdf(text: str) -> bytes:
    """Build a minimal one-page PDF containing simple Helvetica text."""
    escaped_lines = [
        line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        for line in text.splitlines()
    ]
    content = "\n".join(
        f"BT /F1 12 Tf 72 {720 - index * 16} Td ({line}) Tj ET"
        for index, line in enumerate(escaped_lines)
    ).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        (
            f"<< /Length {len(content)} >>\nstream\n".encode()
            + content
            + b"\nendstream"
        ),
    ]
    pdf = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref_offset = len(pdf)
    pdf.extend(f"xref\n0 {len(objects) + 1}\n".encode())
    pdf.extend(b"0000000000 65535 f \n")
    for offset in offsets:
        pdf.extend(f"{offset:010d} 00000 n \n".encode())
    pdf.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n".encode()
    )
    return bytes(pdf)


@pytest.fixture
def api_client() -> Generator[TestClient, None, None]:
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
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()
    engine.dispose()


def test_split_resume_sections_handles_common_heading_aliases() -> None:
    sections = split_resume_sections(
        "A short intro\nEducation:\nIIIT Vadodara\nWork Experience\nReliance\n"
        "Technical Skills:\nPython, FastAPI\nPersonal Projects:\nRateLimitr"
    )
    assert sections == {
        "education": "IIIT Vadodara",
        "experience": "Reliance",
        "skills": "Python, FastAPI",
        "projects": "RateLimitr",
    }


def test_rule_parser_extracts_skills_without_verification_flag() -> None:
    parsed = ProfileParser().parse_rule_based(
        "Skills\nPython, FastAPI\nProjects\nBuilt APIs with Python and FastAPI."
    )
    skills = {skill.canonical: skill for skill in parsed.skills}
    assert {"Python", "FastAPI"} <= skills.keys()
    assert not hasattr(skills["Python"], "verification_status")
    assert all(not skill.evidence_refs for skill in skills.values())


def test_profile_schema_accepts_free_text_evidence_notes_without_matching_ids() -> None:
    profile = ProfileSchema(
        skills=[
            ProfileSkillSchema(canonical="Python", evidence_refs=["Built YouTubeRAG project"]),
            ProfileSkillSchema(canonical="NumPy", evidence_refs=[]),
        ]
    )
    assert len(profile.skills) == 2
    assert profile.skills[0].evidence_refs == ["Built YouTubeRAG project"]
    assert "verification_status" not in profile.skills[0].model_dump()


def test_extract_pdf_text_reads_text_based_resume() -> None:
    text = extract_pdf_text(_text_pdf("Skills\nPython and FastAPI"))
    assert "Python and FastAPI" in text


def test_extract_pdf_text_rejects_non_pdf_and_empty_text() -> None:
    with pytest.raises(ResumeParseError, match="not a PDF"):
        extract_pdf_text(b"not a pdf")
    with pytest.raises(ResumeParseError, match="no extractable text"):
        extract_pdf_text(_blank_pdf())


def _blank_pdf() -> bytes:
    """Build an empty-content PDF for the scanned/empty text validation case."""
    return _text_pdf("")


def test_extract_pdf_text_enforces_size_limit() -> None:
    with pytest.raises(ResumeTooLargeError, match="5 MB"):
        extract_pdf_text(b"%PDF-" + b"x" * MAX_RESUME_PDF_BYTES)


def test_parse_text_requires_configured_client_when_llm_is_requested() -> None:
    with pytest.raises(ProfileParseError, match="not configured"):
        import asyncio

        asyncio.run(ProfileParser().parse_text("Skills\nPython", use_llm=True))


def test_parse_text_uses_optional_llm_for_structured_extraction() -> None:
    import asyncio

    class ConfiguredLLM:
        is_configured = True

        async def complete_json(self, **kwargs: object) -> ProfileSchema:
            del kwargs
            return ProfileSchema(
                experience=[
                    {"id": "experience_1", "company": "Example", "role": "Engineer"}
                ]
            )

    parsed = asyncio.run(
        ProfileParser(llm_client=ConfiguredLLM()).parse_text(
            "Work Experience\nExample — Engineer",
            use_llm=True,
        )
    )
    assert parsed.experience[0].company == "Example"
    assert parsed.sections["experience"] == "Example — Engineer"


def test_get_profile_returns_not_found_when_missing(api_client: TestClient) -> None:
    response = api_client.get("/profile")
    assert response.status_code == 404


def test_put_json_profile_then_get_profile(api_client: TestClient) -> None:
    payload = {
        "experience": [{"id": "experience_1", "company": "Example", "role": "Engineer"}],
        "skills": [
            {
                "canonical": "Python",
                "evidence_refs": ["Used in backend internship"],
            }
        ],
    }
    put_response = api_client.put("/profile", json=payload)
    get_response = api_client.get("/profile")
    assert put_response.status_code == 200
    assert get_response.status_code == 200
    assert get_response.json()["skills"][0]["evidence_refs"] == ["Used in backend internship"]
    assert "verification_status" not in get_response.json()["skills"][0]


def test_put_pdf_profile_extracts_and_stores_resume(api_client: TestClient) -> None:
    response = api_client.put(
        "/profile",
        content=_text_pdf("Skills\nPython"),
        headers={"content-type": "application/pdf"},
    )
    assert response.status_code == 200
    assert "verification_status" not in response.json()["skills"][0]


def test_put_profile_rejects_unsupported_content_type(api_client: TestClient) -> None:
    response = api_client.put("/profile", content=b"data", headers={"content-type": "text/plain"})
    assert response.status_code == 415


def test_put_pdf_rejects_content_length_over_5_mb(api_client: TestClient) -> None:
    response = api_client.put(
        "/profile",
        content=b"x",
        headers={
            "content-type": "application/pdf",
            "content-length": "5242881",
        },
    )
    assert response.status_code == 413


def test_put_profile_rejects_invalid_json_schema(api_client: TestClient) -> None:
    response = api_client.put(
        "/profile",
        json={"skills": [{"canonical": "", "evidence_refs": []}]},
    )
    assert response.status_code == 422


def test_put_pdf_requires_llm_configuration_when_enabled(
    api_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.profile.routes as profile_routes

    class UnconfiguredLLMClient:
        is_configured = False

    monkeypatch.setattr(profile_routes, "LLMClient", UnconfiguredLLMClient)
    response = api_client.put(
        "/profile?use_llm=true",
        content=_text_pdf("Skills\nPython"),
        headers={"content-type": "application/pdf"},
    )
    assert response.status_code == 503


def test_pdf_put_persists_raw_text(api_client: TestClient) -> None:
    response = api_client.put(
        "/profile",
        content=_text_pdf("Skills\nPython"),
        headers={"content-type": "application/pdf"},
    )
    assert response.status_code == 200
    db = next(api_client.app.dependency_overrides[get_db]())
    try:
        profile = db.scalar(select(Profile))
        assert profile is not None
        assert "Python" in profile.raw_resume_text
    finally:
        db.close()


def test_put_profile_normalizes_and_deduplicates_skills_and_marks_custom(
    api_client: TestClient,
) -> None:
    response = api_client.put(
        "/profile",
        json={
            "skills": [
                {"canonical": "numpy", "evidence_refs": ["notebook"]},
                {"canonical": "NumPy", "evidence_refs": []},
                {"canonical": "Numpy", "evidence_refs": ["ML project"]},
                {"canonical": "MyCustomTool", "evidence_refs": ["homework"]},
            ]
        },
    )
    assert response.status_code == 200
    skills = response.json()["skills"]
    assert len(skills) == 2
    assert skills[0]["canonical"] == "NumPy"
    assert skills[0]["is_custom"] is False
    assert skills[0]["evidence_refs"] == ["notebook", "ML project"]
    assert skills[1]["canonical"] == "MyCustomTool"
    assert skills[1]["is_custom"] is True


def test_put_profile_enforces_100_skill_cap(api_client: TestClient) -> None:
    response = api_client.put(
        "/profile",
        json={"skills": [{"canonical": f"CustomSkill{i}"} for i in range(101)]},
    )
    assert response.status_code == 422
    assert "100" in response.text


def test_get_profile_taxonomy_returns_canonical_skills_and_aliases(
    api_client: TestClient,
) -> None:
    response = api_client.get("/profile/taxonomy")
    assert response.status_code == 200
    payload = response.json()
    assert "NumPy" in payload["skills"]
    assert payload["aliases"]["numpy"] == "NumPy"
