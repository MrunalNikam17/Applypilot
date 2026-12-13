"""Grounded match explanations with taxonomy-backed skill validation."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable, Mapping
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.db.models import Match, SkillsTaxonomy
from app.extraction.llm_client import LLMClient, LLMClientError
from app.matching.scoring import normalize_skill_term

logger = get_logger(__name__)
_VALIDATION_LOCK = threading.Lock()
_VALIDATION_ATTEMPTS = 0
_VALIDATION_REJECTIONS = 0
ExplanationSource = Literal["llm", "template"]
_ABBREVIATION_PATTERN = re.compile(
    r"\b(?:e\.g|i\.e|etc|vs|mr|mrs|ms|dr)\.(?=\s)",
    re.IGNORECASE,
)


class ExplanationResponse(BaseModel):
    """Validated JSON shape for the explanation-only LLM response."""

    explanation: str = Field(min_length=1, max_length=1500)


def _sentence_count(text: str) -> int:
    protected = _ABBREVIATION_PATTERN.sub(lambda match: match.group().replace(".", "\u0000"), text)
    return sum(bool(sentence.strip()) for sentence in re.split(r"(?<=[.!?])\s+", protected.strip()))


def _allowed_skill_names(components: Mapping[str, Any]) -> set[str]:
    allowed: set[str] = set()
    for key in ("matched_skills", "missing_skills", "partial_matches"):
        entries = components.get(key, [])
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            for name in (entry.get("canonical"), entry.get("profile_skill")):
                if isinstance(name, str) and name:
                    allowed.add(normalize_skill_term(name))
    return allowed


def _skill_mentions(
    text: str,
    taxonomy: Mapping[str, SkillsTaxonomy],
) -> list[tuple[str, tuple[int, int]]]:
    terms: list[tuple[str, str]] = []
    for canonical, entry in taxonomy.items():
        terms.append((canonical, canonical))
        terms.extend((alias, canonical) for alias in entry.aliases)
    terms.sort(key=lambda item: (-len(item[0]), item[0].casefold(), item[1]))

    selected_spans: list[tuple[int, int]] = []
    mentions: list[tuple[str, tuple[int, int]]] = []
    for term, canonical in terms:
        if not term.strip():
            continue
        normalized = normalize_skill_term(term)
        flags = 0 if len(normalized) <= 2 else re.IGNORECASE
        pattern = re.compile(rf"(?<!\w){re.escape(term)}(?!\w)", flags)
        for match in pattern.finditer(text):
            span = match.span()
            if any(start <= span[0] and span[1] <= end for start, end in selected_spans):
                continue
            if any(span[0] < end and start < span[1] for start, end in selected_spans):
                continue
            selected_spans.append(span)
            mentions.append((canonical, span))
    return mentions


def validate_explanation(
    explanation: str,
    components: Mapping[str, Any],
    taxonomy: Mapping[str, SkillsTaxonomy],
) -> list[str]:
    """Reject malformed sentence counts and taxonomy skills absent from components."""
    issues: list[str] = []
    if not 2 <= _sentence_count(explanation) <= 3:
        issues.append("Explanation must contain 2 or 3 sentences.")

    allowed = _allowed_skill_names(components)
    invented = sorted(
        {
            canonical
            for canonical, _ in _skill_mentions(explanation, taxonomy)
            if normalize_skill_term(canonical) not in allowed
        }
    )
    if invented:
        issues.append(f"Unallowed skills mentioned: {', '.join(invented)}.")
    return issues


def get_explanation_rejection_rate() -> tuple[int, int, float]:
    """Return process-local validator attempts, rejections, and rejection rate."""
    with _VALIDATION_LOCK:
        rate = _VALIDATION_REJECTIONS / _VALIDATION_ATTEMPTS if _VALIDATION_ATTEMPTS else 0.0
        return _VALIDATION_ATTEMPTS, _VALIDATION_REJECTIONS, rate


def _record_validation(rejected: bool) -> float:
    global _VALIDATION_ATTEMPTS, _VALIDATION_REJECTIONS
    with _VALIDATION_LOCK:
        _VALIDATION_ATTEMPTS += 1
        if rejected:
            _VALIDATION_REJECTIONS += 1
        attempts = _VALIDATION_ATTEMPTS
        rejections = _VALIDATION_REJECTIONS
        rate = rejections / attempts
    logger.info(
        "Grounded explanation rejection rate %.3f (%d/%d)",
        rate,
        rejections,
        attempts,
    )
    return rate


def _template_explanation(components: Mapping[str, Any]) -> str:
    matched_entries = components.get("matched_skills", [])
    missing_entries = components.get("missing_skills", [])
    matched = [
        entry["canonical"]
        for entry in matched_entries
        if isinstance(entry, dict) and isinstance(entry.get("canonical"), str)
    ] if isinstance(matched_entries, list) else []
    required_missing = [
        entry["canonical"]
        for entry in missing_entries
        if isinstance(entry, dict)
        and entry.get("required") is True
        and isinstance(entry.get("canonical"), str)
    ] if isinstance(missing_entries, list) else []

    if matched:
        refs = sorted(
            {
                ref
                for entry in matched_entries
                if isinstance(entry, dict)
                for ref in entry.get("evidence_refs", [])
                if isinstance(ref, str)
            }
        )
        if refs:
            first = (
                f"Your profile has documented evidence for {', '.join(sorted(set(matched)))} "
                f"through {', '.join(refs)}."
            )
        else:
            first = (
                f"Your profile lists {', '.join(sorted(set(matched)))} without linked evidence "
                "references."
            )
    elif required_missing:
        first = (
            f"The required skills {', '.join(sorted(set(required_missing)))} are not evidenced "
            "in your profile."
        )
    elif components.get("required_skill_coverage") is None:
        first = "No required job skills were extracted, so required-skill coverage is unavailable."
    else:
        first = "The component comparison found no profile evidence for the job's extracted skills."

    component_facts = [
        f"{name.replace('_', ' ')} {value:.2f}"
        for name in ("level_fit", "location_fit")
        if isinstance((value := components.get(name)), (int, float))
    ]
    if component_facts:
        second = f"The computed component breakdown records {', '.join(component_facts)}."
    else:
        second = "The explanation is based only on the available computed component data."
    return f"{first} {second}"


def _prompt_components(components: Mapping[str, Any]) -> dict[str, Any]:
    allowed_fields = (
        "job_title",
        "company",
        "location",
        "required_skill_coverage",
        "nice_to_have_coverage",
        "semantic_fit",
        "level_fit",
        "location_fit",
        "matched_skills",
        "missing_skills",
        "partial_matches",
    )
    return {key: components[key] for key in allowed_fields if key in components}


async def generate_grounded_explanation_with_source(
    components: Mapping[str, Any],
    taxonomy: Mapping[str, SkillsTaxonomy],
    *,
    llm_client: LLMClient | None = None,
    settings: Settings | None = None,
    on_llm_error: Callable[[LLMClientError], None] | None = None,
) -> tuple[str, ExplanationSource]:
    """Generate a grounded explanation and identify whether it came from LLM or template."""
    config = settings or get_settings()
    if config.public_demo and not config.public_llm_enabled:
        return _template_explanation(components), "template"
    client = llm_client or LLMClient()
    if not client.is_configured:
        return _template_explanation(components), "template"

    prompt_data = json.dumps(_prompt_components(components), sort_keys=True, ensure_ascii=False)
    retry_note = ""
    for attempt in range(2):
        try:
            response = await client.complete_json(
                system_prompt=(
                    "Write exactly 2 or 3 concise sentences explaining this computed job match. "
                    "Use only facts and skill names present in the supplied component JSON. "
                    "Do not introduce a skill, employer, requirement, or experience claim. "
                    "Do not compute or state an overall match score or ranking. Return JSON with "
                    "one string field named explanation."
                ),
                user_prompt=f"Computed components:\n{prompt_data}\n{retry_note}",
                response_model=ExplanationResponse,
                model=config.llm_reasoning_model,
                temperature=0.0,
            )
        except LLMClientError as exc:
            if on_llm_error is not None:
                on_llm_error(exc)
            logger.warning(
                "Grounded explanation generation failed; using template (%s)",
                type(exc).__name__,
            )
            return _template_explanation(components), "template"

        explanation = response.explanation.strip()
        issues = validate_explanation(explanation, components, taxonomy)
        rejection_rate = _record_validation(bool(issues))
        if not issues:
            return explanation, "llm"
        logger.warning(
            "Rejected grounded explanation on attempt %d/2; issues=%s; rejection_rate=%.3f",
            attempt + 1,
            "; ".join(issues),
            rejection_rate,
        )
        if attempt == 0:
            retry_note = (
                "Previous output failed validation. Correct these issues and return only the "
                f"requested JSON: {'; '.join(issues)}"
            )

    logger.warning("Grounded explanation remained invalid after one retry; using template.")
    return _template_explanation(components), "template"


async def generate_grounded_explanation(
    components: Mapping[str, Any],
    taxonomy: Mapping[str, SkillsTaxonomy],
    *,
    llm_client: LLMClient | None = None,
    settings: Settings | None = None,
) -> str:
    """Generate an explanation, retry one validator rejection, then use a safe template."""
    explanation, _ = await generate_grounded_explanation_with_source(
        components,
        taxonomy,
        llm_client=llm_client,
        settings=settings,
    )
    return explanation


async def get_or_generate_match_explanation(
    db: Session,
    match: Match,
    taxonomy: Mapping[str, SkillsTaxonomy],
    *,
    llm_client: LLMClient | None = None,
    settings: Settings | None = None,
) -> str:
    """Cache explanation text on the current (job, profile hash, weight version) match row."""
    if match.explanation:
        return match.explanation
    explanation, source = await generate_grounded_explanation_with_source(
        match.components_json,
        taxonomy,
        llm_client=llm_client,
        settings=settings,
    )
    match.explanation = explanation
    match.explanation_source = source
    db.commit()
    return explanation
