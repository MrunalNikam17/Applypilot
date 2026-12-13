"""Configurable SQL hard filters used before hybrid job retrieval."""

from __future__ import annotations

import re
from typing import Literal

from sqlalchemy import and_, case, or_, true
from sqlalchemy.sql.elements import ColumnElement

from app.core.config import Settings, get_settings
from app.db.models import Job

LocationBucket = Literal["all", "india", "remote", "outside_india_onsite", "global"]

_INDIA_LOCATION_TERMS = (
    "india",
    "bengaluru",
    "bangalore",
    "hyderabad",
    "pune",
    "mumbai",
    "delhi",
    "gurgaon",
    "gurugram",
    "noida",
    "chennai",
)
_SWE_TITLE_PATTERN = re.compile(
    r"\b(?:software engineer|software developer|software development engineer|swe|sde)\b",
    re.IGNORECASE,
)
_EXCLUDED_SWE_TITLE_PATTERN = re.compile(
    r"\b(?:security|devops|mobile|hardware|firmware|chip|silicon|embedded)\b",
    re.IGNORECASE,
)


def classify_job_location(location: str | None, remote_type: str) -> str:
    """Classify a job for soft match scoring using the hard-filter bucket order."""
    location_text = (location or "").casefold()
    if any(term in location_text for term in _INDIA_LOCATION_TERMS):
        return "india"
    if remote_type == "remote":
        return "remote"
    return "outside_india_onsite"


def normalize_location_bucket(bucket: str) -> str:
    """Map the legacy persisted/configuration bucket to its current name."""
    return "outside_india_onsite" if bucket == "global" else bucket


def target_domains(settings: Settings | None = None) -> tuple[str, ...]:
    """Parse configured domain allowlist; an empty value disables the domain filter."""
    config = settings or get_settings()
    return tuple(
        domain.strip().casefold()
        for domain in config.retrieval_target_domains.split(",")
        if domain.strip()
    )


def is_swe_titled_other_job(title: str) -> bool:
    """Keep SWE titles misclassified as `other`, except explicit excluded specialties."""
    return bool(_SWE_TITLE_PATTERN.search(title)) and not bool(
        _EXCLUDED_SWE_TITLE_PATTERN.search(title)
    )


def is_target_domain_included(
    domain: str,
    title: str,
    domains: tuple[str, ...],
) -> bool:
    """Return whether a title/domain pair passes the allowlist and SWE exception."""
    if not domains:
        return True
    if domain.casefold() in domains:
        return True
    return domain.casefold() == "other" and is_swe_titled_other_job(title)


def target_domain_clause(settings: Settings | None = None) -> ColumnElement[bool]:
    """Build the domain allowlist with a safe SWE-title exception for `other`."""
    domains = target_domains(settings)
    if not domains:
        return true()
    swe_titles = or_(
        Job.title.ilike("%software engineer%"),
        Job.title.ilike("%software developer%"),
        Job.title.ilike("%software development engineer%"),
        Job.title.ilike("SWE"),
        Job.title.ilike("SWE %"),
        Job.title.ilike("% SWE %"),
        Job.title.ilike("% SWE"),
        Job.title.ilike("SDE"),
        Job.title.ilike("SDE %"),
        Job.title.ilike("% SDE %"),
        Job.title.ilike("% SDE"),
    )
    excluded_title = or_(
        *(
            Job.title.ilike(f"%{term}%")
            for term in (
                "security",
                "devops",
                "dev ops",
                "mobile",
                "hardware",
                "firmware",
                "chip",
                "silicon",
                "embedded",
            )
        )
    )
    return or_(
        Job.domain.in_(domains),
        and_(Job.domain == "other", swe_titles, ~excluded_title),
    )


def _india_location_clause() -> ColumnElement[bool]:
    return or_(*(Job.location.ilike(f"%{term}%") for term in _INDIA_LOCATION_TERMS))


def _location_bucket_expression() -> ColumnElement[str]:
    return case(
        (_india_location_clause(), "india"),
        (Job.remote_type == "remote", "remote"),
        else_="outside_india_onsite",
    )


def _experience_clause(settings: Settings) -> ColumnElement[bool]:
    within_limit: ColumnElement[bool]
    if settings.retrieval_max_min_exp_years is None:
        within_limit = (
            true()
            if settings.retrieval_include_unknown_experience
            else Job.min_exp.is_not(None)
        )
    else:
        within_limit = Job.min_exp <= settings.retrieval_max_min_exp_years
        if settings.retrieval_include_unknown_experience:
            within_limit = or_(within_limit, Job.min_exp.is_(None))

    if not settings.retrieval_exclude_senior:
        return within_limit

    senior_exception = and_(
        Job.seniority == "senior",
        Job.min_exp.is_not(None),
        Job.min_exp <= settings.retrieval_senior_min_exp_override,
    )
    ordinary_experience = and_(Job.seniority != "senior", within_limit)
    return or_(senior_exception, ordinary_experience)


def build_hard_filters(
    settings: Settings | None = None,
    *,
    location_bucket: LocationBucket | None = None,
    domain_filter: bool = True,
) -> list[ColumnElement[bool]]:
    """Build TECH, location, and experience predicates from retrieval settings."""
    config = settings or get_settings()
    selected_location = location_bucket or config.retrieval_location_bucket
    conditions: list[ColumnElement[bool]] = []

    if config.retrieval_tech_only:
        conditions.append(Job.is_tech.is_(True))
    if domain_filter:
        conditions.append(target_domain_clause(config))
    normalized_location = normalize_location_bucket(selected_location)
    if normalized_location != "all":
        conditions.append(_location_bucket_expression() == normalized_location)
    if config.retrieval_exclude_staff:
        conditions.append(Job.seniority != "staff")
    conditions.append(_experience_clause(config))
    return conditions
