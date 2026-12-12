"""Tests for configurable TECH, location, and experience retrieval filters."""

from __future__ import annotations

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.base import Base
from app.db.models import Job
from app.matching.filters import (
    build_hard_filters,
    is_target_domain_included,
)


def _settings(**overrides: object) -> Settings:
    defaults: dict[str, object] = {
        "retrieval_tech_only": True,
        "retrieval_location_bucket": "all",
        "retrieval_target_domains": "ai_ml,data,backend,fullstack",
        "retrieval_max_min_exp_years": 2.0,
        "retrieval_include_unknown_experience": True,
        "retrieval_exclude_staff": True,
        "retrieval_exclude_senior": True,
        "retrieval_senior_min_exp_override": 3.0,
    }
    return Settings(_env_file=None, **(defaults | overrides))


def _job(
    external_id: str,
    *,
    is_tech: bool = True,
    location: str | None = "United States",
    remote_type: str = "onsite",
    seniority: str = "mid",
    min_exp: float | None = 2.0,
    domain: str = "backend",
    title: str = "Engineer",
) -> Job:
    return Job(
        source="test",
        external_id=external_id,
        company="Example",
        title=title,
        description_raw="",
        location=location,
        is_tech=is_tech,
        remote_type=remote_type,
        role_type="sde" if is_tech else "other",
        seniority=seniority,
        domain=domain,
        min_exp=min_exp,
        url=f"https://example.test/{external_id}",
        dedupe_hash=external_id,
    )


def test_default_filters_apply_tech_experience_and_seniority_gates() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all(
            [
                _job("within", min_exp=2.0),
                _job("unknown", min_exp=None),
                _job("too-much", min_exp=2.1),
                _job("senior-override", seniority="senior", min_exp=3.0),
                _job("senior-too-much", seniority="senior", min_exp=3.1),
                _job("staff", seniority="staff", min_exp=0.0),
                _job("non-tech", is_tech=False),
            ]
        )
        db.commit()
        found = set(
            db.scalars(
                select(Job.external_id).where(
                    *build_hard_filters(_settings())
                )
            ).all()
        )

    assert found == {"within", "unknown", "senior-override"}


def test_location_buckets_distinguish_india_remote_and_outside_india_onsite() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all(
            [
                _job("india", location="Bengaluru, India", remote_type="onsite"),
                _job("india-remote", location="Remote, India", remote_type="remote"),
                _job("remote", location="United States", remote_type="remote"),
                _job(
                    "outside-onsite",
                    location="United States",
                    remote_type="onsite",
                    domain="backend",
                ),
            ]
        )
        db.commit()
        india = set(
            db.scalars(
                select(Job.external_id).where(
                    *build_hard_filters(_settings(), location_bucket="india")
                )
            ).all()
        )
        remote = set(
            db.scalars(
                select(Job.external_id).where(
                    *build_hard_filters(_settings(), location_bucket="remote")
                )
            ).all()
        )
        global_only = set(
            db.scalars(
                select(Job.external_id).where(
                    *build_hard_filters(
                        _settings(), location_bucket="outside_india_onsite"
                    )
                )
            ).all()
        )
        legacy_global = set(
            db.scalars(
                select(Job.external_id).where(
                    *build_hard_filters(_settings(), location_bucket="global")
                )
            ).all()
        )

    assert india == {"india", "india-remote"}
    assert remote == {"remote"}
    assert global_only == {"outside-onsite"}
    assert legacy_global == global_only


def test_target_domain_filter_can_be_configured_or_disabled() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all(
            [
                _job("backend", domain="backend"),
                _job("security", domain="security"),
                _job("devops", domain="devops"),
                _job("mobile", domain="mobile"),
                _job("hardware", domain="hardware"),
                _job("other-swe", domain="other", title="Senior Software Engineer"),
                _job("other-sde", domain="other", title="SDE II"),
                _job("other-security-swe", domain="other", title="Software Engineer, Security"),
                _job("other-data", domain="other", title="Data Scientist"),
            ]
        )
        db.commit()
        default_domains = set(
            db.scalars(select(Job.external_id).where(*build_hard_filters(_settings()))).all()
        )
        enabled_security = set(
            db.scalars(
                select(Job.external_id).where(
                    *build_hard_filters(
                        _settings(retrieval_target_domains="backend,security")
                    )
                )
            ).all()
        )
        all_domains = set(
            db.scalars(
                select(Job.external_id).where(
                    *build_hard_filters(_settings(retrieval_target_domains=""))
                )
            ).all()
        )

    assert default_domains == {"backend", "other-swe", "other-sde"}
    assert enabled_security == {
        "backend",
        "security",
        "other-swe",
        "other-sde",
    }
    assert all_domains == {
        "backend",
        "security",
        "devops",
        "mobile",
        "hardware",
        "other-swe",
        "other-sde",
        "other-security-swe",
        "other-data",
    }


def test_swe_domain_exception_rejects_excluded_specialties() -> None:
    domains = ("ai_ml", "data", "backend", "fullstack")

    assert is_target_domain_included("other", "Software Engineer II", domains)
    assert not is_target_domain_included("other", "Software Engineer - Security", domains)
    assert not is_target_domain_included("other", "Data Scientist", domains)
    assert is_target_domain_included("security", "Security Engineer", ("security",))


def test_filter_settings_can_disable_default_restrictions() -> None:
    settings = _settings(
        retrieval_tech_only=False,
        retrieval_max_min_exp_years=None,
        retrieval_include_unknown_experience=False,
        retrieval_exclude_staff=False,
        retrieval_exclude_senior=False,
    )
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all(
            [
                _job("staff", seniority="staff", min_exp=10.0),
                _job("non-tech", is_tech=False, min_exp=10.0),
                _job("unknown", min_exp=None),
            ]
        )
        db.commit()
        found = set(
            db.scalars(
                select(Job.external_id).where(*build_hard_filters(settings))
            ).all()
        )
    assert found == {"staff", "non-tech"}
