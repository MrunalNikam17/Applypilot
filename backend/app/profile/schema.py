"""Validated profile data models shared by resume parsing and the profile API."""

from __future__ import annotations

from pydantic import BaseModel, Field, model_validator

from app.extraction.taxonomy import SkillNormalizer, get_skill_normalizer

MAX_PROFILE_SKILLS = 100


class EducationRecord(BaseModel):
    """Education entry extracted from a resume or supplied by a candidate."""

    id: str | None = None
    institution: str
    degree: str | None = None
    field: str | None = None
    start_year: int | None = None
    end_year: int | None = None


class ExperienceRecord(BaseModel):
    """Work experience entry with technologies that can be tied to its evidence ID."""

    id: str | None = None
    company: str
    role: str
    description: str = ""
    technologies: list[str] = Field(default_factory=list)
    start_date: str | None = None
    end_date: str | None = None


class ProjectRecord(BaseModel):
    """Project entry and its stated technology stack and metrics."""

    id: str | None = None
    name: str
    description: str = ""
    tech_stack: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)


class ProfileSkillSchema(BaseModel):
    """Canonical or custom profile skill and optional free-text usage notes."""

    canonical: str = Field(min_length=1, max_length=128)
    source_terms: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    is_custom: bool = False


def normalize_profile_skills(
    skills: list[ProfileSkillSchema],
    normalizer: SkillNormalizer | None = None,
    *,
    truncate: bool = False,
) -> list[ProfileSkillSchema]:
    """Canonicalize skills via SkillNormalizer, merge duplicates, and enforce the 100-skill cap."""
    norm = normalizer or get_skill_normalizer()
    merged: dict[str, ProfileSkillSchema] = {}
    order: list[str] = []

    for skill in skills:
        raw = skill.canonical.strip()
        if not raw:
            continue
        mapped = norm.normalize(raw)
        canonical = mapped if mapped is not None else raw
        is_custom = mapped is None
        dedupe_key = canonical if not is_custom else f"custom:{canonical.casefold()}"

        terms = list(skill.source_terms)
        if mapped is not None and raw != mapped and raw not in terms:
            terms.append(raw)
        deduped_terms = list(dict.fromkeys(t.strip() for t in terms if t.strip()))
        deduped_refs = list(dict.fromkeys(r.strip() for r in skill.evidence_refs if r.strip()))

        existing = merged.get(dedupe_key)
        if existing is None:
            merged[dedupe_key] = ProfileSkillSchema(
                canonical=canonical,
                source_terms=deduped_terms,
                evidence_refs=deduped_refs,
                is_custom=is_custom,
            )
            order.append(dedupe_key)
        else:
            existing.source_terms = list(
                dict.fromkeys([*existing.source_terms, *deduped_terms])
            )
            existing.evidence_refs = list(
                dict.fromkeys([*existing.evidence_refs, *deduped_refs])
            )

    result = [merged[key] for key in order]
    if truncate:
        return result[:MAX_PROFILE_SKILLS]
    if len(result) > MAX_PROFILE_SKILLS:
        raise ValueError(f"Profiles are limited to {MAX_PROFILE_SKILLS} skills.")
    return result


class ProfileSchema(BaseModel):
    """Structured profile data, including raw sections retained during parsing."""

    education: list[EducationRecord] = Field(default_factory=list)
    experience: list[ExperienceRecord] = Field(default_factory=list)
    projects: list[ProjectRecord] = Field(default_factory=list)
    skills: list[ProfileSkillSchema] = Field(default_factory=list)
    sections: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def normalize_and_cap_skills(self) -> ProfileSchema:
        self.skills = normalize_profile_skills(self.skills)
        return self
