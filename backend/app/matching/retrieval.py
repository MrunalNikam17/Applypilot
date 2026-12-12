"""BM25 and pgvector retrieval with deterministic reciprocal-rank fusion."""

from __future__ import annotations

import re
import time
from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from typing import TypeVar

from sqlalchemy import Float, select, type_coerce
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import Job, JobSkill, Profile
from app.matching.embeddings import job_embedding_text, profile_embedding_text
from app.matching.filters import build_hard_filters

T = TypeVar("T", bound=Hashable)
RETRIEVAL_CANDIDATE_LIMIT = 100
RRF_K = 60
RERANK_LIMIT = 20
_TOKEN_RE = re.compile(r"[a-z0-9+#.]+")


@dataclass(frozen=True)
class RetrievedJob:
    """A job with deterministic RRF rank and optional cross-encoder score."""

    job: Job
    rrf_score: float
    reranker_score: float | None = None


@dataclass(frozen=True)
class RetrievalTimings:
    """Latency in milliseconds for every retrieval stage."""

    bm25_ms: float
    dense_ms: float
    rrf_ms: float
    reranker_ms: float
    total_ms: float


@dataclass(frozen=True)
class RetrievalResult:
    """Fused candidates, final results, and stage measurements."""

    bm25_count: int
    dense_count: int
    fused_count: int
    candidates: list[RetrievedJob]
    results: list[RetrievedJob]
    timings: RetrievalTimings


def tokenize(text: str) -> list[str]:
    """Tokenize query and job text consistently for BM25."""
    return _TOKEN_RE.findall(text.casefold())


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[T]],
    *,
    k: int = RRF_K,
    limit: int = RETRIEVAL_CANDIDATE_LIMIT,
) -> list[tuple[T, float]]:
    """Fuse one-based rankings using RRF and deterministic tie-breaking."""
    if k < 0:
        raise ValueError("RRF k must be nonnegative.")
    if limit < 0:
        raise ValueError("RRF result limit must be nonnegative.")

    scores: dict[T, float] = {}
    for ranking in rankings:
        seen: set[T] = set()
        rank = 0
        for item in ranking:
            if item in seen:
                continue
            seen.add(item)
            rank += 1
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    ordered = sorted(scores.items(), key=lambda item: (-item[1], str(item[0])))
    return ordered[:limit]


def _required_skills_by_job(db: Session) -> dict[int, list[str]]:
    skills: dict[int, set[str]] = {}
    for job_id, canonical in db.execute(
        select(JobSkill.job_id, JobSkill.skill_canonical).where(JobSkill.required.is_(True))
    ).all():
        skills.setdefault(job_id, set()).add(canonical)
    return {job_id: sorted(values) for job_id, values in skills.items()}


def _rank_bm25(
    db: Session,
    profile_text: str,
    settings: Settings,
    limit: int,
) -> tuple[list[int], dict[int, Job], dict[int, str]]:
    try:
        from rank_bm25 import BM25Okapi
    except ImportError as exc:
        raise RuntimeError("Install the optional rank-bm25 dependency for retrieval.") from exc

    jobs = db.scalars(
        select(Job).where(*build_hard_filters(settings)).order_by(Job.id)
    ).all()
    required_skills = _required_skills_by_job(db)
    documents = {
        job.id: job_embedding_text(job, required_skills.get(job.id, []))
        for job in jobs
    }
    tokenized_documents = [tokenize(documents[job.id]) for job in jobs]
    query_tokens = tokenize(profile_text)
    if not jobs or not query_tokens:
        return [], {job.id: job for job in jobs}, documents

    model = BM25Okapi(tokenized_documents)
    scores = model.get_scores(query_tokens)
    ranked = sorted(
        zip(jobs, scores, strict=True),
        key=lambda item: (-float(item[1]), item[0].id),
    )
    return (
        [job.id for job, _ in ranked[:limit]],
        {job.id: job for job in jobs},
        documents,
    )


def _rank_dense(
    db: Session,
    profile: Profile,
    settings: Settings,
    limit: int,
) -> list[int]:
    if db.bind is None or db.bind.dialect.name != "postgresql":
        raise RuntimeError("Dense pgvector retrieval requires PostgreSQL.")
    if profile.embedding is None:
        raise ValueError("Profile embedding is missing; run scripts/embed_data.py first.")

    distance = type_coerce(Job.embedding.op("<=>")(profile.embedding), Float)
    rows = db.execute(
        select(Job.id, distance.label("distance"))
        .where(
            *build_hard_filters(settings),
            Job.embedding.is_not(None),
        )
        .order_by(distance, Job.id)
        .limit(limit)
    ).all()
    return [int(job_id) for job_id, _ in rows]


def retrieve_profile_jobs(
    db: Session,
    profile: Profile,
    *,
    settings: Settings | None = None,
    candidate_limit: int = RETRIEVAL_CANDIDATE_LIMIT,
    final_limit: int = RERANK_LIMIT,
) -> RetrievalResult:
    """Retrieve filtered BM25 and dense candidates, fuse with RRF, and optionally rerank."""
    config = settings or get_settings()
    started = time.perf_counter()
    query_text = profile_embedding_text(profile)

    bm25_started = time.perf_counter()
    bm25_ids, job_by_id, document_by_id = _rank_bm25(
        db, query_text, config, candidate_limit
    )
    bm25_ms = (time.perf_counter() - bm25_started) * 1000

    dense_started = time.perf_counter()
    dense_ids = _rank_dense(db, profile, config, candidate_limit)
    dense_ms = (time.perf_counter() - dense_started) * 1000

    rrf_started = time.perf_counter()
    fused = reciprocal_rank_fusion([bm25_ids, dense_ids], limit=candidate_limit)
    all_fused_ids = [job_id for job_id, _ in fused]
    for job in db.scalars(select(Job).where(Job.id.in_(all_fused_ids))).all():
        job_by_id[job.id] = job
    candidates = [
        RetrievedJob(job=job_by_id[job_id], rrf_score=score)
        for job_id, score in fused
        if job_id in job_by_id
    ]
    rrf_ms = (time.perf_counter() - rrf_started) * 1000

    reranker_ms = 0.0
    results = candidates[:final_limit]
    if config.retrieval_reranker_enabled and candidates:
        from sentence_transformers import CrossEncoder

        rerank_started = time.perf_counter()
        reranker = CrossEncoder(config.retrieval_reranker_model)
        pairs = [
            (query_text, document_by_id.get(item.job.id, item.job.title))
            for item in candidates
        ]
        raw_scores = reranker.predict(pairs)
        tolist = getattr(raw_scores, "tolist", None)
        values = tolist() if callable(tolist) else raw_scores
        scores = [float(score) for score in values]
        reranked = [
            RetrievedJob(
                job=item.job,
                rrf_score=item.rrf_score,
                reranker_score=score,
            )
            for item, score in zip(candidates, scores, strict=True)
        ]
        results = sorted(
            reranked,
            key=lambda item: (
                -(item.reranker_score if item.reranker_score is not None else float("-inf")),
                -item.rrf_score,
                item.job.id,
            ),
        )[:final_limit]
        reranker_ms = (time.perf_counter() - rerank_started) * 1000

    return RetrievalResult(
        bm25_count=len(bm25_ids),
        dense_count=len(dense_ids),
        fused_count=len(candidates),
        candidates=candidates,
        results=results,
        timings=RetrievalTimings(
            bm25_ms=bm25_ms,
            dense_ms=dense_ms,
            rrf_ms=rrf_ms,
            reranker_ms=reranker_ms,
            total_ms=(time.perf_counter() - started) * 1000,
        ),
    )
