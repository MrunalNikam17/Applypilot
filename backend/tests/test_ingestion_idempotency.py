"""Tests proving ingestion idempotency, deduplication, dual-source job_skills, and reporting."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.db.base import Base
from app.db.models import Job, JobSkill
from app.extraction.jd_extractor import HybridJDExtractor
from app.extraction.llm_client import LLMClient
from app.extraction.taxonomy import SkillNormalizer
from app.ingestion.connectors import GreenhouseConnector, LeverConnector
from app.ingestion.pipeline import IngestionPipeline

FIXTURES_DIR = Path(__file__).parent / "fixtures"
REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

from data_quality_report import build_quality_report  # noqa: E402


@pytest.mark.asyncio
async def test_ingestion_is_idempotent_on_repeated_runs() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    gh_payload = json.loads((FIXTURES_DIR / "greenhouse_jobs.json").read_text(encoding="utf-8"))
    lev_payload = json.loads((FIXTURES_DIR / "lever_jobs.json").read_text(encoding="utf-8"))
    llm_json = json.dumps(
        {
            "required_skills": ["python", "pytorch", "fastapi", "pgvector"],
            "nice_to_have_skills": ["langgraph", "docker"],
            "min_exp": 0,
            "max_exp": 1,
            "role_type": "intern",
            "location": "Bengaluru, India",
            "remote_type": "hybrid",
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

            first = await pipeline.run(connectors, use_llm=True)
            second = await pipeline.run(connectors, use_llm=True)

        assert first.total_inserted == 2
        assert first.total_updated == 0

        # Second run updates existing jobs in-place and inserts ZERO new rows
        assert second.total_inserted == 0
        assert second.total_updated == 2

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

        report = build_quality_report(db)
        assert report["total_jobs"] == 2
        assert report["pct_with_skills"] == 100.0
        assert report["pct_with_rule_skills"] == 100.0
        assert report["pct_with_llm_skills"] == 100.0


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
        assert db.scalar(select(func.count(Job.id))) == 1
