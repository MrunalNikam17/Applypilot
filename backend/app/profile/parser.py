"""Rule-based resume parsing with optional structured LLM extraction."""

from __future__ import annotations

import io
import re
from collections.abc import Mapping

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.extraction.llm_client import LLMClient, LLMClientError
from app.extraction.taxonomy import SkillNormalizer, get_skill_normalizer
from app.profile.schema import ProfileSchema, ProfileSkillSchema, normalize_profile_skills

MAX_RESUME_PDF_BYTES = 5 * 1024 * 1024
MAX_RESUME_PDF_PAGES = 100

_SECTION_ALIASES: Mapping[str, str] = {
    "education": "education",
    "academic background": "education",
    "experience": "experience",
    "work experience": "experience",
    "professional experience": "experience",
    "employment": "experience",
    "projects": "projects",
    "personal projects": "projects",
    "skills": "skills",
    "technical skills": "skills",
    "technologies": "skills",
    "summary": "summary",
    "profile": "summary",
    "professional summary": "summary",
}


class ResumeParseError(ValueError):
    """Raised when a resume cannot be safely converted to readable text."""


class ResumeTooLargeError(ResumeParseError):
    """Raised when an uploaded PDF exceeds the supported size."""


class ProfileParseError(ValueError):
    """Raised when structured profile extraction cannot be completed."""


def extract_pdf_text(pdf_bytes: bytes) -> str:
    """Extract text from a bounded, text-based PDF resume."""
    if not pdf_bytes:
        raise ResumeParseError("The uploaded PDF is empty.")
    if len(pdf_bytes) > MAX_RESUME_PDF_BYTES:
        raise ResumeTooLargeError("The PDF exceeds the 5 MB size limit.")
    if not pdf_bytes.startswith(b"%PDF-"):
        raise ResumeParseError("The uploaded content is not a PDF.")

    try:
        reader = PdfReader(io.BytesIO(pdf_bytes), strict=False)
        if reader.is_encrypted:
            raise ResumeParseError("Encrypted PDFs are not supported.")
        if len(reader.pages) > MAX_RESUME_PDF_PAGES:
            raise ResumeTooLargeError("The PDF exceeds the 100-page limit.")
        text = "\n".join(page.extract_text() or "" for page in reader.pages).strip()
    except (PdfReadError, EOFError, OSError, ValueError) as exc:
        if isinstance(exc, ResumeParseError):
            raise
        raise ResumeParseError("The PDF could not be read.") from exc

    if not text:
        raise ResumeParseError(
            "The PDF contains no extractable text; scanned resumes require OCR."
        )
    return text


def split_resume_sections(text: str) -> dict[str, str]:
    """Split resume text using common standalone section headings."""
    sections: dict[str, list[str]] = {}
    current: str | None = None

    for line in text.splitlines():
        heading = re.sub(r"^[\s#*-]+|[\s:]+$", "", line).casefold()
        section = _SECTION_ALIASES.get(heading)
        if section is not None:
            current = section
            sections.setdefault(section, [])
        elif current is not None:
            sections[current].append(line)

    return {
        section: "\n".join(lines).strip()
        for section, lines in sections.items()
        if "\n".join(lines).strip()
    }


class ProfileParser:
    """Parse resume text deterministically, optionally refining it with an LLM."""

    def __init__(
        self,
        *,
        normalizer: SkillNormalizer | None = None,
        llm_client: LLMClient | None = None,
    ) -> None:
        self.normalizer = normalizer or get_skill_normalizer()
        self.llm_client = llm_client

    def parse_rule_based(self, text: str) -> ProfileSchema:
        """Retain recognized sections and canonicalize skills without inventing evidence."""
        if not text.strip():
            raise ProfileParseError("Resume text is empty.")
        raw_skills = [
            ProfileSkillSchema(canonical=canonical)
            for canonical in self.normalizer.extract_from_text(text)
        ]
        skills = normalize_profile_skills(raw_skills, self.normalizer, truncate=True)
        return ProfileSchema(sections=split_resume_sections(text), skills=skills)

    async def parse_text(self, text: str, *, use_llm: bool = False) -> ProfileSchema:
        """Optionally structure rule-parsed text with the configured LLM."""
        rule_profile = self.parse_rule_based(text)
        if not use_llm:
            return rule_profile
        if self.llm_client is None or not self.llm_client.is_configured:
            raise ProfileParseError("Optional LLM extraction is not configured.")

        try:
            structured = await self.llm_client.complete_json(
                system_prompt=(
                    "Extract only facts explicitly stated in the resume into the requested "
                    "profile schema. Do not invent dates, metrics, skills, evidence IDs, or "
                    "proficiency. Evidence references may only use IDs present in extracted "
                    "experience or project records. Leave unknown fields empty. Do not compute "
                    "or return job-match scores."
                ),
                user_prompt=f"Resume text:\n{text}",
                response_model=ProfileSchema,
                temperature=0.0,
            )
        except LLMClientError as exc:
            raise ProfileParseError("Optional LLM profile extraction failed.") from exc

        result = structured.model_dump(mode="python")
        if not result["sections"]:
            result["sections"] = rule_profile.sections
        if not result["skills"]:
            result["skills"] = [
                skill.model_dump(mode="python") for skill in rule_profile.skills
            ]
        else:
            parsed_skills = [
                ProfileSkillSchema.model_validate(item) for item in result["skills"]
            ]
            result["skills"] = [
                skill.model_dump(mode="python")
                for skill in normalize_profile_skills(
                    parsed_skills, self.normalizer, truncate=True
                )
            ]
        return ProfileSchema.model_validate(result)
