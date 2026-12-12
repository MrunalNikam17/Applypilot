"""Fixture-based tests for all 5 legal job-board ingestion connectors."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import respx

from app.ingestion.base import fetch_json_with_backoff
from app.ingestion.connectors import (
    AdzunaConnector,
    AshbyConnector,
    GreenhouseConnector,
    LeverConnector,
    RemotiveConnector,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _load_fixture(name: str) -> object:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


@pytest.mark.asyncio
async def test_greenhouse_connector_normalizes_and_filters() -> None:
    payload = _load_fixture("greenhouse_jobs.json")
    connector = GreenhouseConnector(board_token="acme", company_name="Acme AI")

    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs").mock(
            return_value=httpx.Response(200, json=payload)
        )
        async with httpx.AsyncClient() as client:
            jobs = await connector.fetch_normalized(client)

    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "greenhouse"
    assert job.external_id == "acme:1001"
    assert job.company == "Acme AI"
    assert job.role_type == "intern"
    assert job.seniority == "intern"
    assert job.domain == "ai_ml"
    assert job.remote_type == "hybrid"
    assert "PyTorch" in job.description_raw
    assert "<p>" not in job.description_raw


@pytest.mark.asyncio
async def test_lever_connector_normalizes_and_tags_seniority() -> None:
    payload = _load_fixture("lever_jobs.json")
    connector = LeverConnector(board_slug="acme", company_name="Acme Corp")

    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://api.lever.co/v0/postings/acme").mock(
            return_value=httpx.Response(200, json=payload)
        )
        async with httpx.AsyncClient() as client:
            jobs = await connector.fetch_normalized(client)

    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "lever"
    assert job.external_id == "acme:lev-2001"
    assert job.remote_type == "remote"
    assert job.role_type == "sde"
    assert job.seniority == "senior"
    assert job.domain == "backend"
    assert "4-6 years" in job.description_raw
    assert "Kafka and Terraform" in job.description_raw


@pytest.mark.asyncio
async def test_ashby_connector_skips_unlisted_and_normalizes() -> None:
    payload = _load_fixture("ashby_jobs.json")
    connector = AshbyConnector(board_slug="acme", company_name="Acme Labs")

    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://api.ashbyhq.com/posting-api/job-board/acme").mock(
            return_value=httpx.Response(200, json=payload)
        )
        async with httpx.AsyncClient() as client:
            jobs = await connector.fetch_normalized(client)

    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "ashby"
    assert job.role_type == "research"
    assert job.domain == "ai_ml"
    assert job.remote_type == "hybrid"


@pytest.mark.asyncio
async def test_adzuna_connector_with_fixtures_and_missing_keys_skip() -> None:
    # Missing keys -> skips cleanly without making HTTP calls
    skipped = AdzunaConnector(app_id="", app_key="")
    async with httpx.AsyncClient() as client:
        assert await skipped.fetch_normalized(client) == []

    payload = _load_fixture("adzuna_jobs.json")
    connector = AdzunaConnector(
        app_id="demo-id",
        app_key="demo-key",
        country="in",
        queries=["data scientist"],
        max_pages=1,
    )
    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://api.adzuna.com/v1/api/jobs/in/search/1").mock(
            return_value=httpx.Response(200, json=payload)
        )
        async with httpx.AsyncClient() as client:
            jobs = await connector.fetch_normalized(client)

    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "adzuna"
    assert job.company == "FinTech India"
    assert job.seniority == "new_grad"
    assert job.domain == "data"


@pytest.mark.asyncio
async def test_remotive_connector_normalizes_remote_jobs() -> None:
    payload = _load_fixture("remotive_jobs.json")
    connector = RemotiveConnector(categories=["software-dev"])

    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://remotive.com/api/remote-jobs").mock(
            return_value=httpx.Response(200, json=payload)
        )
        async with httpx.AsyncClient() as client:
            jobs = await connector.fetch_normalized(client)

    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == "remotive"
    assert job.remote_type == "remote"
    assert job.role_type == "sde"
    assert job.domain == "fullstack"


@pytest.mark.asyncio
async def test_remotive_default_categories_query_all_tech_categories() -> None:
    connector = RemotiveConnector()
    payload = {"jobs": [{"id": 1, "title": "Software Engineer"}]}

    with respx.mock(assert_all_called=True) as mock:
        route = mock.get("https://remotive.com/api/remote-jobs").mock(
            return_value=httpx.Response(200, json=payload)
        )
        async with httpx.AsyncClient() as client:
            jobs = await connector.fetch_raw(client)

    assert [call.request.url.params["category"] for call in route.calls] == [
        "software-dev",
        "data",
        "devops",
        "ai-ml",
    ]
    assert len(jobs) == 1


@pytest.mark.asyncio
async def test_connector_fetch_retries_network_errors_with_exponential_backoff() -> None:
    with respx.mock(assert_all_called=True) as mock:
        route = mock.get("https://example.com/jobs")
        route.side_effect = [
            httpx.ConnectError("temporary network outage"),
            httpx.ConnectError("temporary network outage"),
            httpx.Response(200, json={"jobs": []}),
        ]
        with patch("app.ingestion.base.asyncio.sleep", new_callable=AsyncMock) as sleep:
            async with httpx.AsyncClient() as client:
                response = await fetch_json_with_backoff(
                    client, "https://example.com/jobs", max_retries=3
                )

    delays = [call.args[0] for call in sleep.await_args_list]
    assert response == {"jobs": []}
    assert route.call_count == 3
    assert len(delays) == 2
    assert delays[1] > delays[0]
