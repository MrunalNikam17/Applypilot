"""Generate and audit explanations for a seeded sample of current TECH matches."""

from __future__ import annotations

import asyncio
import json
import random
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import select

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.core.config import get_settings  # noqa: E402
from app.db.models import (  # noqa: E402
    Job,
    Match,
    Profile,
    SkillsTaxonomy,
)
from app.db.session import get_session_factory  # noqa: E402
from app.extraction.llm_client import LLMClient, LLMRateLimitError  # noqa: E402
from app.matching.explanations import (  # noqa: E402
    _template_explanation,
    generate_grounded_explanation_with_source,
    get_explanation_rejection_rate,
    validate_explanation,
)
from app.profile.routes import DEFAULT_PROFILE_USER_ID  # noqa: E402

SAMPLE_SIZE = 100
SEED = 37001
AUDIT_PATH = REPO_ROOT / "data" / "phase37_explanation_audit.json"


async def _generate_sample() -> dict[str, Any]:
    settings = get_settings()
    llm_client = LLMClient()
    rate_limited = False

    def observe_llm_error(error: Exception) -> None:
        nonlocal rate_limited
        if isinstance(error, LLMRateLimitError):
            rate_limited = True

    with get_session_factory()() as db:
        profile = db.scalar(select(Profile).where(Profile.user_id == DEFAULT_PROFILE_USER_ID))
        if profile is None:
            raise RuntimeError("The default profile is not seeded.")
        rows = db.execute(
            select(Match, Job)
            .join(Job, Job.id == Match.job_id)
            .where(
                Match.profile_id == profile.id,
                Job.is_tech.is_(True),
            )
            .order_by(Job.id)
        ).all()
        if len(rows) < SAMPLE_SIZE:
            raise RuntimeError(
                f"Need {SAMPLE_SIZE} current TECH matches for the explanation sample; "
                f"found {len(rows)}."
            )
        selected = sorted(
            random.Random(SEED).sample(rows, SAMPLE_SIZE),
            key=lambda row: row[1].id,
        )
        taxonomy = {
            entry.canonical: entry for entry in db.scalars(select(SkillsTaxonomy)).all()
        }
        llm_attempts_before, llm_rejections_before, _ = get_explanation_rejection_rate()
        provenance_counts = {"llm": 0, "template": 0}
        llm_ungrounded = 0
        sampled: list[dict[str, Any]] = []
        for match, job in selected:
            if llm_client.is_configured and not rate_limited:
                explanation, source = await generate_grounded_explanation_with_source(
                    match.components_json,
                    taxonomy,
                    llm_client=llm_client,
                    settings=settings,
                    on_llm_error=observe_llm_error,
                )
            else:
                explanation, source = _template_explanation(match.components_json), "template"
            provenance_counts[source] += 1
            if source == "llm":
                issues = validate_explanation(explanation, match.components_json, taxonomy)
                if any(issue.startswith("Unallowed skills mentioned:") for issue in issues):
                    llm_ungrounded += 1
            sampled.append(
                {
                    "job_id": job.id,
                    "source": source,
                    "validator_issues": (
                        validate_explanation(explanation, match.components_json, taxonomy)
                        if source == "llm"
                        else []
                    ),
                }
            )
            match.explanation = explanation
            match.explanation_source = source
        db.commit()
        llm_attempts_after, llm_rejections_after, _ = get_explanation_rejection_rate()
        llm_attempts = llm_attempts_after - llm_attempts_before
        llm_rejections = llm_rejections_after - llm_rejections_before
        audit = {
            "sample_size": SAMPLE_SIZE,
            "seed": SEED,
            "provenance_counts": provenance_counts,
            "llm_rate_limited": rate_limited,
            "llm_rejection_rate_pct": (
                None
                if rate_limited or llm_attempts == 0
                else 100.0 * llm_rejections / llm_attempts
            ),
            "llm_ungrounded_skill_share_pct": (
                None
                if rate_limited or provenance_counts["llm"] == 0
                else 100.0 * llm_ungrounded / provenance_counts["llm"]
            ),
            "llm_validator_attempts": None if rate_limited else llm_attempts,
            "llm_validator_rejections": None if rate_limited else llm_rejections,
            "sampled_jobs": sampled,
        }
        AUDIT_PATH.write_text(
            json.dumps(audit, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    return audit


def main() -> None:
    audit = asyncio.run(_generate_sample())
    counts = audit["provenance_counts"]
    print(
        f"Explanation sample {audit['sample_size']}: "
        f"LLM={counts['llm']}, template={counts['template']}, "
        f"rate_limited={audit['llm_rate_limited']}."
    )
    if audit["llm_rate_limited"]:
        print("LLM faithfulness metrics: N/A because the provider rate-limited the sample.")
    elif counts["llm"]:
        print(
            "LLM-only validator rejection rate: "
            f"{audit['llm_rejection_rate_pct']:.1f}%; "
            "ungrounded-skill share: "
            f"{audit['llm_ungrounded_skill_share_pct']:.1f}%."
        )
    else:
        print("LLM-only faithfulness metrics: N/A; no LLM explanations were generated.")
    print(f"Saved audit summary to {AUDIT_PATH.relative_to(REPO_ROOT)}.")


if __name__ == "__main__":
    main()
