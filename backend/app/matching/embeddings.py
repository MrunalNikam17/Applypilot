"""Batch generation of resumable job, taxonomy, and profile embeddings."""

from __future__ import annotations

import hashlib
import json
import textwrap
import time
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import Job, JobSkill, Profile, ProfileProjectEmbedding, SkillsTaxonomy
from app.extraction.jd_extractor import strip_boilerplate_sections
from app.profile.schema import ProjectRecord

EMBEDDING_DIMENSION = 384
DEFAULT_BATCH_SIZE = 64


@dataclass(frozen=True)
class EmbeddingBatchStats:
    """Counts and duration for one entity type's embedding pass."""

    updated: int
    skipped: int
    elapsed_seconds: float

    @property
    def items_per_second(self) -> float:
        return self.updated / self.elapsed_seconds if self.elapsed_seconds > 0 else 0.0


@dataclass(frozen=True)
class EmbeddingRunStats:
    """Summary for a complete embedding refresh."""

    jobs: EmbeddingBatchStats
    taxonomy: EmbeddingBatchStats
    profiles: EmbeddingBatchStats
    projects: EmbeddingBatchStats
    elapsed_seconds: float


def summarize_description(description: str, max_chars: int = 1800) -> str:
    """Create a deterministic extractive summary after removing common boilerplate."""
    cleaned = strip_boilerplate_sections(description)
    return textwrap.shorten(" ".join(cleaned.split()), width=max_chars, placeholder="...")


def job_embedding_text(job: Job, required_skills: list[str]) -> str:
    """Build the job vector input from title, description summary, and required skills."""
    skills = ", ".join(sorted(set(required_skills)))
    return (
        f"Title: {job.title}\n"
        f"Description summary: {summarize_description(job.description_raw)}\n"
        f"Required skills: {skills}"
    )


def embedding_fingerprint(model_name: str, text: str) -> str:
    """Hash both model identity and exact input to detect changed embeddings."""
    return hashlib.sha256(f"{model_name}\0{text}".encode()).hexdigest()


def load_embedding_model(model_name: str | None = None) -> object:
    """Load the configured Sentence Transformers model locally."""
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(model_name or get_settings().embedding_model)


def _encode_batch(encoder: object, texts: list[str], batch_size: int) -> list[list[float]]:
    encode = getattr(encoder, "encode", None)
    if not callable(encode):
        raise TypeError("Embedding encoder must provide an encode method.")
    encoded: Any = encode(
        texts,
        batch_size=batch_size,
        normalize_embeddings=True,
        show_progress_bar=False,
    )
    tolist = getattr(encoded, "tolist", None)
    rows: Any = tolist() if callable(tolist) else encoded
    vectors = [[float(value) for value in row] for row in rows]
    if len(vectors) != len(texts):
        raise ValueError("Embedding encoder returned an unexpected number of vectors.")
    if any(len(vector) != EMBEDDING_DIMENSION for vector in vectors):
        raise ValueError(f"Embedding vectors must have {EMBEDDING_DIMENSION} dimensions.")
    return vectors


def _batched(values: list[Any], batch_size: int) -> list[list[Any]]:
    if batch_size < 1:
        raise ValueError("Embedding batch size must be positive.")
    return [values[index : index + batch_size] for index in range(0, len(values), batch_size)]


def embed_tech_jobs(
    db: Session,
    encoder: object,
    *,
    model_name: str,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> EmbeddingBatchStats:
    """Embed changed TECH jobs and commit each batch so interrupted runs can resume."""
    started = time.perf_counter()
    jobs = db.scalars(
        select(Job).where(Job.is_tech.is_(True)).order_by(Job.id)
    ).all()
    required_skills_by_job: dict[int, set[str]] = {}
    for job_id, skill in db.execute(
        select(JobSkill.job_id, JobSkill.skill_canonical).where(JobSkill.required.is_(True))
    ).all():
        required_skills_by_job.setdefault(job_id, set()).add(skill)

    pending: list[tuple[Job, str, str]] = []
    for job in jobs:
        text = job_embedding_text(
            job, sorted(required_skills_by_job.get(job.id, set()))
        )
        fingerprint = embedding_fingerprint(model_name, text)
        if job.embedding is None or job.embedding_hash != fingerprint:
            pending.append((job, text, fingerprint))

    for batch in _batched(pending, batch_size):
        vectors = _encode_batch(encoder, [item[1] for item in batch], batch_size)
        for (job, _, fingerprint), vector in zip(batch, vectors, strict=True):
            job.embedding = vector
            job.embedding_hash = fingerprint
        db.commit()

    elapsed = time.perf_counter() - started
    return EmbeddingBatchStats(
        updated=len(pending),
        skipped=len(jobs) - len(pending),
        elapsed_seconds=elapsed,
    )


def embed_taxonomy(
    db: Session,
    encoder: object,
    *,
    model_name: str,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> EmbeddingBatchStats:
    """Embed taxonomy skills whose text or model has changed."""
    started = time.perf_counter()
    entries = db.scalars(select(SkillsTaxonomy).order_by(SkillsTaxonomy.canonical)).all()
    pending: list[tuple[SkillsTaxonomy, str, str]] = []
    for entry in entries:
        text = (
            f"Skill: {entry.canonical}\nCategory: {entry.category}\n"
            f"Aliases: {', '.join(sorted(entry.aliases))}"
        )
        fingerprint = embedding_fingerprint(model_name, text)
        if entry.embedding is None or entry.embedding_hash != fingerprint:
            pending.append((entry, text, fingerprint))

    for batch in _batched(pending, batch_size):
        vectors = _encode_batch(encoder, [item[1] for item in batch], batch_size)
        for (entry, _, fingerprint), vector in zip(batch, vectors, strict=True):
            entry.embedding = vector
            entry.embedding_hash = fingerprint
        db.commit()

    return EmbeddingBatchStats(
        updated=len(pending),
        skipped=len(entries) - len(pending),
        elapsed_seconds=time.perf_counter() - started,
    )


def profile_embedding_text(profile: Profile) -> str:
    """Serialize a profile deterministically for local semantic retrieval."""
    return json.dumps(
        {"parsed_profile": profile.parsed_json, "resume_text": profile.raw_resume_text},
        sort_keys=True,
        ensure_ascii=False,
    )


def profile_project_text(project: ProjectRecord) -> str:
    """Serialize an individual project for profile-to-job semantic comparison."""
    return (
        f"Project: {project.name}\n"
        f"Description: {project.description}\n"
        f"Technology stack: {', '.join(project.tech_stack)}\n"
        f"Metrics: {', '.join(project.metrics)}"
    )


def embed_profile_projects(
    db: Session,
    encoder: object,
    *,
    model_name: str,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> EmbeddingBatchStats:
    """Embed changed projects separately and remove vectors for deleted projects."""
    started = time.perf_counter()
    profiles = db.scalars(select(Profile).order_by(Profile.id)).all()
    projects_to_embed: list[tuple[int, str, str, str]] = []
    expected_keys: set[tuple[int, str]] = set()
    existing = {
        (row.profile_id, row.project_id): row
        for row in db.scalars(select(ProfileProjectEmbedding)).all()
    }

    for profile in profiles:
        raw_projects = profile.parsed_json.get("projects", [])
        if not isinstance(raw_projects, list):
            raise ValueError(f"Profile {profile.id} projects must be a list.")
        for index, raw_project in enumerate(raw_projects, start=1):
            project = ProjectRecord.model_validate(raw_project)
            project_id = project.id or f"project-{index}"
            text = profile_project_text(project)
            fingerprint = embedding_fingerprint(model_name, text)
            key = (profile.id, project_id)
            expected_keys.add(key)
            row = existing.get(key)
            if row is None or row.embedding_hash != fingerprint:
                projects_to_embed.append((profile.id, project_id, text, fingerprint))

    updated = 0
    for batch in _batched(projects_to_embed, batch_size):
        vectors = _encode_batch(encoder, [item[2] for item in batch], batch_size)
        for (profile_id, project_id, _, fingerprint), vector in zip(batch, vectors, strict=True):
            row = existing.get((profile_id, project_id))
            if row is None:
                row = ProfileProjectEmbedding(
                    profile_id=profile_id,
                    project_id=project_id,
                    embedding=vector,
                    embedding_hash=fingerprint,
                )
                db.add(row)
            else:
                row.embedding = vector
                row.embedding_hash = fingerprint
            updated += 1
        db.commit()

    removed = 0
    for key, row in existing.items():
        if key not in expected_keys:
            db.delete(row)
            removed += 1
    if removed:
        db.commit()

    return EmbeddingBatchStats(
        updated=updated,
        skipped=len(expected_keys) - updated,
        elapsed_seconds=time.perf_counter() - started,
    )


def embed_profiles(
    db: Session,
    encoder: object,
    *,
    model_name: str,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> EmbeddingBatchStats:
    """Embed profiles only when their structured profile content changes."""
    started = time.perf_counter()
    profiles = db.scalars(select(Profile).order_by(Profile.id)).all()
    pending: list[tuple[Profile, str, str]] = []
    for profile in profiles:
        text = profile_embedding_text(profile)
        fingerprint = embedding_fingerprint(model_name, text)
        if profile.embedding is None or profile.embedding_hash != fingerprint:
            pending.append((profile, text, fingerprint))

    for batch in _batched(pending, batch_size):
        vectors = _encode_batch(encoder, [item[1] for item in batch], batch_size)
        for (profile, _, fingerprint), vector in zip(batch, vectors, strict=True):
            profile.embedding = vector
            profile.embedding_hash = fingerprint
        db.commit()

    return EmbeddingBatchStats(
        updated=len(pending),
        skipped=len(profiles) - len(pending),
        elapsed_seconds=time.perf_counter() - started,
    )


def embed_all(
    db: Session,
    encoder: object,
    *,
    model_name: str,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> EmbeddingRunStats:
    """Refresh changed job, taxonomy, and profile embeddings."""
    started = time.perf_counter()
    jobs = embed_tech_jobs(
        db, encoder, model_name=model_name, batch_size=batch_size
    )
    taxonomy = embed_taxonomy(
        db, encoder, model_name=model_name, batch_size=batch_size
    )
    profiles = embed_profiles(
        db, encoder, model_name=model_name, batch_size=batch_size
    )
    projects = embed_profile_projects(
        db, encoder, model_name=model_name, batch_size=batch_size
    )
    return EmbeddingRunStats(
        jobs=jobs,
        taxonomy=taxonomy,
        profiles=profiles,
        projects=projects,
        elapsed_seconds=time.perf_counter() - started,
    )
