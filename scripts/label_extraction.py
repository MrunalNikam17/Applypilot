"""Hand-label required and nice-to-have skills for a random TECH-job sample."""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import select

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.db.models import Job, JobSkill  # noqa: E402
from app.db.session import get_session_factory  # noqa: E402
from app.eval.extraction_metrics import field_metrics  # noqa: E402

DEFAULT_LABEL_PATH = REPO_ROOT / "data" / "eval_sets" / "skill_labels.json"


def _read_labels(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
        raise ValueError(f"Skill labels file has an invalid shape: {path}")
    return payload


def _write_labels(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(rows, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def _skill_input(field: str) -> list[str]:
    value = input(f"{field} skills (canonical names separated by ';', blank for none): ")
    return sorted({term.strip() for term in value.split(";") if term.strip()})


def label_jobs(count: int, seed: int, path: Path = DEFAULT_LABEL_PATH) -> None:
    if count < 1:
        raise ValueError("The labeling count must be positive.")
    labels = _read_labels(path)
    already_labeled = {int(row["job_id"]) for row in labels}
    with get_session_factory()() as db:
        jobs = db.scalars(
            select(Job).where(Job.is_tech.is_(True)).order_by(Job.id)
        ).all()
        pending = [job for job in jobs if job.id not in already_labeled]
        if len(pending) < count:
            raise RuntimeError(f"Only {len(pending)} unlabeled TECH jobs remain; need {count}.")
        sample = random.Random(seed).sample(pending, count)
        for index, job in enumerate(sample, start=1):
            print(f"\nSkill annotation {index}/{count}: {job.title}")
            print(f"Company: {job.company}")
            print((job.description_raw or "")[:3000])
            required = _skill_input("Required")
            nice_to_have = _skill_input("Nice-to-have")
            labels.append(
                {
                    "job_id": job.id,
                    "required_skills": required,
                    "nice_to_have_skills": nice_to_have,
                }
            )
            _write_labels(path, labels)
    print(f"Saved {len(labels)} labeled jobs to {path.relative_to(REPO_ROOT)}.")


def report(path: Path = DEFAULT_LABEL_PATH) -> dict[str, dict[str, float | int]]:
    labels = _read_labels(path)
    if not labels:
        raise RuntimeError(f"No skill annotations found at {path}.")
    with get_session_factory()() as db:
        job_ids = [int(row["job_id"]) for row in labels]
        extracted = db.execute(
            select(JobSkill.job_id, JobSkill.skill_canonical, JobSkill.required, JobSkill.source)
            .where(JobSkill.job_id.in_(job_ids))
            .order_by(JobSkill.job_id, JobSkill.skill_canonical, JobSkill.source)
        ).all()

    sources_by_job: dict[int, dict[str, dict[str, set[str]]]] = {}
    for job_id, skill, required, source in extracted:
        fields = sources_by_job.setdefault(
            job_id,
            {
                name: {"rule": set(), "llm": set()}
                for name in ("required_skills", "nice_to_have_skills")
            },
        )
        field = "required_skills" if required else "nice_to_have_skills"
        if source in {"rule", "llm"}:
            fields[field][source].add(skill.casefold())

    results: dict[str, dict[str, float | int]] = {}
    for field in ("required_skills", "nice_to_have_skills"):
        gold = [
            {str(skill).casefold() for skill in row.get(field, [])}
            for row in labels
        ]
        for method in ("rule-only", "llm-only", "combined"):
            predicted = []
            for row in labels:
                sources = sources_by_job.get(int(row["job_id"]), {}).get(
                    field, {"rule": set(), "llm": set()}
                )
                if method == "rule-only":
                    predicted.append(sources["rule"])
                elif method == "llm-only":
                    predicted.append(sources["llm"])
                else:
                    predicted.append(sources["rule"] | sources["llm"])
            results[f"{field}:{method}"] = field_metrics(gold, predicted)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=50)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--labels", type=Path, default=DEFAULT_LABEL_PATH)
    parser.add_argument(
        "--report",
        action="store_true",
        help="Report metrics from completed labels",
    )
    args = parser.parse_args()
    if args.report:
        for name, result in report(args.labels).items():
            print(
                f"{name}: precision={result['precision']:.3f}, "
                f"recall={result['recall']:.3f}, F1={result['f1']:.3f} "
                f"(gold={result['gold']}, predicted={result['predicted']})"
            )
        return
    label_jobs(args.count, args.seed, args.labels)


if __name__ == "__main__":
    main()
