"""Tests for deterministic rule extraction, LLM JSON validation, retries, and fallback."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from app.extraction.jd_extractor import HybridJDExtractor, JDExtractionSchema, RuleJDExtractor
from app.extraction.llm_client import LLMClient
from app.extraction.taxonomy import SkillNormalizer


def test_rule_extractor_splits_required_and_nice_to_have_and_experience() -> None:
    norm = SkillNormalizer.from_yaml()
    extractor = RuleJDExtractor(norm)

    desc = (
        "Requirements:\n"
        "- 2-4 years of experience building backend APIs in Python and FastAPI\n"
        "- Strong knowledge of PostgreSQL and pgvector\n\n"
        "Nice to Have:\n"
        "- Experience with LangGraph, Docker, and Kubernetes\n"
    )
    res = extractor.extract(
        title="Backend AI Engineer",
        description=desc,
        location="Bengaluru, India (Hybrid)",
    )

    assert res.min_exp == 2.0
    assert res.max_exp == 4.0
    assert res.role_type == "sde"
    assert res.remote_type == "hybrid"
    assert {"Python", "FastAPI", "PostgreSQL", "pgvector"} <= set(res.required_skills)
    assert {"LangGraph", "Docker", "Kubernetes"} <= set(res.nice_to_have_skills)
    assert "Python" not in res.nice_to_have_skills


def test_rule_extractor_intern_experience() -> None:
    norm = SkillNormalizer.from_yaml()
    extractor = RuleJDExtractor(norm)
    res = extractor.extract(
        title="ML Research Intern",
        description="Build RAG prototypes using PyTorch and FAISS.",
        location="Remote",
    )
    assert res.min_exp == 0.0
    assert res.max_exp == 0.0
    assert res.role_type == "intern"
    assert res.remote_type == "remote"


@pytest.mark.asyncio
async def test_llm_client_retries_on_429_and_validates_schema() -> None:
    client = LLMClient(
        base_url="https://api.groq.com/openai/v1",
        api_key="test-key",
        default_model="llama-3.1-8b-instant",
        max_retries=1,
    )
    valid_json = json.dumps(
        {
            "required_skills": ["python", "pytorch", "fastapi"],
            "nice_to_have_skills": ["docker"],
            "min_exp": 1,
            "max_exp": 3,
            "role_type": "sde",
            "location": "Bengaluru",
            "remote_type": "hybrid",
        }
    )

    with respx.mock(assert_all_called=True) as mock:
        route = mock.post("https://api.groq.com/openai/v1/chat/completions")
        route.side_effect = [
            httpx.Response(429, headers={"Retry-After": "0"}),
            httpx.Response(
                200,
                json={"choices": [{"message": {"content": valid_json}}]},
            ),
        ]
        result = await client.complete_json(
            system_prompt="extract",
            user_prompt="jd",
            response_model=JDExtractionSchema,
        )

    assert result.min_exp == 1.0
    assert result.max_exp == 3.0
    assert result.required_skills == ["python", "pytorch", "fastapi"]


@pytest.mark.asyncio
async def test_hybrid_extractor_falls_back_gracefully_on_llm_error() -> None:
    norm = SkillNormalizer.from_yaml()
    llm_client = LLMClient(
        base_url="https://api.groq.com/openai/v1",
        api_key="test-key",
        default_model="llama-3.1-8b-instant",
        max_retries=0,
    )
    hybrid = HybridJDExtractor(normalizer=norm, llm_client=llm_client)

    with respx.mock(assert_all_called=True) as mock:
        mock.post("https://api.groq.com/openai/v1/chat/completions").mock(
            return_value=httpx.Response(500)
        )
        result = await hybrid.extract(
            title="AI Engineer",
            description="Must know Python, PyTorch, and FastAPI. 1-2 years experience.",
            location="Remote",
            use_llm=True,
        )

    assert result.llm_extraction is None
    rule_skills = {r.skill_canonical for r in result.skill_records if r.source == "rule"}
    assert {"Python", "PyTorch", "FastAPI"} <= rule_skills
