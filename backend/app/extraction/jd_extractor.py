"""Deterministic (rule-based) and LLM-based structured job description extraction."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

import httpx
from pydantic import BaseModel, Field, field_validator

from app.core.logging import get_logger
from app.extraction.llm_client import LLMClient, LLMClientError
from app.extraction.taxonomy import SkillNormalizer
from app.ingestion.schemas import infer_remote_type, infer_role_type

logger = get_logger(__name__)

_RANGE_EXP_RE = re.compile(
    r"\b(\d+(?:\.\d+)?)\s*(?:-|to|–|—)\s*(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)
_PLUS_EXP_RE = re.compile(
    r"\b(?:at\s+least\s+|minimum\s+(?:of\s+)?)?(\d+(?:\.\d+)?)\s*\+\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)
_MIN_EXP_RE = re.compile(
    r"\b(?:at\s+least|minimum(?:\s+of)?)\s+(\d+(?:\.\d+)?)\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)
_NICE_TO_HAVE_HEADER_RE = re.compile(
    r"^\s*(?:nice[\s-]+to[\s-]+have|preferred(?:\s+qualifications|\s+skills)?|"
    r"bonus(?:\s+points|\s+skills)?|good[\s-]+to[\s-]+have|plus(?:es)?|"
    r"optional(?:\s+skills)?)\b",
    re.IGNORECASE,
)
_REQUIRED_HEADER_RE = re.compile(
    r"^\s*(?:required(?:\s+qualifications|\s+skills)?|requirements?|qualifications?|"
    r"minimum\s+qualifications|basic\s+qualifications|what\s+you(?:'|’)ll\s+need|"
    r"what\s+you\s+need|what\s+you\s+bring|must\s+have|who\s+you\s+are)\b",
    re.IGNORECASE,
)
_BOILERPLATE_HEADER_RE = re.compile(
    r"^\s*(?:benefits?(?:\s+(?:and|&)\s+perks?)?|perks\s+and\s+benefits?|"
    r"equal employment opportunity|eeo(?:/aa)?(?:\s+statement)?|"
    r"about\s+(?!(?:the role|this role|the opportunity|this opportunity)\b)"
    r"(?:us|the company|the organization|[A-Z][\w&.' -]{1,48}))\s*:?\s*$",
    re.IGNORECASE,
)
_SECTION_HEADER_RE = re.compile(
    r"^\s*(?:responsibilities|what you(?:'|’)ll do|what you(?:'|’)ll need|"
    r"what you bring|who you are|requirements|qualifications|minimum qualifications|"
    r"basic qualifications|required skills|preferred qualifications|nice to have|"
    r"about the role|the role|your impact|what we offer|experience|skills)\s*:?\s*$",
    re.IGNORECASE,
)
_EEO_TEXT_RE = re.compile(
    r"\b(?:we are an equal opportunity employer|equal employment opportunity|"
    r"equal opportunity employer|eeo/aa)\b",
    re.IGNORECASE,
)

_SYSTEM_PROMPT = (
    "You are an expert technical recruiter and ML engineer. "
    "Extract structured fields from a job description and return ONLY valid JSON "
    "matching this schema:\n"
    "{\n"
    '  "required_skills": ["string"],\n'
    '  "nice_to_have_skills": ["string"],\n'
    '  "min_exp": number | null,\n'
    '  "max_exp": number | null,\n'
    '  "role_type": "intern" | "sde" | "research" | "other",\n'
    '  "location": string | null,\n'
    '  "remote_type": "remote" | "hybrid" | "onsite" | "unknown"\n'
    "}\n"
    "Be conservative and accurate. Only list concrete technical skills mentioned in the text."
)


class JDExtractionSchema(BaseModel):
    """Structured JD extraction output validated by Pydantic v2."""

    required_skills: list[str] = Field(default_factory=list)
    nice_to_have_skills: list[str] = Field(default_factory=list)
    min_exp: float | None = Field(default=None, ge=0.0, le=30.0)
    max_exp: float | None = Field(default=None, ge=0.0, le=35.0)
    role_type: Literal["intern", "sde", "research", "other"] = "other"
    location: str | None = None
    remote_type: Literal["remote", "hybrid", "onsite", "unknown"] = "unknown"

    @field_validator("role_type", mode="before")
    @classmethod
    def _norm_role_type(cls, v: object) -> str:
        s = str(v or "other").strip().lower()
        return s if s in {"intern", "sde", "research", "other"} else "other"

    @field_validator("remote_type", mode="before")
    @classmethod
    def _norm_remote_type(cls, v: object) -> str:
        s = str(v or "unknown").strip().lower()
        return s if s in {"remote", "hybrid", "onsite", "unknown"} else "unknown"


@dataclass(frozen=True)
class ExtractedSkillRecord:
    """Skill entry tagged with required flag and extraction source ('rule' or 'llm')."""

    skill_canonical: str
    required: bool
    source: Literal["rule", "llm"]


@dataclass
class HybridExtractionResult:
    """Combined deterministic + optional LLM extraction outputs for persistence."""

    rule_extraction: JDExtractionSchema
    llm_extraction: JDExtractionSchema | None = None
    skill_records: list[ExtractedSkillRecord] = field(default_factory=list)
    llm_status: Literal["success", "fallback", "skipped"] = "skipped"

    @property
    def effective_min_exp(self) -> float | None:
        if self.llm_extraction and self.llm_extraction.min_exp is not None:
            return self.llm_extraction.min_exp
        return self.rule_extraction.min_exp

    @property
    def effective_max_exp(self) -> float | None:
        if self.llm_extraction and self.llm_extraction.max_exp is not None:
            return self.llm_extraction.max_exp
        return self.rule_extraction.max_exp

    @property
    def effective_role_type(self) -> str:
        if self.llm_extraction and self.llm_extraction.role_type != "other":
            return self.llm_extraction.role_type
        return self.rule_extraction.role_type

    @property
    def effective_remote_type(self) -> str:
        if self.llm_extraction and self.llm_extraction.remote_type != "unknown":
            return self.llm_extraction.remote_type
        return self.rule_extraction.remote_type


def extract_experience_range(title: str, description: str) -> tuple[float | None, float | None]:
    """Extract (min_exp, max_exp) years from job title and description."""
    if any(kw in title.lower() for kw in ("intern", "internship", "co-op", "trainee")):
        return (0.0, 0.0)

    range_matches = _RANGE_EXP_RE.findall(description)
    if range_matches:
        mins = [float(a) for a, _ in range_matches if float(a) <= 20.0]
        maxs = [float(b) for _, b in range_matches if float(b) <= 25.0]
        if mins and maxs and mins[0] <= maxs[0]:
            return (mins[0], maxs[0])

    min_matches = _MIN_EXP_RE.findall(description) + _PLUS_EXP_RE.findall(description)
    valid_mins = [float(v) for v in min_matches if float(v) <= 20.0]
    if valid_mins:
        return (min(valid_mins), None)

    if any(kw in title.lower() for kw in ("new grad", "fresher", "entry level", "entry-level")):
        return (0.0, 1.0)

    return (None, None)


def strip_boilerplate_sections(description: str) -> str:
    """Remove common company, benefits, and equal-opportunity boilerplate sections."""
    cleaned: list[str] = []
    skipping = False
    for line in description.splitlines():
        stripped = line.strip()
        if _BOILERPLATE_HEADER_RE.match(stripped):
            skipping = True
            continue
        if skipping:
            if _SECTION_HEADER_RE.match(stripped):
                skipping = False
            else:
                continue
        eeo_match = _EEO_TEXT_RE.search(line)
        if eeo_match:
            prefix = line[: eeo_match.start()].strip()
            if prefix:
                cleaned.append(prefix)
            skipping = True
            continue
        cleaned.append(line)
    return "\n".join(cleaned)


class RuleJDExtractor:
    """Fast deterministic extractor using skills taxonomy and regex heuristics."""

    def __init__(self, normalizer: SkillNormalizer) -> None:
        self.normalizer = normalizer

    def extract(
        self, *, title: str, description: str, location: str | None = None
    ) -> JDExtractionSchema:
        required_chunks: list[str] = [title]
        nice_chunks: list[str] = []
        in_nice_section = False

        for line in strip_boilerplate_sections(description).splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            stripped = re.sub(r"^(?:#{1,6}\s*|[-*]\s+)", "", stripped).strip()
            if _NICE_TO_HAVE_HEADER_RE.match(stripped):
                in_nice_section = True
            elif _REQUIRED_HEADER_RE.match(stripped):
                in_nice_section = False

            if in_nice_section:
                nice_chunks.append(stripped)
            else:
                required_chunks.append(stripped)

        req_skills = self.normalizer.extract_from_text("\n".join(required_chunks))
        nice_skills = self.normalizer.extract_from_text("\n".join(nice_chunks))
        req_set = set(req_skills)
        nice_filtered = [s for s in nice_skills if s not in req_set]

        min_exp, max_exp = extract_experience_range(title, description)
        return JDExtractionSchema(
            required_skills=req_skills,
            nice_to_have_skills=nice_filtered,
            min_exp=min_exp,
            max_exp=max_exp,
            role_type=infer_role_type(title, description),
            location=location,
            remote_type=infer_remote_type(title, location, description),
        )


class HybridJDExtractor:
    """Two-stage extractor: always runs rules first, optionally enriches with cached LLM."""

    def __init__(
        self,
        normalizer: SkillNormalizer,
        llm_client: LLMClient | None = None,
    ) -> None:
        self.normalizer = normalizer
        self.rule_extractor = RuleJDExtractor(normalizer)
        self.llm_client = llm_client

    @staticmethod
    def _truncate_for_llm(
        title: str, location: str | None, description: str, limit: int = 1600
    ) -> str:
        header = f"Title: {title}\nLocation: {location or 'Unspecified'}\n\n"
        if len(description) <= limit:
            return header + description
        # Prioritize requirements/qualifications section to stay well within TPM limits
        lower = description.lower()
        for marker in (
            "requirements",
            "qualifications",
            "what you bring",
            "what we're looking for",
            "what you'll need",
            "skills",
        ):
            idx = lower.find(marker)
            if idx != -1:
                start = max(0, idx - 150)
                snippet = description[start : start + limit]
                return f"{header}{snippet}"
        head = description[: int(limit * 0.65)]
        tail = description[-int(limit * 0.35) :]
        return f"{header}{head}\n...\n{tail}"

    def _build_records(
        self, schema: JDExtractionSchema, source: Literal["rule", "llm"]
    ) -> list[ExtractedSkillRecord]:
        records: list[ExtractedSkillRecord] = []
        seen: set[str] = set()
        for skill in schema.required_skills:
            if skill not in seen:
                seen.add(skill)
                records.append(
                    ExtractedSkillRecord(skill_canonical=skill, required=True, source=source)
                )
        for skill in schema.nice_to_have_skills:
            if skill not in seen:
                seen.add(skill)
                records.append(
                    ExtractedSkillRecord(skill_canonical=skill, required=False, source=source)
                )
        return records

    async def extract(
        self,
        *,
        title: str,
        description: str,
        location: str | None = None,
        use_llm: bool = True,
        http_client: httpx.AsyncClient | None = None,
    ) -> HybridExtractionResult:
        """Run rule extraction first; optionally run LLM extraction with graceful fallback."""
        rule_res = self.rule_extractor.extract(
            title=title, description=description, location=location
        )
        records = self._build_records(rule_res, "rule")
        llm_res: JDExtractionSchema | None = None
        llm_status: Literal["success", "fallback", "skipped"] = "skipped"

        if use_llm and self.llm_client is not None and self.llm_client.is_configured:
            user_prompt = self._truncate_for_llm(title, location, description)
            try:
                raw_llm = await self.llm_client.complete_json(
                    system_prompt=_SYSTEM_PROMPT,
                    user_prompt=user_prompt,
                    response_model=JDExtractionSchema,
                    client=http_client,
                )
                norm_req = self.normalizer.normalize_many(raw_llm.required_skills)
                req_set = set(norm_req)
                norm_nice = [
                    s
                    for s in self.normalizer.normalize_many(raw_llm.nice_to_have_skills)
                    if s not in req_set
                ]
                llm_res = raw_llm.model_copy(
                    update={"required_skills": norm_req, "nice_to_have_skills": norm_nice}
                )
                records.extend(self._build_records(llm_res, "llm"))
                llm_status = "success"
            except LLMClientError as exc:
                llm_status = "fallback"
                logger.warning("LLM extraction skipped/fallback for '%s': %s", title, exc)

        return HybridExtractionResult(
            rule_extraction=rule_res,
            llm_extraction=llm_res,
            skill_records=records,
            llm_status=llm_status,
        )
