"""Validated profile data models shared by resume parsing and the profile API."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator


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
    """Canonical profile skill and evidence links."""

    canonical: str = Field(min_length=1, max_length=128)
    source_terms: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    verification_status: Literal["verified", "unverified"] = "verified"

    @model_validator(mode="after")
    def mark_skills_without_evidence_unverified(self) -> ProfileSkillSchema:
        if not self.evidence_refs:
            self.verification_status = "unverified"
        return self


class ProfileSchema(BaseModel):
    """Structured profile data, including raw sections retained during parsing."""

    education: list[EducationRecord] = Field(default_factory=list)
    experience: list[ExperienceRecord] = Field(default_factory=list)
    projects: list[ProjectRecord] = Field(default_factory=list)
    skills: list[ProfileSkillSchema] = Field(default_factory=list)
    sections: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_skill_evidence_references(self) -> ProfileSchema:
        record_ids = {record.id for record in self.experience if record.id is not None}
        record_ids.update(record.id for record in self.projects if record.id is not None)
        unknown_refs = {
            evidence_ref
            for skill in self.skills
            for evidence_ref in skill.evidence_refs
            if evidence_ref not in record_ids
        }
        if unknown_refs:
            raise ValueError(
                "Skill evidence references must identify an experience or project record."
            )
        return self
