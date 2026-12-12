"""Regenerate a seeded 100-job explanation sample using local templates only."""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import select

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.db.models import (  # noqa: E402
    FrozenTestLabel,
    Job,
    Label,
    Match,
    Profile,
    SkillsTaxonomy,
)
from app.db.session import get_session_factory  # noqa: E402
from app.matching.explanations import (  # noqa: E402
    _template_explanation,
    validate_explanation,
)
from app.profile.routes import DEFAULT_PROFILE_USER_ID  # noqa: E402

SAMPLE_SIZE = 100
SEED = 36001


def main() -> None:
    with get_session_factory()() as db:
        profile = db.scalar(select(Profile).where(Profile.user_id == DEFAULT_PROFILE_USER_ID))
        if profile is None:
            raise RuntimeError("The default profile is not seeded.")
        rows = db.execute(
            select(Match, Job)
            .join(
                Label,
                (Label.profile_id == Match.profile_id) & (Label.job_id == Match.job_id),
            )
            .join(Job, Job.id == Match.job_id)
            .where(
                Match.profile_id == profile.id,
                Job.is_tech.is_(True),
                ~select(FrozenTestLabel.id)
                .where(
                    FrozenTestLabel.profile_id == profile.id,
                    FrozenTestLabel.job_id == Job.id,
                )
                .exists(),
            )
            .order_by(Job.id)
        ).all()
        if len(rows) < SAMPLE_SIZE:
            raise RuntimeError(
                f"Need {SAMPLE_SIZE} labeled TECH matches for the explanation sample; "
                f"found {len(rows)}."
            )
        selected = sorted(
            random.Random(SEED).sample(rows, SAMPLE_SIZE),
            key=lambda row: row[1].id,
        )
        taxonomy = {
            entry.canonical: entry for entry in db.scalars(select(SkillsTaxonomy)).all()
        }
        legacy_rejections: list[dict[str, Any]] = []
        template_rejections: list[dict[str, Any]] = []
        ungrounded_template_count = 0
        for match, job in selected:
            old_issues = validate_explanation(
                match.explanation,
                match.components_json,
                taxonomy,
            )
            if old_issues and len(legacy_rejections) < 5:
                legacy_rejections.append(
                    {
                        "job_id": job.id,
                        "title": job.title,
                        "reason": "; ".join(old_issues),
                    }
                )
            explanation = _template_explanation(match.components_json)
            issues = validate_explanation(explanation, match.components_json, taxonomy)
            if issues:
                template_rejections.append(
                    {
                        "job_id": job.id,
                        "title": job.title,
                        "explanation": explanation,
                        "reason": "; ".join(issues),
                    }
                )
            if any(issue.startswith("Unallowed skills mentioned:") for issue in issues):
                ungrounded_template_count += 1
            match.explanation = explanation
            match.explanation_source = "template"
        db.commit()
        audit = {
            "sample_size": SAMPLE_SIZE,
            "seed": SEED,
            "llm_generated": 0,
            "template_generated": SAMPLE_SIZE,
            "llm_calls": 0,
            "llm_rejections": None,
            "template_rejections": template_rejections,
            "template_rejection_rate_pct": 100.0 * len(template_rejections) / SAMPLE_SIZE,
            "template_ungrounded_share_pct": 100.0 * ungrounded_template_count / SAMPLE_SIZE,
            "legacy_rejections_before_regeneration": legacy_rejections,
            "external_llm_note": (
                "No external LLM calls were made; explanations were generated locally from "
                "saved components to avoid sending profile/job data to a third party."
            ),
        }
        output_path = REPO_ROOT / "data" / "phase36_explanation_audit.json"
        output_path.write_text(
            json.dumps(audit, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    print(
        "Regenerated 100 explanations with provenance=template; LLM calls=0 "
        "(template-only by design; no rate-limit was encountered)."
    )
    print(f"Template validator rejections: {len(template_rejections)} / {SAMPLE_SIZE}.")
    print("Five prior rejected values (legacy blanks) with reasons:")
    for example in legacy_rejections:
        print(
            f"- job {example['job_id']} ({example['title']}): {example['reason']}"
        )
    print(f"Saved audit summary to {output_path.relative_to(REPO_ROOT)}.")


if __name__ == "__main__":
    main()
