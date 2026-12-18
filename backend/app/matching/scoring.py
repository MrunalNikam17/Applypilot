"""Deterministic, component-based match scoring and persistence."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import (
    Job,
    JobSkill,
    Match,
    Profile,
    ProfileProjectEmbedding,
    ProfileSkill,
    SkillStats,
    SkillsTaxonomy,
)
from app.matching.embeddings import (
    embedding_fingerprint,
    profile_embedding_text,
    profile_project_text,
)
from app.matching.filters import classify_job_location
from app.profile.schema import ProfileSchema

_NORMALIZE_RE = re.compile(r"[^a-z0-9]+")
SKILL_MATCH_WEIGHTS = {
    "required_skill_coverage": 1.0,
}


@dataclass(frozen=True)
class ProfileSkillEvidence:
    """A profile skill, its recognized aliases, and supporting evidence IDs."""

    canonical: str
    aliases: tuple[str, ...]
    evidence_refs: tuple[str, ...]


@dataclass(frozen=True)
class MatchComputation:
    """A persisted match candidate with its deterministic component breakdown."""

    job_id: int
    score: float | None
    components: dict[str, Any]
    profile_hash: str
    weights_version: str


def normalize_skill_term(term: str) -> str:
    """Normalize punctuation and casing for canonical/alias identity matching."""
    return _NORMALIZE_RE.sub("", term.casefold())


def clip_idf_weight(raw_weight: float, settings: Settings | None = None) -> float:
    """Clip raw IDF at score time without modifying the stored source statistic."""
    config = settings or get_settings()
    if config.match_idf_min_weight > config.match_idf_max_weight:
        raise ValueError("The minimum IDF score weight cannot exceed the maximum.")
    if not math.isfinite(raw_weight):
        raise ValueError("IDF weights must be finite.")
    return min(config.match_idf_max_weight, max(config.match_idf_min_weight, raw_weight))


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    """Compute cosine similarity with explicit dimension and zero-vector handling."""
    if len(left) != len(right):
        raise ValueError("Embedding vectors must have equal dimensions.")
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    similarity = sum(a * b for a, b in zip(left, right, strict=True))
    return max(-1.0, min(1.0, similarity / (left_norm * right_norm)))


def weighted_coverage(
    job_skills: Sequence[str],
    matched_credits: Mapping[str, float],
    raw_idf_weights: Mapping[str, float],
    settings: Settings | None = None,
) -> float | None:
    """Compute coverage from the job's weighted skill set; no skills means null."""
    if not job_skills:
        return None
    config = settings or get_settings()
    denominator = 0.0
    numerator = 0.0
    for skill in sorted(set(job_skills)):
        if skill not in raw_idf_weights:
            raise ValueError(f"Missing raw IDF weight for skill: {skill}")
        weight = clip_idf_weight(raw_idf_weights[skill], config)
        denominator += weight
        numerator += weight * max(0.0, min(1.0, matched_credits.get(skill, 0.0)))
    if denominator == 0.0:
        raise ValueError("Coverage denominator must be positive.")
    return numerator / denominator


def normalize_semantic_scores(
    scores: Mapping[int, float | None],
) -> dict[int, float | None]:
    """Min-max scale observed candidate similarities; constant distributions are neutral."""
    observed = [score for score in scores.values() if score is not None]
    if not observed:
        return {job_id: None for job_id in scores}
    minimum = min(observed)
    maximum = max(observed)
    if math.isclose(minimum, maximum):
        return {job_id: (0.5 if score is not None else None) for job_id, score in scores.items()}
    width = maximum - minimum
    return {
        job_id: ((score - minimum) / width if score is not None else None)
        for job_id, score in scores.items()
    }


def component_weights(settings: Settings | None = None) -> dict[str, float]:
    """Load configured weights, optionally overriding them from a fitted version file."""
    config = settings or get_settings()
    weights = {
        "required_skill_coverage": config.match_required_skill_weight,
        "nice_to_have_coverage": config.match_nice_to_have_weight,
        "semantic_fit": config.match_semantic_weight,
        "level_fit": config.match_level_weight,
        "location_fit": config.match_location_weight,
    }
    if config.match_weights_file is None:
        return weights
    try:
        payload = json.loads(config.match_weights_file.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(
            f"Unable to read configured match weights file: {config.match_weights_file}"
        ) from exc
    except json.JSONDecodeError as exc:
        raise ValueError("Configured match weights file is not valid JSON.") from exc

    fitted = payload.get("component_weights")
    if not isinstance(fitted, dict):
        raise ValueError("Configured match weights file has no component_weights object.")
    if set(fitted) != set(weights):
        raise ValueError("Configured match weights file has an unexpected component set.")
    parsed = {name: float(value) for name, value in fitted.items()}
    if any(not math.isfinite(value) or value < 0.0 for value in parsed.values()):
        raise ValueError("Configured match weights must be finite and nonnegative.")
    if sum(parsed.values()) <= 0.0:
        raise ValueError("Configured match weights must have a positive sum.")
    return parsed


@lru_cache(maxsize=8)
def _read_skill_calibration(path: str, modified_ns: int) -> tuple[list[float], list[float]]:
    del modified_ns
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"Unable to read skill-match calibration: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError("Skill-match calibration file is not valid JSON.") from exc
    x_values = payload.get("x_thresholds")
    y_values = payload.get("y_thresholds")
    if (
        not isinstance(x_values, list)
        or not isinstance(y_values, list)
        or len(x_values) < 2
        or len(x_values) != len(y_values)
    ):
        raise ValueError("Skill-match calibration needs matching threshold lists.")
    x = [float(value) for value in x_values]
    y = [float(value) for value in y_values]
    if (
        any(not math.isfinite(value) or not 0.0 <= value <= 1.0 for value in x)
        or any(not math.isfinite(value) or not 0.0 <= value <= 2.0 for value in y)
        or x != sorted(x)
        or any(left >= right for left, right in zip(x, x[1:], strict=False))
        or y != sorted(y)
    ):
        raise ValueError("Skill-match calibration thresholds must be finite and monotone.")
    return x, y


def _calibrate_skill_match(raw_score: float, settings: Settings) -> float:
    path = settings.match_skill_calibration_file
    try:
        modified_ns = path.stat().st_mtime_ns
    except OSError as exc:
        raise ValueError(f"Unable to read skill-match calibration: {path}") from exc
    x_values, y_values = _read_skill_calibration(str(path), modified_ns)
    if raw_score <= x_values[0]:
        calibrated = y_values[0]
    elif raw_score >= x_values[-1]:
        calibrated = y_values[-1]
    else:
        for index in range(1, len(x_values)):
            if raw_score <= x_values[index]:
                fraction = (raw_score - x_values[index - 1]) / (
                    x_values[index] - x_values[index - 1]
                )
                calibrated = y_values[index - 1] + fraction * (
                    y_values[index] - y_values[index - 1]
                )
                break
    return round(calibrated * 50.0, 4)


def calculate_match_score(
    components: Mapping[str, float | None],
    settings: Settings | None = None,
) -> float | None:
    """Return calibrated skill_match, or the legacy five-component score by config."""
    config = settings or get_settings()
    if config.match_score_mode == "legacy":
        return calculate_weighted_score(components, config)
    required_coverage = components.get("required_skill_coverage")
    if required_coverage is None:
        return None
    value = float(required_coverage)
    if not 0.0 <= value <= 1.0:
        raise ValueError("Skill_match components must be in the range [0, 1].")
    return _calibrate_skill_match(value, config)


def effective_weights_version(settings: Settings | None = None) -> str:
    """Bind the explicit version to every score-affecting configuration value."""
    config = settings or get_settings()
    digest_payload = {
        "base_version": config.match_weights_version,
        "score_mode": config.match_score_mode,
        "weights": (
            component_weights(config)
            if config.match_score_mode == "legacy"
            else SKILL_MATCH_WEIGHTS
        ),
        "idf_min": config.match_idf_min_weight,
        "idf_max": config.match_idf_max_weight,
        "skill_threshold": config.match_skill_semantic_threshold,
        "candidate_experience_min": config.match_candidate_min_experience_years,
        "candidate_experience_max": config.match_candidate_max_experience_years,
        "candidate_internship": config.match_candidate_has_internship,
        "location_weights": [
            config.match_location_india_weight,
            config.match_location_remote_weight,
            config.match_location_global_weight,
        ],
    }
    if config.match_score_mode == "skill_match":
        try:
            calibration_bytes = config.match_skill_calibration_file.read_bytes()
        except OSError as exc:
            raise ValueError(
                f"Unable to read skill-match calibration: "
                f"{config.match_skill_calibration_file}"
            ) from exc
        digest_payload["calibration_sha256"] = hashlib.sha256(calibration_bytes).hexdigest()
    serialized = json.dumps(digest_payload, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(serialized.encode()).hexdigest()[:12]
    return f"{config.match_weights_version}:{digest}"


def compute_level_fit(job: Job, settings: Settings | None = None) -> float:
    """Estimate experience fit, using title-derived labels only as a soft adjustment."""
    config = settings or get_settings()
    candidate_years = (
        config.match_candidate_min_experience_years
        + config.match_candidate_max_experience_years
    ) / 2.0
    if job.min_exp is None:
        fit = 0.75
    else:
        shortfall = max(0.0, job.min_exp - candidate_years)
        fit = max(0.0, 1.0 - shortfall / 5.0)
    if job.max_exp is not None and candidate_years > job.max_exp:
        fit -= min((candidate_years - job.max_exp) * 0.05, 0.2)

    seniority_adjustments = {
        "intern": 0.10,
        "new_grad": 0.08,
        "junior": 0.05,
        "mid": 0.0,
        "senior": -0.15,
        "staff": -0.25,
    }
    fit += seniority_adjustments.get(job.seniority, 0.0)
    if job.role_type == "intern":
        fit += 0.15 if config.match_candidate_has_internship else 0.05
    return max(0.0, min(1.0, fit))


def compute_location_fit(job: Job, settings: Settings | None = None) -> float:
    """Return a configurable soft location preference score."""
    config = settings or get_settings()
    weights = {
        "india": config.match_location_india_weight,
        "remote": config.match_location_remote_weight,
        "outside_india_onsite": config.match_location_global_weight,
    }
    bucket = classify_job_location(job.location, job.remote_type)
    return weights[bucket]


def calculate_weighted_score(
    components: Mapping[str, float | None],
    settings: Settings | None = None,
) -> float:
    """Return the deterministic 0-100 weighted score, renormalizing null components."""
    config = settings or get_settings()
    weights = component_weights(config)
    active = {
        key: (value, weights[key])
        for key, value in components.items()
        if key in weights and value is not None
    }
    if not active:
        raise ValueError("At least one match component must be available.")
    if any(not 0.0 <= value <= 1.0 for value, _ in active.values()):
        raise ValueError("Match components must be in the range [0, 1].")
    total_weight = sum(weight for _, weight in active.values())
    if total_weight <= 0.0:
        raise ValueError("At least one active match component must have positive weight.")
    weighted_sum = sum(value * weight for value, weight in active.values())
    return round(100.0 * weighted_sum / total_weight, 4)


def _profile_skills(
    profile: Profile,
    profile_skill_rows: Sequence[ProfileSkill],
    parsed_profile: ProfileSchema,
    taxonomy: Mapping[str, SkillsTaxonomy],
) -> list[ProfileSkillEvidence]:
    parsed_by_name = {
        skill.canonical: skill for skill in parsed_profile.skills
    }
    stored_by_name = {row.skill_canonical: row for row in profile_skill_rows}
    names = sorted(set(parsed_by_name) | set(stored_by_name))
    evidence: list[ProfileSkillEvidence] = []
    for canonical in names:
        parsed_skill = parsed_by_name.get(canonical)
        stored_skill = stored_by_name.get(canonical)
        taxonomy_entry = taxonomy.get(canonical)
        aliases = set(taxonomy_entry.aliases if taxonomy_entry else [])
        if parsed_skill is not None:
            aliases.update(parsed_skill.source_terms)
        refs = set(parsed_skill.evidence_refs if parsed_skill else [])
        refs.update(stored_skill.evidence_refs if stored_skill else [])
        evidence.append(
            ProfileSkillEvidence(
                canonical=canonical,
                aliases=tuple(sorted(aliases)),
                evidence_refs=tuple(sorted(refs)),
            )
        )
    return evidence


def _match_job_skill(
    job_skill: str,
    profile_skills: Sequence[ProfileSkillEvidence],
    taxonomy: Mapping[str, SkillsTaxonomy],
    skill_vectors: Mapping[str, Sequence[float]],
    settings: Settings,
) -> dict[str, Any] | None:
    job_terms = {normalize_skill_term(job_skill)}
    job_taxonomy = taxonomy.get(job_skill)
    if job_taxonomy is not None:
        job_terms.update(normalize_skill_term(alias) for alias in job_taxonomy.aliases)

    ordered_profile = sorted(profile_skills, key=lambda skill: skill.canonical)
    for profile_skill in ordered_profile:
        if normalize_skill_term(profile_skill.canonical) == normalize_skill_term(job_skill):
            return {
                "canonical": job_skill,
                "profile_skill": profile_skill.canonical,
                "match_type": "exact",
                "credit": 1.0,
                "similarity": None,
                "evidence_refs": list(profile_skill.evidence_refs),
            }

    for profile_skill in ordered_profile:
        profile_terms = {normalize_skill_term(profile_skill.canonical)}
        profile_terms.update(normalize_skill_term(alias) for alias in profile_skill.aliases)
        profile_taxonomy = taxonomy.get(profile_skill.canonical)
        if profile_taxonomy is not None:
            profile_terms.update(
                normalize_skill_term(alias) for alias in profile_taxonomy.aliases
            )
        if job_terms & profile_terms:
            return {
                "canonical": job_skill,
                "profile_skill": profile_skill.canonical,
                "match_type": "alias",
                "credit": 1.0,
                "similarity": None,
                "evidence_refs": list(profile_skill.evidence_refs),
            }

    job_vector = skill_vectors.get(job_skill)
    if job_vector is None or settings.match_skill_semantic_threshold >= 1.0:
        return None
    partial: tuple[float, ProfileSkillEvidence] | None = None
    for profile_skill in ordered_profile:
        profile_vector = skill_vectors.get(profile_skill.canonical)
        if profile_vector is None:
            continue
        similarity = cosine_similarity(job_vector, profile_vector)
        if similarity < settings.match_skill_semantic_threshold:
            continue
        if partial is None or similarity > partial[0]:
            partial = (similarity, profile_skill)
    if partial is None:
        return None
    similarity, profile_skill = partial
    credit = min(
        1.0,
        max(
            0.0,
            (similarity - settings.match_skill_semantic_threshold)
            / (1.0 - settings.match_skill_semantic_threshold),
        ),
    )
    return {
        "canonical": job_skill,
        "profile_skill": profile_skill.canonical,
        "match_type": "semantic",
        "credit": credit,
        "similarity": round(similarity, 6),
        "evidence_refs": list(profile_skill.evidence_refs),
    }


def compute_skill_components(
    required_skills: Sequence[str],
    nice_to_have_skills: Sequence[str],
    profile_skills: Sequence[ProfileSkillEvidence],
    taxonomy: Mapping[str, SkillsTaxonomy],
    skill_vectors: Mapping[str, Sequence[float]],
    raw_idf_weights: Mapping[str, float],
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Compute job-centric required/nice coverage and skill-level evidence details."""
    config = settings or get_settings()

    required = sorted(set(required_skills))
    nice_to_have = sorted(set(nice_to_have_skills) - set(required))
    matched: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    partial: list[dict[str, Any]] = []
    credit_by_skill: dict[str, float] = {}
    required_set = set(required)

    for canonical in sorted(set(required) | set(nice_to_have)):
        if canonical not in raw_idf_weights:
            raise ValueError(f"Missing raw IDF weight for skill: {canonical}")
        match = _match_job_skill(
            canonical, profile_skills, taxonomy, skill_vectors, config
        )
        required_flag = canonical in required_set
        weight = clip_idf_weight(raw_idf_weights[canonical], config)
        if match is None:
            missing.append(
                {
                    "canonical": canonical,
                    "required": required_flag,
                    "idf_weight": weight,
                }
            )
            continue
        match["required"] = required_flag
        match["idf_weight"] = weight
        matched.append(match)
        credit_by_skill[canonical] = float(match["credit"])
        if match["match_type"] == "semantic":
            partial.append(match.copy())

    return {
        "required_skill_coverage": weighted_coverage(
            required, credit_by_skill, raw_idf_weights, config
        ),
        "nice_to_have_coverage": weighted_coverage(
            nice_to_have, credit_by_skill, raw_idf_weights, config
        ),
        "matched_skills": matched,
        "missing_skills": missing,
        "partial_matches": partial,
    }


def _semantic_similarity(
    job: Job,
    profile_vector: Sequence[float] | None,
    project_vectors: Mapping[str, Sequence[float]],
) -> tuple[float | None, str | None]:
    if job.embedding is None:
        return None, None
    comparisons: list[tuple[float, str | None]] = []
    if profile_vector is not None:
        comparisons.append((cosine_similarity(job.embedding, profile_vector), None))
    comparisons.extend(
        (cosine_similarity(job.embedding, vector), project_id)
        for project_id, vector in sorted(project_vectors.items())
    )
    if not comparisons:
        return None, None
    best_similarity, best_project_id = max(
        comparisons,
        key=lambda item: (item[0], item[1] or ""),
    )
    return best_similarity, best_project_id


def _profile_hash(profile: Profile, profile_skill_rows: Sequence[ProfileSkill]) -> str:
    content = {
        "parsed_json": profile.parsed_json,
        "raw_resume_text": profile.raw_resume_text,
        "profile_skills": [
            {
                "canonical": row.skill_canonical,
                "level": row.level,
                "evidence_refs": sorted(row.evidence_refs),
            }
            for row in sorted(profile_skill_rows, key=lambda item: item.skill_canonical)
        ],
    }
    serialized = json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serialized.encode()).hexdigest()


def profile_skills_hash_for(db: Session, profile: Profile) -> str:
    """Return a cache key covering only canonical skills and source terms for visitors."""
    rows = db.scalars(
        select(ProfileSkill)
        .where(ProfileSkill.profile_id == profile.id)
        .order_by(ProfileSkill.skill_canonical)
    ).all()
    parsed = ProfileSchema.model_validate(profile.parsed_json)
    content = {
        "skills": [
            {
                "canonical": skill.canonical,
                "source_terms": sorted(skill.source_terms),
            }
            for skill in sorted(parsed.skills, key=lambda item: item.canonical)
        ],
        "profile_skills": [row.skill_canonical for row in rows],
    }
    serialized = json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serialized.encode()).hexdigest()


def profile_cache_hash_for(db: Session, profile: Profile) -> str:
    """Return full profile hash for owner, or skills-only hash for visitor profiles."""
    if profile.is_owner:
        return profile_hash_for(db, profile)
    return profile_skills_hash_for(db, profile)


def _candidate_set_hash(
    jobs: Sequence[Job],
    skill_rows: Sequence[JobSkill],
) -> str:
    digest = hashlib.sha256()
    for job in sorted(jobs, key=lambda item: item.id):
        digest.update(
            f"job:{job.id}:{job.updated_at.isoformat()}:{job.embedding_hash or ''}\n".encode()
        )
    for row in sorted(
        skill_rows,
        key=lambda item: (item.job_id, item.skill_canonical, item.source),
    ):
        digest.update(
            f"skill:{row.job_id}:{row.skill_canonical}:{row.required}:{row.source}\n".encode()
        )
    return digest.hexdigest()


def _job_content_hash(job: Job, skill_rows: Sequence[JobSkill]) -> str:
    """Hash the fields that can affect this job's stored match."""
    content = {
        "source": job.source,
        "external_id": job.external_id,
        "company": job.company,
        "title": job.title,
        "description_raw": job.description_raw,
        "location": job.location,
        "is_tech": job.is_tech,
        "remote_type": job.remote_type,
        "role_type": job.role_type,
        "seniority": job.seniority,
        "domain": job.domain,
        "min_exp": job.min_exp,
        "max_exp": job.max_exp,
        "posted_at": job.posted_at.isoformat() if job.posted_at else None,
        "url": job.url,
        "embedding_hash": job.embedding_hash,
        "skills": [
            {
                "canonical": row.skill_canonical,
                "required": row.required,
                "source": row.source,
            }
            for row in sorted(
                skill_rows,
                key=lambda item: (item.skill_canonical, item.source, item.required),
            )
        ],
    }
    serialized = json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serialized.encode()).hexdigest()


def job_content_hashes(db: Session, jobs: Sequence[Job]) -> dict[int, str]:
    """Compute stable per-job input hashes without loading or scoring embeddings."""
    job_ids = [job.id for job in jobs]
    skill_rows = (
        db.scalars(select(JobSkill).where(JobSkill.job_id.in_(job_ids))).all()
        if job_ids
        else []
    )
    skills_by_job: dict[int, list[JobSkill]] = {}
    for row in skill_rows:
        skills_by_job.setdefault(row.job_id, []).append(row)
    return {
        job.id: _job_content_hash(job, skills_by_job.get(job.id, []))
        for job in jobs
    }


def profile_hash_for(db: Session, profile: Profile) -> str:
    """Return a cache key covering structured profile data and evidence-linked skills."""
    rows = db.scalars(
        select(ProfileSkill)
        .where(ProfileSkill.profile_id == profile.id)
        .order_by(ProfileSkill.skill_canonical)
    ).all()
    return _profile_hash(profile, rows)


def compute_profile_matches(
    db: Session,
    profile: Profile,
    *,
    settings: Settings | None = None,
    job_ids: set[int] | None = None,
    skip_semantic: bool = False,
) -> list[MatchComputation]:
    """Compute components for selected TECH jobs, while preserving corpus semantics."""
    config = settings or get_settings()
    jobs = db.scalars(
        select(Job).where(Job.is_tech.is_(True)).order_by(Job.id)
    ).all()
    if not jobs:
        return []

    all_job_ids = [job.id for job in jobs]
    skill_rows = db.scalars(
        select(JobSkill)
        .where(JobSkill.job_id.in_(all_job_ids))
        .order_by(JobSkill.job_id, JobSkill.skill_canonical, JobSkill.source)
    ).all()
    profile_skill_rows = db.scalars(
        select(ProfileSkill)
        .where(ProfileSkill.profile_id == profile.id)
        .order_by(ProfileSkill.skill_canonical)
    ).all()
    parsed_profile = ProfileSchema.model_validate(profile.parsed_json)
    taxonomy_entries = db.scalars(select(SkillsTaxonomy)).all()
    taxonomy = {entry.canonical: entry for entry in taxonomy_entries}
    raw_idf_weights = {
        row.skill_canonical: row.idf_weight
        for row in db.scalars(select(SkillStats)).all()
    }
    skill_vectors = (
        {}
        if skip_semantic
        else {
            entry.canonical: entry.embedding
            for entry in taxonomy_entries
            if entry.embedding is not None
        }
    )
    candidate_skills = _profile_skills(
        profile, profile_skill_rows, parsed_profile, taxonomy
    )

    profile_vector = None
    project_vectors: dict[str, Sequence[float]] = {}
    if not skip_semantic:
        expected_profile_fingerprint = embedding_fingerprint(
            config.embedding_model, profile_embedding_text(profile)
        )
        profile_vector = (
            profile.embedding
            if profile.embedding is not None
            and profile.embedding_hash == expected_profile_fingerprint
            else None
        )

        project_rows = db.scalars(
            select(ProfileProjectEmbedding)
            .where(ProfileProjectEmbedding.profile_id == profile.id)
            .order_by(ProfileProjectEmbedding.project_id)
        ).all()
        project_rows_by_id = {
            project_row.project_id: project_row for project_row in project_rows
        }
        for index, project in enumerate(parsed_profile.projects, start=1):
            project_id = project.id or f"project-{index}"
            project_embedding_row = project_rows_by_id.get(project_id)
            expected_hash = embedding_fingerprint(
                config.embedding_model, profile_project_text(project)
            )
            if (
                project_embedding_row is not None
                and project_embedding_row.embedding_hash == expected_hash
            ):
                project_vectors[project_id] = project_embedding_row.embedding

    grouped_skills: dict[int, dict[str, bool]] = {}
    for skill_row in skill_rows:
        current = grouped_skills.setdefault(skill_row.job_id, {})
        current[skill_row.skill_canonical] = (
            current.get(skill_row.skill_canonical, False) or skill_row.required
        )

    candidate_hash = _candidate_set_hash(jobs, skill_rows)
    raw_semantic: dict[int, float | None] = {}
    best_projects: dict[int, str | None] = {}
    semantic_fit_by_job: dict[int, float | None]
    if skip_semantic:
        for job in jobs:
            raw_semantic[job.id] = None
            best_projects[job.id] = None
        semantic_fit_by_job = {job.id: None for job in jobs}
    else:
        for job in jobs:
            similarity, best_project_id = _semantic_similarity(
                job, profile_vector, project_vectors
            )
            raw_semantic[job.id] = similarity
            best_projects[job.id] = best_project_id
        semantic_fit_by_job = normalize_semantic_scores(raw_semantic)
    profile_hash = (
        _profile_hash(profile, profile_skill_rows)
        if profile.is_owner
        else profile_skills_hash_for(db, profile)
    )
    selected_jobs = jobs if job_ids is None else [
        job for job in jobs if job.id in job_ids
    ]
    content_hashes = job_content_hashes(db, selected_jobs)
    computations: list[MatchComputation] = []
    for job in selected_jobs:
        skill_status = grouped_skills.get(job.id, {})
        required = sorted(skill for skill, is_required in skill_status.items() if is_required)
        nice_to_have = sorted(
            skill for skill, is_required in skill_status.items() if not is_required
        )
        skill_components = compute_skill_components(
            required,
            nice_to_have,
            candidate_skills,
            taxonomy,
            skill_vectors,
            raw_idf_weights,
            config,
        )
        semantic_fit = semantic_fit_by_job[job.id]
        components: dict[str, Any] = {
            **skill_components,
            "semantic_fit": semantic_fit,
            "semantic_similarity": raw_semantic[job.id],
            "semantic_best_project_id": best_projects[job.id],
            "semantic_best_source": (
                "project"
                if best_projects[job.id] is not None
                else "whole_profile"
                if raw_semantic[job.id] is not None
                else None
            ),
            "level_fit": compute_level_fit(job, config),
            "location_fit": compute_location_fit(job, config),
            "location_bucket": classify_job_location(job.location, job.remote_type),
            "remote_type": job.remote_type,
            "min_exp": job.min_exp,
            "seniority": job.seniority,
            "job_title": job.title,
            "company": job.company,
            "location": job.location,
            "candidate_set_hash": candidate_hash,
            "job_content_hash": content_hashes[job.id],
        }
        score = calculate_match_score(components, config)
        computations.append(
            MatchComputation(
                job_id=job.id,
                score=score,
                components=components,
                profile_hash=profile_hash,
                weights_version=effective_weights_version(config),
            )
        )
    return computations


def persist_match_computations(
    db: Session,
    profile_id: int,
    computations: Sequence[MatchComputation],
    *,
    batch_size: int = 100,
    commit: bool = True,
    progress_callback: Callable[[int], None] | None = None,
) -> int:
    """Upsert component scores in bounded commits, preserving only valid explanations."""
    if not computations:
        return 0
    if batch_size < 1:
        raise ValueError("Match persistence batch size must be positive.")
    now = datetime.now(UTC)
    for offset in range(0, len(computations), batch_size):
        batch = computations[offset : offset + batch_size]
        existing = {
            row.job_id: row
            for row in db.scalars(
                select(Match).where(
                    Match.profile_id == profile_id,
                    Match.job_id.in_([item.job_id for item in batch]),
                )
            ).all()
        }
        for item in batch:
            row = existing.get(item.job_id)
            if row is None:
                row = Match(
                    profile_id=profile_id,
                    job_id=item.job_id,
                    score=item.score,
                    components_json=item.components,
                    explanation="",
                    weights_version=item.weights_version,
                    profile_hash=item.profile_hash,
                    computed_at=now,
                )
                db.add(row)
            else:
                cache_valid = (
                    row.profile_hash == item.profile_hash
                    and row.weights_version == item.weights_version
                )
                row.score = item.score
                row.components_json = item.components
                row.weights_version = item.weights_version
                row.profile_hash = item.profile_hash
                row.computed_at = now
                if not cache_valid:
                    row.explanation = ""
                    row.explanation_source = None
        if commit:
            db.commit()
        else:
            db.flush()
        if progress_callback is not None:
            progress_callback(min(offset + len(batch), len(computations)))
    return len(computations)
