"""Remove verification_status from stored profile skills while preserving all data.

Revision ID: 0016_remove_verification_status
Revises: 0015_match_recompute_status
Create Date: 2026-12-18
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016_remove_verification_status"
down_revision: str | None = "0015_match_recompute_status"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _compute_profile_hash(
    parsed_json: dict[str, object],
    raw_resume_text: str,
    skill_rows: list[tuple[str, str, list[str]]],
) -> str:
    content = {
        "parsed_json": parsed_json,
        "raw_resume_text": raw_resume_text,
        "profile_skills": [
            {
                "canonical": canonical,
                "level": level,
                "evidence_refs": sorted(evidence_refs or []),
            }
            for canonical, level, evidence_refs in sorted(skill_rows, key=lambda item: item[0])
        ],
    }
    serialized = json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serialized.encode()).hexdigest()


def upgrade() -> None:
    bind = op.get_bind()
    profiles = bind.execute(
        sa.text("SELECT id, raw_resume_text, parsed_json FROM profiles")
    ).fetchall()
    for profile_id, raw_resume_text, parsed_json in profiles:
        if not isinstance(parsed_json, dict):
            continue
        skills = parsed_json.get("skills")
        if not isinstance(skills, list):
            continue
        changed = False
        cleaned_skills: list[object] = []
        for skill in skills:
            if isinstance(skill, dict) and "verification_status" in skill:
                updated_skill = {k: v for k, v in skill.items() if k != "verification_status"}
                cleaned_skills.append(updated_skill)
                changed = True
            else:
                cleaned_skills.append(skill)
        if not changed:
            continue

        updated_parsed = dict(parsed_json)
        updated_parsed["skills"] = cleaned_skills
        skill_rows = bind.execute(
            sa.text(
                "SELECT skill_canonical, level, evidence_refs "
                "FROM profile_skills WHERE profile_id = :pid"
            ),
            {"pid": profile_id},
        ).fetchall()
        new_hash = _compute_profile_hash(
            updated_parsed,
            raw_resume_text or "",
            [(r[0], r[1], list(r[2] or [])) for r in skill_rows],
        )
        bind.execute(
            sa.text("UPDATE profiles SET parsed_json = CAST(:pj AS jsonb) WHERE id = :pid"),
            {"pj": json.dumps(updated_parsed), "pid": profile_id},
        )
        bind.execute(
            sa.text("UPDATE matches SET profile_hash = :h WHERE profile_id = :pid"),
            {"h": new_hash, "pid": profile_id},
        )


def downgrade() -> None:
    # Keep data intact; verification_status is intentionally omitted.
    pass
