"""Seed a fresh database with a fictitious profile, job, and precomputed vectors."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

import httpx
import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import (
    Job,
    JobSkill,
    Profile,
    ProfileProjectEmbedding,
    SkillStats,
    SkillsTaxonomy,
)
from app.db.session import get_session_factory
from app.ingestion.base import BaseConnector
from app.ingestion.connectors.ashby import AshbyConnector
from app.ingestion.connectors.greenhouse import GreenhouseConnector
from app.ingestion.connectors.lever import LeverConnector
from app.matching.embeddings import (
    embedding_fingerprint,
    job_embedding_text,
    load_embedding_model,
    profile_embedding_text,
    profile_project_text,
)
from app.matching.scoring import compute_profile_matches, persist_match_computations
from app.profile.routes import DEFAULT_PROFILE_USER_ID
from app.profile.schema import ProfileSchema, ProjectRecord

ROOT = Path(__file__).resolve().parents[1]
EMBEDDINGS_PATH = ROOT / "data" / "demo_embeddings.json"
MODEL_NAME = "BAAI/bge-small-en-v1.5"
RESUME_TEXT = (
    "Fictional candidate profile for the ApplyPilot local demo. "
    "Experience building analytics projects with Python and SQL."
)
PROFILE_DATA: dict[str, Any] = {
    "education": [],
    "experience": [],
    "projects": [
        {
            "id": "project-analytics",
            "name": "Community Insights Dashboard",
            "description": "Built a small analytics dashboard for public community datasets.",
            "tech_stack": ["Python", "SQL"],
            "metrics": [],
        }
    ],
    "skills": [
        {
            "canonical": "Python",
            "source_terms": ["Python 3"],
            "evidence_refs": ["project-analytics"],
            "verification_status": "verified",
        },
        {
            "canonical": "SQL",
            "source_terms": [],
            "evidence_refs": ["project-analytics"],
            "verification_status": "verified",
        },
    ],
    "sections": {},
}
JOB_DATA: dict[str, Any] = {
    "source": "applypilot_demo",
    "external_id": "sample-backend-role-v1",
    "company": "Northstar Labs",
    "title": "Junior Backend Engineer",
    "description_raw": (
        "Build reliable services and data APIs with Python, SQL, and FastAPI. "
        "Collaborate with product and engineering teams. Docker experience is a plus."
    ),
    "location": "Bengaluru, India",
    "is_tech": True,
    "remote_type": "hybrid",
    "role_type": "engineering",
    "seniority": "junior",
    "domain": "backend",
    "min_exp": 0.0,
    "max_exp": 2.0,
    "url": "https://example.com/jobs/junior-backend-engineer",
}
JOB_SKILLS = [("Python", True), ("SQL", True), ("FastAPI", True), ("Docker", False)]
TAXONOMY = {
    "Python": (["Python 3", "python"], "programming_languages"),
    "SQL": (["Structured Query Language"], "databases"),
    "FastAPI": (["Fast API"], "frameworks"),
    "Docker": (["containerization"], "tools"),
}


def demo_embedding_texts() -> dict[str, str]:
    profile = Profile(
        raw_resume_text=RESUME_TEXT,
        parsed_json=ProfileSchema.model_validate(PROFILE_DATA).model_dump(mode="json"),
    )
    job = Job(**JOB_DATA)
    project = ProjectRecord.model_validate(PROFILE_DATA["projects"][0])
    return {
        "profile": profile_embedding_text(profile),
        "project": profile_project_text(project),
        "job": job_embedding_text(
            job, [skill for skill, required in JOB_SKILLS if required]
        ),
    }


def generate_precomputed_embeddings() -> None:
    settings = get_settings()
    if settings.embedding_model != MODEL_NAME:
        raise ValueError(
            f"Demo vectors were generated for {MODEL_NAME}; "
            f"configured model is {settings.embedding_model}."
        )
    texts = demo_embedding_texts()
    encoder = load_embedding_model(MODEL_NAME)
    encode = encoder.encode
    vectors = encode(
        list(texts.values()),
        normalize_embeddings=True,
        show_progress_bar=False,
    ).tolist()
    payload = {
        "model": MODEL_NAME,
        "text_fingerprints": {
            key: embedding_fingerprint(MODEL_NAME, value) for key, value in texts.items()
        },
        "vectors": dict(zip(texts, vectors, strict=True)),
    }
    EMBEDDINGS_PATH.write_text(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=True) + "\n",
        encoding="utf-8",
    )
    print(f"Wrote precomputed demo vectors to {EMBEDDINGS_PATH}")


def _read_precomputed_embeddings() -> dict[str, list[float]]:
    if not EMBEDDINGS_PATH.is_file():
        raise FileNotFoundError(f"Precomputed demo vectors are missing: {EMBEDDINGS_PATH}")
    payload = json.loads(EMBEDDINGS_PATH.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Precomputed demo vectors must be a JSON object.")
    if payload.get("model") != get_settings().embedding_model:
        raise ValueError(
            "The embedding model setting does not match data/demo_embeddings.json."
        )
    vectors = payload.get("vectors")
    if not isinstance(vectors, dict):
        raise ValueError("Precomputed demo vectors are missing their vector object.")
    texts = demo_embedding_texts()
    for key, text in texts.items():
        expected_hash = embedding_fingerprint(MODEL_NAME, text)
        if payload.get("text_fingerprints", {}).get(key) != expected_hash:
            raise ValueError(f"Precomputed demo {key} embedding does not match the sample data.")
        vector = vectors.get(key)
        if (
            not isinstance(vector, list)
            or len(vector) != 384
            or any(not isinstance(value, (int, float)) for value in vector)
        ):
            raise ValueError(f"Precomputed demo {key} vector must contain 384 values.")
    return {
        key: [float(value) for value in vectors[key]]
        for key in texts
    }


def seed_demo(db: Session) -> bool:
    existing_profile = db.scalar(
        select(Profile).where(Profile.user_id == DEFAULT_PROFILE_USER_ID)
    )
    existing_jobs = db.scalar(select(Job.id).limit(1))
    if existing_profile is not None or existing_jobs is not None:
        print("Database already contains profile or job data; demo seed skipped.")
        return False

    vectors = _read_precomputed_embeddings()
    parsed_profile = ProfileSchema.model_validate(PROFILE_DATA).model_dump(mode="json")
    profile = Profile(
        user_id=DEFAULT_PROFILE_USER_ID,
        raw_resume_text=RESUME_TEXT,
        parsed_json=parsed_profile,
        embedding=vectors["profile"],
        embedding_hash=embedding_fingerprint(MODEL_NAME, demo_embedding_texts()["profile"]),
    )
    job = Job(
        **JOB_DATA,
        dedupe_hash=hashlib.sha256(
            f"{JOB_DATA['source']}:{JOB_DATA['external_id']}".encode()
        ).hexdigest(),
    )
    db.add_all([profile, job])
    for canonical, (aliases, category) in TAXONOMY.items():
        db.add(SkillsTaxonomy(canonical=canonical, aliases=aliases, category=category))
        db.add(
            SkillStats(
                skill_canonical=canonical,
                tech_job_count=1,
                total_tech_jobs=1,
                idf_weight=1.0,
            )
        )
    db.flush()
    for canonical, required in JOB_SKILLS:
        db.add(
            JobSkill(
                job_id=job.id,
                skill_canonical=canonical,
                required=required,
                source="rule",
            )
        )
    db.add(
        ProfileProjectEmbedding(
            profile_id=profile.id,
            project_id="project-analytics",
            embedding=vectors["project"],
            embedding_hash=embedding_fingerprint(MODEL_NAME, demo_embedding_texts()["project"]),
        )
    )
    db.flush()
    computations = compute_profile_matches(db, profile)
    if len(computations) != 1 or computations[0].job_id != job.id:
        raise RuntimeError("Demo seed must produce exactly one sample match.")
    persist_match_computations(db, profile.id, computations)
    print("Seeded one fictitious demo profile, job, and current match.")
    return True


async def _fetch_real_postings(source: str, limit: int) -> list[Any]:
    payload = yaml.safe_load(
        (ROOT / "data" / "companies.yaml").read_text(encoding="utf-8")
    )
    companies = payload.get("companies", []) if isinstance(payload, dict) else []
    postings: list[Any] = []
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        for company in companies:
            if not isinstance(company, dict):
                continue
            ats = str(company.get("ats") or "").strip().casefold()
            if source != "all" and ats != source:
                continue
            name = str(company.get("name") or "").strip()
            slug = str(company.get("slug") or "").strip()
            if not name or not slug:
                continue
            connector: BaseConnector
            if ats == "greenhouse":
                connector = GreenhouseConnector(slug, name)
            elif ats == "lever":
                connector = LeverConnector(slug, name)
            elif ats == "ashby":
                connector = AshbyConnector(slug, name)
            else:
                continue
            try:
                normalized = await connector.fetch_normalized(client)
            except httpx.HTTPError:
                continue
            postings.extend(normalized)
            if len(postings) >= limit:
                break
    return postings[:limit]


def seed_real_postings(db: Session, *, source: str, limit: int) -> int:
    """Add at most 500 public postings with original URLs and source labels."""
    limit = min(max(limit, 1), 500)
    postings = asyncio.run(_fetch_real_postings(source, limit))
    profile = db.scalar(
        select(Profile).where(Profile.user_id == DEFAULT_PROFILE_USER_ID)
    )
    if profile is None:
        seed_demo(db)
        profile = db.scalar(
            select(Profile).where(Profile.user_id == DEFAULT_PROFILE_USER_ID)
        )
    if profile is None:
        raise RuntimeError("Fictitious demo profile could not be initialized.")

    added = 0
    for posting in postings:
        if db.scalar(
            select(Job.id).where(
                Job.source == posting.source,
                Job.external_id == posting.external_id,
            )
        ) is not None:
            continue
        job = Job(
            source=posting.source,
            external_id=posting.external_id,
            company=posting.company,
            title=posting.title,
            description_raw=posting.description_raw,
            location=posting.location,
            is_tech=True,
            remote_type=posting.remote_type,
            role_type=posting.role_type,
            seniority=posting.seniority,
            domain=posting.domain,
            min_exp=posting.min_exp,
            max_exp=posting.max_exp,
            posted_at=posting.posted_at,
            url=posting.url,
            dedupe_hash=posting.dedupe_hash,
        )
        db.add(job)
        added += 1
    db.commit()

    computations = compute_profile_matches(db, profile)
    persist_match_computations(db, profile.id, computations)
    print(
        f"Real-posting mode loaded {added} postings from {source}; "
        f"precomputed matches for {len(computations)} TECH jobs."
    )
    return added


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--generate-embeddings",
        action="store_true",
        help="Generate the checked-in sample vectors (requires the embedding model).",
    )
    parser.add_argument(
        "--real-postings",
        action="store_true",
        help="Load up to 500 public Greenhouse/Lever/Ashby postings.",
    )
    parser.add_argument(
        "--source",
        choices=["all", "greenhouse", "lever", "ashby"],
        default="all",
        help="Limit real-posting seeding to one public ATS source.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=500,
        help="Maximum number of real postings to load (1-500).",
    )
    args = parser.parse_args()
    if args.generate_embeddings:
        generate_precomputed_embeddings()
        return
    factory = get_session_factory()
    with factory() as db:
        try:
            if args.real_postings:
                seed_real_postings(db, source=args.source, limit=args.limit)
            else:
                seed_demo(db)
        except Exception:
            db.rollback()
            raise


if __name__ == "__main__":
    main()
