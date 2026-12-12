"""Tests for skill-grounded LLM explanations and safe fallback behavior."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.base import Base
from app.db.models import Job, Match, Profile, SkillsTaxonomy
from app.matching.explanations import (
    ExplanationResponse,
    generate_grounded_explanation,
    generate_grounded_explanation_with_source,
    get_or_generate_match_explanation,
    validate_explanation,
)


def _taxonomy() -> dict[str, SkillsTaxonomy]:
    return {
        "Python": SkillsTaxonomy(canonical="Python", aliases=["py"], category="language"),
        "TensorFlow": SkillsTaxonomy(
            canonical="TensorFlow", aliases=["TF"], category="ml"
        ),
    }


def _components() -> dict[str, object]:
    return {
        "required_skill_coverage": 1.0,
        "nice_to_have_coverage": None,
        "level_fit": 0.8,
        "location_fit": 1.0,
        "matched_skills": [
            {
                "canonical": "Python",
                "profile_skill": "Python",
                "evidence_refs": ["autotriage"],
            }
        ],
        "missing_skills": [],
        "partial_matches": [],
    }


def test_explanation_validator_rejects_a_skill_not_in_components() -> None:
    issues = validate_explanation(
        "Python is documented in your profile. TensorFlow is also required for this role.",
        _components(),
        _taxonomy(),
    )

    assert any("TensorFlow" in issue for issue in issues)


def test_explanation_validator_accepts_allowed_alias_and_two_sentences() -> None:
    issues = validate_explanation(
        "Your py experience is documented in the project. The computed level fit is 0.8.",
        _components(),
        _taxonomy(),
    )

    assert issues == []


def test_explanation_validator_requires_two_or_three_sentences() -> None:
    issues = validate_explanation("Python is documented.", _components(), _taxonomy())
    assert any("2 or 3 sentences" in issue for issue in issues)


@pytest.mark.parametrize(
    "text",
    [
        "Node.js is listed. C++ is also listed.",
        "For e.g. Python is listed. It has evidence.",
        "I use Node.js and C++. For e.g. this is supported.",
    ],
)
def test_explanation_sentence_count_handles_technical_punctuation(text: str) -> None:
    assert not any(
        "2 or 3 sentences" in issue
        for issue in validate_explanation(text, _components(), _taxonomy())
    )


class FakeLLM:
    is_configured = True

    def __init__(self, outputs: list[str]) -> None:
        self.outputs = outputs
        self.calls = 0

    async def complete_json(self, **kwargs: object) -> ExplanationResponse:
        response_model = kwargs["response_model"]
        self.calls += 1
        return response_model(explanation=self.outputs.pop(0))


def test_explanation_retries_once_after_validator_rejection() -> None:
    llm = FakeLLM(
        [
            "Python is documented in your profile. TensorFlow is required.",
            "Python is documented in the project. The recorded level fit is 0.8.",
        ]
    )

    result = asyncio.run(
        generate_grounded_explanation(
            _components(),
            _taxonomy(),
            llm_client=llm,
            settings=Settings(_env_file=None),
        )
    )

    assert llm.calls == 2
    assert "TensorFlow" not in result


def test_explanation_falls_back_to_two_sentence_template_after_two_rejections() -> None:
    llm = FakeLLM(
        [
            "TensorFlow is relevant. Python is documented.",
            "TensorFlow is needed. Python is documented.",
        ]
    )

    result = asyncio.run(
        generate_grounded_explanation(
            _components(),
            _taxonomy(),
            llm_client=llm,
            settings=Settings(_env_file=None),
        )
    )

    assert llm.calls == 2
    assert "Python" in result
    assert "TensorFlow" not in result
    assert len(result.split(". ")) == 2


def test_unconfigured_explanation_uses_template_without_llm_call() -> None:
    class UnconfiguredLLM:
        is_configured = False

    result = asyncio.run(
        generate_grounded_explanation(
            _components(),
            _taxonomy(),
            llm_client=UnconfiguredLLM(),
            settings=Settings(_env_file=None),
        )
    )

    assert "Python" in result
    assert "autotriage" in result
    result_with_source = asyncio.run(
        generate_grounded_explanation_with_source(
            _components(),
            _taxonomy(),
            llm_client=UnconfiguredLLM(),
            settings=Settings(_env_file=None),
        )
    )
    assert result_with_source[1] == "template"


def test_match_explanation_is_cached_on_the_versioned_match_row() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    llm = FakeLLM(
        ["Python is documented in the project. The computed level fit is 0.8."]
    )
    with Session(engine, expire_on_commit=False) as db:
        profile = Profile(user_id="profile", raw_resume_text="", parsed_json={})
        job = Job(
            source="test",
            external_id="1",
            company="Example",
            title="Engineer",
            description_raw="",
            is_tech=True,
            remote_type="onsite",
            role_type="sde",
            seniority="mid",
            domain="backend",
            url="https://example.test/1",
            dedupe_hash="1",
        )
        db.add_all([profile, job])
        db.flush()
        match = Match(
            profile_id=profile.id,
            job_id=job.id,
            score=80.0,
            components_json=_components(),
            explanation="",
            weights_version="v1",
            profile_hash="profile-hash",
        )
        db.add(match)
        db.commit()

        first = asyncio.run(
            get_or_generate_match_explanation(db, match, _taxonomy(), llm_client=llm)
        )
        second = asyncio.run(
            get_or_generate_match_explanation(db, match, _taxonomy(), llm_client=llm)
        )

    assert first == second
    assert llm.calls == 1
    assert match.explanation_source == "llm"
