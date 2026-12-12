"""Rebuild rule-extracted job skills from stored descriptions without refetching jobs."""

from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import delete, insert, select

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.db.models import Job, JobSkill  # noqa: E402
from app.db.session import get_session_factory  # noqa: E402
from app.extraction.jd_extractor import RuleJDExtractor  # noqa: E402
from app.extraction.taxonomy import SkillNormalizer  # noqa: E402
from app.ingestion.schemas import infer_domain, infer_seniority, is_tech_role  # noqa: E402


def main() -> None:
    extractor = RuleJDExtractor(SkillNormalizer.from_yaml())
    session_factory = get_session_factory()
    with session_factory() as db:
        db.execute(delete(JobSkill).where(JobSkill.source == "rule"))
        processed = 0
        inserted_skills = 0
        pending: list[dict[str, object]] = []
        for job in db.scalars(select(Job).order_by(Job.id)).yield_per(250):
            extraction = extractor.extract(
                title=job.title,
                description=job.description_raw,
                location=job.location,
            )
            job.is_tech = is_tech_role(job.title)
            job.role_type = extraction.role_type
            job.domain = infer_domain(job.title, job.description_raw)
            if extraction.min_exp is not None:
                job.min_exp = extraction.min_exp
            if extraction.max_exp is not None:
                job.max_exp = extraction.max_exp
            job.seniority = infer_seniority(job.title, job.min_exp)
            for skill in extraction.required_skills:
                pending.append(
                    {
                        "job_id": job.id,
                        "skill_canonical": skill,
                        "required": True,
                        "source": "rule",
                    }
                )
            for skill in extraction.nice_to_have_skills:
                pending.append(
                    {
                        "job_id": job.id,
                        "skill_canonical": skill,
                        "required": False,
                        "source": "rule",
                    }
                )
            processed += 1
            if len(pending) >= 2000:
                db.execute(insert(JobSkill), pending)
                inserted_skills += len(pending)
                pending.clear()
        if pending:
            db.execute(insert(JobSkill), pending)
            inserted_skills += len(pending)
        db.commit()
        print(f"Jobs re-extracted: {processed}")
        print(f"Rule skill rows rebuilt: {inserted_skills}")


if __name__ == "__main__":
    main()
