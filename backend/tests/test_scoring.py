"""Focused tests for score components and job-centric skill coverage."""

from __future__ import annotations

import pytest

from app.core.config import Settings
from app.db.models import Job, SkillsTaxonomy
from app.matching.scoring import (
    ProfileSkillEvidence,
    clip_idf_weight,
    compute_level_fit,
    compute_location_fit,
    compute_skill_components,
    normalize_semantic_scores,
    weighted_coverage,
)


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)


def test_score_time_idf_is_clipped_without_mutating_the_raw_value() -> None:
    settings = _settings(match_idf_min_weight=0.5, match_idf_max_weight=3.0)
    raw_weight = 9.5

    assert clip_idf_weight(raw_weight, settings) == 3.0
    assert raw_weight == 9.5
    assert clip_idf_weight(0.1, settings) == 0.5


def test_required_coverage_uses_job_skill_weights_and_partial_credit() -> None:
    coverage = weighted_coverage(
        ["Python", "Redis"],
        {"Python": 1.0, "Redis": 0.5},
        {"Python": 2.0, "Redis": 1.0},
    )

    assert coverage == pytest.approx((2.0 + 0.5) / 3.0)


def test_coverage_is_null_when_job_has_no_extracted_required_skills() -> None:
    assert weighted_coverage([], {}, {}) is None


def test_skill_components_are_null_for_absent_required_or_nice_skills() -> None:
    result = compute_skill_components([], [], [], {}, {}, {})

    assert result["required_skill_coverage"] is None
    assert result["nice_to_have_coverage"] is None
    assert result["matched_skills"] == []


def test_alias_match_receives_full_credit_and_preserves_evidence() -> None:
    result = compute_skill_components(
        ["PostgreSQL"],
        [],
        [ProfileSkillEvidence("PostgreSQL", ("Postgres",), ("ratelimitr",))],
        {"PostgreSQL": SkillsTaxonomy(canonical="PostgreSQL", aliases=["Postgres"], category="db")},
        {},
        {"PostgreSQL": 1.0},
    )

    assert result["required_skill_coverage"] == 1.0
    assert result["matched_skills"][0]["match_type"] == "exact"
    assert result["matched_skills"][0]["evidence_refs"] == ["ratelimitr"]


def test_profile_source_term_can_match_a_job_canonical_as_alias() -> None:
    result = compute_skill_components(
        ["Microsoft SQL Server"],
        [],
        [ProfileSkillEvidence("SQL Server", ("Microsoft SQL Server",), ("experience",))],
        {},
        {},
        {"Microsoft SQL Server": 1.0},
    )

    assert result["required_skill_coverage"] == 1.0
    assert result["matched_skills"][0]["match_type"] == "alias"


def test_semantic_skill_match_gets_partial_credit_only_above_threshold() -> None:
    result = compute_skill_components(
        ["Python"],
        [],
        [ProfileSkillEvidence("PyTorch", (), ("autotriage",))],
        {},
        {"Python": [1.0, 0.0], "PyTorch": [0.9, (1.0 - 0.9**2) ** 0.5]},
        {"Python": 1.0},
        _settings(match_skill_semantic_threshold=0.8),
    )

    partial = result["partial_matches"][0]
    assert partial["match_type"] == "semantic"
    assert partial["credit"] == pytest.approx(0.5)
    assert result["required_skill_coverage"] == pytest.approx(0.5)


def test_semantic_skill_below_threshold_remains_missing() -> None:
    result = compute_skill_components(
        ["Python"],
        [],
        [ProfileSkillEvidence("PyTorch", (), ())],
        {},
        {"Python": [1.0, 0.0], "PyTorch": [0.5, 0.5**0.5]},
        {"Python": 1.0},
        _settings(match_skill_semantic_threshold=0.8),
    )

    assert result["required_skill_coverage"] == 0.0
    assert result["missing_skills"][0]["canonical"] == "Python"


def test_semantic_scores_minmax_scale_and_constant_distribution_is_neutral() -> None:
    scaled = normalize_semantic_scores({1: -0.2, 2: 0.3, 3: None})
    constant = normalize_semantic_scores({1: 0.7, 2: 0.7})

    assert scaled == {1: 0.0, 2: 1.0, 3: None}
    assert constant == {1: 0.5, 2: 0.5}


def _job(
    *,
    min_exp: float | None,
    seniority: str,
    role_type: str = "sde",
    location: str | None = "Bengaluru, India",
    remote_type: str = "onsite",
) -> Job:
    return Job(
        source="test",
        external_id="1",
        company="Example",
        title="Engineer",
        description_raw="",
        location=location,
        is_tech=True,
        remote_type=remote_type,
        role_type=role_type,
        seniority=seniority,
        domain="backend",
        min_exp=min_exp,
        url="https://example.test/1",
        dedupe_hash="1",
    )


def test_level_fit_uses_experience_and_seniority_as_secondary_signal() -> None:
    senior = compute_level_fit(_job(min_exp=3.0, seniority="senior"))
    junior = compute_level_fit(_job(min_exp=1.0, seniority="junior"))

    assert senior == pytest.approx(0.35)
    assert junior > senior


def test_internship_is_a_soft_positive_signal_for_intern_roles() -> None:
    intern = compute_level_fit(_job(min_exp=2.0, seniority="intern", role_type="intern"))
    non_intern = compute_level_fit(
        _job(min_exp=2.0, seniority="intern", role_type="sde")
    )

    assert intern > non_intern


def test_location_fit_prefers_india_then_remote_then_global() -> None:
    india = compute_location_fit(_job(min_exp=None, seniority="mid"))
    remote = compute_location_fit(
        _job(min_exp=None, seniority="mid", location="United States", remote_type="remote")
    )
    global_only = compute_location_fit(
        _job(min_exp=None, seniority="mid", location="United States")
    )

    assert india == 1.0
    assert remote == 0.75
    assert global_only == 0.25
