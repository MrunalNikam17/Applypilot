"""Tests proving ingestion idempotency, deduplication, dual-source job_skills, and reporting."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import respx
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.base import Base
from app.db.models import IngestionRun, Job, JobSkill, Label, Profile
from app.extraction.jd_extractor import (
    HybridExtractionResult,
    HybridJDExtractor,
    JDExtractionSchema,
)
from app.extraction.llm_client import LLMClient
from app.extraction.taxonomy import SkillNormalizer
from app.ingestion.connectors import GreenhouseConnector, LeverConnector
from app.ingestion.pipeline import IngestionPipeline, upsert_job_with_skills
from app.ingestion.schemas import NormalizedJob, compute_dedupe_hash

FIXTURES_DIR = Path(__file__).parent / "fixtures"
REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

from app.profile.routes import DEFAULT_PROFILE_USER_ID  # noqa: E402
from data_quality_report import build_quality_report  # noqa: E402


@pytest.mark.integration
@pytest.mark.asyncio
async def test_postgres_upsert_does_not_grow_job_skills_on_repeat() -> None:
    engine = create_engine(get_settings().database_url)
    if engine.dialect.name != "postgresql":
        engine.dispose()
        pytest.skip("This integration test requires PostgreSQL.")

    normalizer = SkillNormalizer.from_yaml()
    extractor = HybridJDExtractor(normalizer=normalizer)
    identifier = uuid4().hex
    job = NormalizedJob(
        source="integration_test",
        external_id=identifier,
        company=f"ApplyPilot Integration {identifier}",
        title="Data Engineer",
        description_raw="Build data systems with Python and SQL.",
        location="Bengaluru, India",
        remote_type="onsite",
        role_type="sde",
        seniority="mid",
        domain="data",
        url=f"https://example.invalid/jobs/{identifier}",
        dedupe_hash=compute_dedupe_hash(
            f"ApplyPilot Integration {identifier}", "Data Engineer", "Bengaluru, India"
        ),
    )
    extraction = await extractor.extract(
        title=job.title,
        description=job.description_raw,
        location=job.location,
        use_llm=False,
    )

    try:
        with Session(engine) as db:
            before = db.scalar(select(func.count(JobSkill.id))) or 0
            first_job, first_status = upsert_job_with_skills(db, job, extraction)
            assert first_job is not None
            assert first_status == "inserted"
            db.flush()
            after_first = db.scalar(select(func.count(JobSkill.id))) or 0
            _, second_status = upsert_job_with_skills(db, job, extraction)
            db.flush()
            after_second = db.scalar(select(func.count(JobSkill.id))) or 0

            assert second_status == "updated"
            assert after_first > before
            assert after_second == after_first
            db.rollback()
    finally:
        engine.dispose()


def test_non_tech_upsert_ignores_llm_sde_role_type() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    identifier = uuid4().hex
    job = NormalizedJob(
        source="unit_test",
        external_id=identifier,
        company="Example",
        title="Technical Recruiter",
        description_raw="Recruit engineers and coordinate interviews.",
        location="New York",
        role_type="other",
        url=f"https://example.invalid/jobs/{identifier}",
        dedupe_hash=compute_dedupe_hash("Example", "Technical Recruiter", "New York"),
    )
    extraction = HybridExtractionResult(
        rule_extraction=JDExtractionSchema(role_type="other"),
        llm_extraction=JDExtractionSchema(role_type="sde"),
    )

    with Session(engine) as db:
        stored, status = upsert_job_with_skills(db, job, extraction)

        assert status == "inserted"
        assert stored is not None
        assert stored.is_tech is False
        assert stored.role_type == "other"

    engine.dispose()


@pytest.mark.asyncio
async def test_ingestion_is_idempotent_on_repeated_runs() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    gh_payload = json.loads((FIXTURES_DIR / "greenhouse_jobs.json").read_text(encoding="utf-8"))
    lev_payload = json.loads((FIXTURES_DIR / "lever_jobs.json").read_text(encoding="utf-8"))
    gh_payload["jobs"][1].update(
        {
            "title": "Data Engineer",
            "departments": [{"name": "Engineering"}],
            "content": "<p>Build data systems with Python and SQL.</p>",
        }
    )
    lev_payload[0]["categories"]["location"] = "London"
    lev_payload[0]["workplaceType"] = "onsite"
    lev_payload[1].update(
        {
            "text": "Data Engineer",
            "categories": {"department": "Engineering", "location": "London"},
            "descriptionPlain": "Build data systems with Python and SQL.",
        }
    )
    llm_json = json.dumps(
        {
            "required_skills": ["python", "pytorch", "fastapi", "pgvector"],
            "nice_to_have_skills": ["langgraph", "docker"],
            "min_exp": 0,
            "max_exp": 1,
            "role_type": "intern",
            "location": "Bengaluru, India",
            "remote_type": "unknown",
        }
    )

    norm = SkillNormalizer.from_yaml()
    llm_client = LLMClient(
        base_url="https://api.groq.com/openai/v1",
        api_key="test-key",
        default_model="llama-3.1-8b-instant",
        max_retries=0,
    )
    extractor = HybridJDExtractor(normalizer=norm, llm_client=llm_client)

    with Session(engine) as db:
        pipeline = IngestionPipeline(db, normalizer=norm, extractor=extractor)
        connectors = [
            GreenhouseConnector("acme", "Acme AI"),
            LeverConnector("acme", "Acme Corp"),
        ]

        with respx.mock() as mock:
            mock.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs").mock(
                return_value=httpx.Response(200, json=gh_payload)
            )
            mock.get("https://api.lever.co/v0/postings/acme").mock(
                return_value=httpx.Response(200, json=lev_payload)
            )
            mock.post("https://api.groq.com/openai/v1/chat/completions").mock(
                return_value=httpx.Response(
                    200,
                    json={"choices": [{"message": {"content": llm_json}}]},
                )
            )

            first = await pipeline.run(connectors, limit=1, use_llm=True)
            second = await pipeline.run(connectors, limit=1, use_llm=True)

        assert first.total_inserted == 2
        assert first.total_updated == 0
        assert first.total_fetched == 4
        assert first.total_skipped == 2
        assert first.total_failed == 0
        assert first.by_source["greenhouse"].inserted_count == 1
        assert first.by_source["lever"].inserted_count == 1
        assert first.by_source["greenhouse"].skipped_count == 1
        assert first.by_source["lever"].skipped_count == 1
        assert first.total_skipped_limit == 2
        assert first.total_skipped_duplicate == 0

        # Second run updates existing jobs in-place and inserts ZERO new rows
        assert second.total_inserted == 0
        assert second.total_updated == 2
        assert second.total_skipped == 2

        latest_runs = db.scalars(
            select(IngestionRun).order_by(IngestionRun.id.desc()).limit(2)
        ).all()
        assert {(run.source, run.skipped_count, run.failed_count) for run in latest_runs} == {
            ("greenhouse", 1, 0),
            ("lever", 1, 0),
        }

        total_jobs = db.scalar(select(func.count(Job.id)))
        assert total_jobs == 2

        # Both 'rule' and 'llm' skill records are stored separately without duplicates
        rule_count = db.scalar(
            select(func.count(JobSkill.id)).where(JobSkill.source == "rule")
        )
        llm_count = db.scalar(
            select(func.count(JobSkill.id)).where(JobSkill.source == "llm")
        )
        assert (rule_count or 0) > 0
        assert (llm_count or 0) > 0

        profile = Profile(user_id=DEFAULT_PROFILE_USER_ID, raw_resume_text="", parsed_json={})
        db.add(profile)
        db.flush()
        labeled_job = db.scalars(select(Job).order_by(Job.id)).first()
        assert labeled_job is not None
        labeled_job.domain = "hardware"
        db.add(Label(profile_id=profile.id, job_id=labeled_job.id, relevance=1))

        report = build_quality_report(db)
        assert report["total_jobs"] == 2
        assert report["pct_with_skills"] == 100.0
        assert report["pct_with_rule_skills"] == 100.0
        assert report["pct_with_llm_skills"] == 100.0
        assert report["tech_jobs"] == 2
        assert report["pct_tech_jobs"] == 100.0
        assert report["tech_india_jobs"] == 1
        assert report["tech_remote_jobs"] == 0
        assert report["tech_global_only_jobs"] == 1
        assert report["target_domain_removed_tech_jobs"] == 1
        assert report["labeled_tech_jobs_outside_target_domains"] == 1
        assert report["tech_seniority_distribution"] == {"intern": 1, "senior": 1}
        assert report["total_skipped_limit_logged"] == 4
        assert report["total_skipped_duplicate_logged"] == 0


@pytest.mark.asyncio
async def test_resume_run_skips_a_completed_board() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    normalizer = SkillNormalizer.from_yaml()
    extractor = HybridJDExtractor(normalizer=normalizer)
    connector = GreenhouseConnector("resume-acme", "Resume Acme")
    payload = {
        "jobs": [
            {
                "id": 71,
                "title": "Software Engineer",
                "absolute_url": "https://boards.greenhouse.io/resume-acme/jobs/71",
                "location": {"name": "Remote"},
                "departments": [{"name": "Engineering"}],
                "content": "<p>Python and SQL.</p>",
            }
        ]
    }

    with Session(engine) as db:
        pipeline = IngestionPipeline(db, normalizer=normalizer, extractor=extractor)
        with respx.mock(assert_all_called=True) as mock:
            route = mock.get(
                "https://boards-api.greenhouse.io/v1/boards/resume-acme/jobs"
            ).mock(return_value=httpx.Response(200, json=payload))
            first = await pipeline.run(
                [connector], use_llm=False, run_id="resume-test", seed_taxonomy=False
            )
            second = await pipeline.run(
                [connector], use_llm=False, run_id="resume-test", seed_taxonomy=False
            )

        assert first.total_inserted == 1
        assert second.total_inserted == 1
        assert second.by_board["greenhouse:resume-acme"].status == "completed"
        assert route.call_count == 1
        assert db.scalar(select(func.count(Job.id))) == 1


@pytest.mark.asyncio
async def test_smart_llm_calls_prioritize_ai_roles_within_run_limit() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    payload = {
        "jobs": [
            {
                "id": 81,
                "title": "Operations Specialist",
                "absolute_url": "https://boards.greenhouse.io/smart-acme/jobs/81",
                "location": {"name": "New York"},
                "departments": [{"name": "Operations"}],
                "content": "<p>Python, SQL, Docker, Kubernetes, and AWS required.</p>",
            },
            {
                "id": 82,
                "title": "AI Engineer",
                "absolute_url": "https://boards.greenhouse.io/smart-acme/jobs/82",
                "location": {"name": "New York"},
                "departments": [{"name": "Engineering"}],
                "content": "<p>Python, SQL, Docker, Kubernetes, and AWS required.</p>",
            },
        ]
    }
    llm_json = json.dumps(
        {
            "required_skills": ["python"],
            "nice_to_have_skills": [],
            "min_exp": None,
            "max_exp": None,
            "role_type": "sde",
            "location": "New York",
            "remote_type": "onsite",
        }
    )
    normalizer = SkillNormalizer.from_yaml()
    llm_client = LLMClient(
        base_url="https://api.groq.com/openai/v1",
        api_key="test-key",
        default_model="llama-3.1-8b-instant",
        max_retries=0,
    )
    extractor = HybridJDExtractor(normalizer=normalizer, llm_client=llm_client)
    connector = GreenhouseConnector("smart-acme", "Smart Acme", filter_tech_roles=False)

    with Session(engine) as db:
        pipeline = IngestionPipeline(db, normalizer=normalizer, extractor=extractor)
        with respx.mock(assert_all_called=True) as mock:
            mock.get("https://boards-api.greenhouse.io/v1/boards/smart-acme/jobs").mock(
                return_value=httpx.Response(200, json=payload)
            )
            llm_route = mock.post(
                "https://api.groq.com/openai/v1/chat/completions"
            ).mock(
                return_value=httpx.Response(
                    200,
                    json={"choices": [{"message": {"content": llm_json}}]},
                )
            )
            summary = await pipeline.run(
                [connector],
                use_llm=True,
                llm_limit=1,
                smart_llm=True,
                run_id="smart-limit-test",
                seed_taxonomy=False,
            )

        assert summary.total_llm_success == 1
        assert summary.total_llm_skipped == 1
        assert summary.total_llm_calls == 1
        assert llm_route.call_count == 1


@pytest.mark.asyncio
async def test_cross_source_deduplication_via_dedupe_hash() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    gh_payload = {
        "jobs": [
            {
                "id": 9001,
                "title": "AI Engineer",
                "absolute_url": "https://boards.greenhouse.io/acme/jobs/9001",
                "location": {"name": "Bengaluru, India"},
                "departments": [{"name": "Engineering"}],
                "content": "<p>Python and PyTorch required.</p>",
            }
        ]
    }
    # Same company + title + location coming from Lever
    lev_payload = [
        {
            "id": "lev-9001",
            "text": "AI Engineer",
            "hostedUrl": "https://jobs.lever.co/acme/lev-9001",
            "categories": {"department": "Engineering", "location": "Bengaluru, India"},
            "descriptionPlain": "Python and PyTorch required.",
        }
    ]

    norm = SkillNormalizer.from_yaml()
    extractor = HybridJDExtractor(normalizer=norm, llm_client=None)

    with Session(engine) as db:
        pipeline = IngestionPipeline(db, normalizer=norm, extractor=extractor)
        connectors = [
            GreenhouseConnector("acme", "Acme"),
            LeverConnector("acme", "Acme"),
        ]
        with respx.mock() as mock:
            mock.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs").mock(
                return_value=httpx.Response(200, json=gh_payload)
            )
            mock.get("https://api.lever.co/v0/postings/acme").mock(
                return_value=httpx.Response(200, json=lev_payload)
            )
            summary = await pipeline.run(connectors, use_llm=False)

        assert summary.total_inserted == 1
        assert summary.total_duplicates == 1
        assert summary.total_skipped == 1
        assert summary.total_skipped_duplicate == 1
        assert db.scalar(select(func.count(Job.id))) == 1


@pytest.mark.asyncio
async def test_failed_connector_count_is_persisted_per_source() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    norm = SkillNormalizer.from_yaml()
    extractor = HybridJDExtractor(normalizer=norm, llm_client=None)

    with Session(engine) as db:
        pipeline = IngestionPipeline(db, normalizer=norm, extractor=extractor)
        connector = GreenhouseConnector("broken", "Broken Co")
        with respx.mock(assert_all_called=True) as mock:
            mock.get("https://boards-api.greenhouse.io/v1/boards/broken/jobs").mock(
                return_value=httpx.Response(404)
            )
            summary = await pipeline.run([connector], use_llm=False)

        assert summary.by_source["greenhouse"].failed_count == 1
        assert summary.total_failed == 1
        run = db.scalar(select(IngestionRun).where(IngestionRun.source == "greenhouse"))
        assert run is not None
        assert run.failed_count == 1
