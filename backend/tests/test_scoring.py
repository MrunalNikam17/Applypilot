"""Focused tests for score components and job-centric skill coverage."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.base import Base
from app.db.models import Job, Match, Profile, SkillsTaxonomy
from app.matching.presentation import match_band
from app.matching.scoring import (
    MatchComputation,
    ProfileSkillEvidence,
    calculate_match_score,
    calculate_weighted_score,
    clip_idf_weight,
    compute_level_fit,
    compute_location_fit,
    compute_skill_components,
    effective_weights_version,
    normalize_semantic_scores,
    persist_match_computations,
    weighted_coverage,
)


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)


def test_match_bands_use_coverage_thresholds() -> None:
    assert match_band(60.0) == "strong"
    assert match_band(59.99) == "moderate"
    assert match_band(30.0) == "moderate"
    assert match_band(29.99) == "low"
    assert match_band(None) == "insufficient_data"


def test_score_time_idf_is_clipped_without_mutating_the_raw_value() -> None:
    settings = _settings(match_idf_min_weight=0.5, match_idf_max_weight=3.0)
    raw_weight = 9.5

    assert clip_idf_weight(raw_weight, settings) == 3.0
    assert raw_weight == 9.5
    assert clip_idf_weight(0.1, settings) == 0.5


def test_semantic_skill_threshold_default_is_conservative() -> None:
    assert Settings(_env_file=None).match_skill_semantic_threshold == 0.95


def test_weighted_score_renormalizes_when_a_component_is_null() -> None:
    score = calculate_weighted_score(
        {
            "required_skill_coverage": 0.8,
            "nice_to_have_coverage": None,
            "semantic_fit": 0.5,
            "level_fit": 0.4,
            "location_fit": 1.0,
        }
    )

    assert score == pytest.approx(70.0)


def test_score_is_deterministic_for_identical_components_and_settings() -> None:
    components = {
        "required_skill_coverage": 0.7,
        "nice_to_have_coverage": 0.4,
        "semantic_fit": 0.9,
        "level_fit": 0.6,
        "location_fit": 1.0,
    }

    assert calculate_weighted_score(components) == calculate_weighted_score(components)


def test_display_match_score_uses_only_required_skill_coverage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    components = {
        "required_skill_coverage": 0.2,
        "nice_to_have_coverage": 1.0,
        "semantic_fit": 0.8,
        "level_fit": 1.0,
        "location_fit": 1.0,
    }

    monkeypatch.setattr(
        "app.matching.scoring._calibrate_skill_match",
        lambda raw_score, settings: raw_score * 100.0,
    )
    score = calculate_match_score(components)

    assert score == 20.0
    components["semantic_fit"] = 0.0
    components["nice_to_have_coverage"] = 0.0
    assert calculate_match_score(components) == 20.0


def test_display_score_is_null_without_required_skills() -> None:
    components = {
        "required_skill_coverage": None,
        "nice_to_have_coverage": 1.0,
        "semantic_fit": 1.0,
    }

    assert calculate_match_score(components) is None


def test_legacy_score_mode_preserves_full_component_scoring() -> None:
    components = {
        "required_skill_coverage": 0.2,
        "nice_to_have_coverage": 1.0,
        "semantic_fit": 0.8,
        "level_fit": 1.0,
        "location_fit": 1.0,
    }

    assert calculate_match_score(
        components,
        _settings(match_score_mode="legacy"),
    ) == calculate_weighted_score(components)


def test_effective_weights_version_changes_when_weights_change() -> None:
    baseline = effective_weights_version(_settings(match_score_mode="legacy"))
    changed = effective_weights_version(
        _settings(match_score_mode="legacy", match_required_skill_weight=0.4)
    )

    assert changed != baseline


@pytest.mark.parametrize(
    ("new_profile_hash", "new_weights_version"),
    [("new-profile-hash", "v1:hash"), ("profile-hash", "v2:hash")],
)
def test_match_cache_invalidates_when_profile_or_weights_version_changes(
    new_profile_hash: str,
    new_weights_version: str,
) -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        profile = Profile(user_id="cache-profile", raw_resume_text="", parsed_json={})
        job = _job(min_exp=1.0, seniority="junior")
        db.add_all([profile, job])
        db.flush()
        existing = Match(
            profile_id=profile.id,
            job_id=job.id,
            score=50.0,
            components_json={"level_fit": 0.5},
            explanation="Stale explanation.",
            weights_version="v1:hash",
            profile_hash="profile-hash",
        )
        db.add(existing)
        db.commit()
        result = MatchComputation(
            job_id=job.id,
            score=80.0,
            components={"level_fit": 0.8},
            profile_hash=new_profile_hash,
            weights_version=new_weights_version,
        )

        assert persist_match_computations(db, profile.id, [result]) == 1
        refreshed = db.get(Match, existing.id)

    assert refreshed is not None
    assert refreshed.explanation == ""
    assert refreshed.profile_hash == new_profile_hash
    assert refreshed.weights_version == new_weights_version


def test_match_cache_preserves_explanation_when_profile_and_version_are_unchanged() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        profile = Profile(user_id="cache-profile", raw_resume_text="", parsed_json={})
        job = _job(min_exp=1.0, seniority="junior")
        db.add_all([profile, job])
        db.flush()
        existing = Match(
            profile_id=profile.id,
            job_id=job.id,
            score=50.0,
            components_json={"level_fit": 0.5},
            explanation="Current explanation.",
            weights_version="v1:hash",
            profile_hash="profile-hash",
        )
        db.add(existing)
        db.commit()
        result = MatchComputation(
            job_id=job.id,
            score=80.0,
            components={"level_fit": 0.8},
            profile_hash="profile-hash",
            weights_version="v1:hash",
        )

        persist_match_computations(db, profile.id, [result])
        refreshed = db.get(Match, existing.id)

    assert refreshed is not None
    assert refreshed.explanation == "Current explanation."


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


def test_location_fit_prefers_india_then_remote_then_outside_india_onsite() -> None:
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
