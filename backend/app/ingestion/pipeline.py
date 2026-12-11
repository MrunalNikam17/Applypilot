"""Idempotent job ingestion pipeline connecting boards, extraction, and persistence."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import get_logger
from app.db.models import IngestionRun, Job, JobSkill
from app.extraction.jd_extractor import HybridExtractionResult, HybridJDExtractor
from app.extraction.taxonomy import SkillNormalizer, seed_taxonomy_db
from app.ingestion.base import BaseConnector
from app.ingestion.company_loader import build_board_connector, load_companies
from app.ingestion.connectors.adzuna import AdzunaConnector
from app.ingestion.connectors.remotive import RemotiveConnector
from app.ingestion.schemas import NormalizedJob, is_tech_role

logger = get_logger(__name__)


@dataclass
class SourceStats:
    """Counters for a single ingestion source."""

    source: str
    fetched_count: int = 0
    inserted_count: int = 0
    updated_count: int = 0
    skipped_count: int = 0
    skipped_limit: int = 0
    skipped_duplicate: int = 0
    failed_count: int = 0
    duplicate_count: int = 0
    llm_success_count: int = 0
    llm_fallback_count: int = 0
    llm_skipped_count: int = 0


@dataclass
class IngestionSummary:
    """Aggregate statistics returned by an ingestion run."""

    by_source: dict[str, SourceStats] = field(default_factory=dict)

    @property
    def total_fetched(self) -> int:
        return sum(s.fetched_count for s in self.by_source.values())

    @property
    def total_inserted(self) -> int:
        return sum(s.inserted_count for s in self.by_source.values())

    @property
    def total_updated(self) -> int:
        return sum(s.updated_count for s in self.by_source.values())

    @property
    def total_duplicates(self) -> int:
        return sum(s.duplicate_count for s in self.by_source.values())

    @property
    def total_skipped(self) -> int:
        return sum(s.skipped_count for s in self.by_source.values())

    @property
    def total_skipped_limit(self) -> int:
        return sum(s.skipped_limit for s in self.by_source.values())

    @property
    def total_skipped_duplicate(self) -> int:
        return sum(s.skipped_duplicate for s in self.by_source.values())

    @property
    def total_failed(self) -> int:
        return sum(s.failed_count for s in self.by_source.values())

    @property
    def total_errors(self) -> int:
        """Backward-compatible alias for failed connector requests."""
        return self.total_failed

    @property
    def total_llm_success(self) -> int:
        return sum(s.llm_success_count for s in self.by_source.values())

    @property
    def total_llm_fallback(self) -> int:
        return sum(s.llm_fallback_count for s in self.by_source.values())

    @property
    def total_llm_skipped(self) -> int:
        return sum(s.llm_skipped_count for s in self.by_source.values())


def upsert_job_with_skills(
    db: Session,
    job_data: NormalizedJob,
    extraction: HybridExtractionResult,
) -> tuple[Job | None, str]:
    """Idempotently upsert a Job and its extracted JobSkills.

    Returns (job_instance_or_none, status) where status is 'inserted', 'updated', or 'duplicate'.
    """
    existing = db.execute(
        select(Job).where(
            Job.source == job_data.source,
            Job.external_id == job_data.external_id,
        )
    ).scalar_one_or_none()

    min_exp = (
        extraction.effective_min_exp
        if extraction.effective_min_exp is not None
        else job_data.min_exp
    )
    max_exp = (
        extraction.effective_max_exp
        if extraction.effective_max_exp is not None
        else job_data.max_exp
    )
    role_type = extraction.effective_role_type or job_data.role_type
    remote_type = (
        extraction.effective_remote_type
        if extraction.effective_remote_type != "unknown"
        else job_data.remote_type
    )

    if existing is not None:
        existing.company = job_data.company
        existing.title = job_data.title
        existing.description_raw = job_data.description_raw
        existing.location = job_data.location
        existing.is_tech = is_tech_role(job_data.title)
        existing.remote_type = remote_type
        existing.role_type = role_type
        existing.seniority = job_data.seniority
        existing.domain = job_data.domain
        existing.min_exp = min_exp
        existing.max_exp = max_exp
        existing.posted_at = job_data.posted_at
        existing.url = job_data.url
        job_row = existing
        status = "updated"
    else:
        dup_by_hash = db.execute(
            select(Job).where(Job.dedupe_hash == job_data.dedupe_hash)
        ).scalar_one_or_none()
        if dup_by_hash is not None:
            return None, "duplicate"

        job_row = Job(
            source=job_data.source,
            external_id=job_data.external_id,
            company=job_data.company,
            title=job_data.title,
            description_raw=job_data.description_raw,
            location=job_data.location,
            is_tech=is_tech_role(job_data.title),
            remote_type=remote_type,
            role_type=role_type,
            seniority=job_data.seniority,
            domain=job_data.domain,
            min_exp=min_exp,
            max_exp=max_exp,
            posted_at=job_data.posted_at,
            url=job_data.url,
            dedupe_hash=job_data.dedupe_hash,
        )
        db.add(job_row)
        db.flush()
        status = "inserted"

    # Replace skills per extraction source ('rule' and optionally 'llm') idempotently
    sources_present = {rec.source for rec in extraction.skill_records}
    if sources_present:
        db.execute(
            delete(JobSkill).where(
                JobSkill.job_id == job_row.id,
                JobSkill.source.in_(sources_present),
            )
        )
        for rec in extraction.skill_records:
            db.add(
                JobSkill(
                    job_id=job_row.id,
                    skill_canonical=rec.skill_canonical,
                    required=rec.required,
                    source=rec.source,
                )
            )

    return job_row, status


class IngestionPipeline:
    """Orchestrates concurrent fetching, extraction, deduplication, and DB persistence."""

    def __init__(
        self,
        db: Session,
        *,
        normalizer: SkillNormalizer | None = None,
        extractor: HybridJDExtractor | None = None,
        concurrency: int | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        settings = get_settings()
        self.db = db
        self.normalizer = normalizer or SkillNormalizer.from_yaml()
        self.extractor = extractor or HybridJDExtractor(self.normalizer)
        self.concurrency = concurrency or settings.ingest_concurrency
        self.timeout_seconds = timeout_seconds or settings.ingest_request_timeout

    def build_default_connectors(self, *, filter_tech_roles: bool = True) -> list[BaseConnector]:
        """Build all configured connectors (company ATS boards, Remotive, and Adzuna)."""
        settings = get_settings()
        connectors: list[BaseConnector] = []
        for board in load_companies():
            connectors.append(
                build_board_connector(board, filter_tech_roles=filter_tech_roles)
            )
        connectors.append(RemotiveConnector(filter_tech_roles=filter_tech_roles))
        connectors.append(
            AdzunaConnector(
                app_id=settings.adzuna_app_id,
                app_key=settings.adzuna_app_key,
                country=settings.adzuna_country,
                max_pages=settings.adzuna_max_pages,
                filter_tech_roles=filter_tech_roles,
            )
        )
        return connectors

    async def _fetch_connector(
        self,
        connector: BaseConnector,
        client: httpx.AsyncClient,
        sem: asyncio.Semaphore,
    ) -> tuple[str, list[NormalizedJob], bool]:
        async with sem:
            try:
                jobs = await connector.fetch_normalized(client)
                return connector.source_name, jobs, False
            except Exception as exc:
                logger.warning("Connector %s failed: %s", connector.source_name, exc)
                return connector.source_name, [], True

    async def run(
        self,
        connectors: list[BaseConnector] | None = None,
        *,
        limit: int | None = None,
        use_llm: bool = True,
        llm_limit: int | None = None,
        smart_llm: bool = False,
        seed_taxonomy: bool = True,
        http_client: httpx.AsyncClient | None = None,
    ) -> IngestionSummary:
        """Fetch jobs from connectors, extract skills, and persist idempotently."""
        if seed_taxonomy:
            seed_taxonomy_db(self.db, self.normalizer)

        active_connectors = (
            connectors if connectors is not None else self.build_default_connectors()
        )
        sem = asyncio.Semaphore(self.concurrency)
        summary = IngestionSummary()
        started_at = datetime.now(UTC)

        owns_client = http_client is None
        client = http_client or httpx.AsyncClient(
            timeout=self.timeout_seconds,
            headers={"User-Agent": "ApplyPilot/0.1 (+https://github.com/applypilot)"},
            follow_redirects=True,
        )

        try:
            tasks = [
                self._fetch_connector(conn, client, sem)
                for conn in active_connectors
            ]
            fetched_batches = await asyncio.gather(*tasks)

            collected_jobs: list[NormalizedJob] = []
            processed_by_source: dict[str, int] = {}
            for source_name, jobs, failed in fetched_batches:
                stats = summary.by_source.setdefault(source_name, SourceStats(source=source_name))
                if failed:
                    stats.failed_count += 1
                    continue
                stats.fetched_count += len(jobs)
                if limit is None or limit < 0:
                    source_jobs = jobs
                else:
                    remaining = max(limit - processed_by_source.get(source_name, 0), 0)
                    source_jobs = jobs[:remaining]
                    limit_skipped = len(jobs) - len(source_jobs)
                    stats.skipped_limit += limit_skipped
                    stats.skipped_count += limit_skipped
                processed_by_source[source_name] = (
                    processed_by_source.get(source_name, 0) + len(source_jobs)
                )
                collected_jobs.extend(source_jobs)

            llm_calls_used = 0
            llm_ready = bool(
                use_llm and self.extractor.llm_client and self.extractor.llm_client.is_configured
            )
            for idx, job_data in enumerate(collected_jobs, start=1):
                stats = summary.by_source.setdefault(
                    job_data.source, SourceStats(source=job_data.source)
                )
                allow_llm = llm_ready and (llm_limit is None or llm_calls_used < llm_limit)
                if allow_llm and smart_llm:
                    rule_preview = self.extractor.rule_extractor.extract(
                        title=job_data.title,
                        description=job_data.description_raw,
                        location=job_data.location,
                    )
                    rule_skill_count = len(rule_preview.required_skills) + len(
                        rule_preview.nice_to_have_skills
                    )
                    is_priority_role = (
                        job_data.role_type in {"intern", "research"}
                        or (
                            job_data.seniority in {"intern", "new_grad"}
                            and job_data.domain in {"ai_ml", "data", "backend"}
                        )
                    )
                    allow_llm = rule_skill_count < 4 or is_priority_role

                extraction = await self.extractor.extract(
                    title=job_data.title,
                    description=job_data.description_raw,
                    location=job_data.location,
                    use_llm=allow_llm,
                    http_client=client,
                )
                if extraction.llm_status == "success":
                    llm_calls_used += 1
                    stats.llm_success_count += 1
                elif extraction.llm_status == "fallback":
                    llm_calls_used += 1
                    stats.llm_fallback_count += 1
                else:
                    stats.llm_skipped_count += 1

                _, status = upsert_job_with_skills(self.db, job_data, extraction)
                if status == "inserted":
                    stats.inserted_count += 1
                elif status == "updated":
                    stats.updated_count += 1
                else:
                    stats.duplicate_count += 1
                    stats.skipped_duplicate += 1
                    stats.skipped_count += 1

                if idx % 200 == 0:
                    self.db.commit()

            finished_at = datetime.now(UTC)
            for source_name, stats in summary.by_source.items():
                self.db.add(
                    IngestionRun(
                        source=source_name,
                        fetched_count=stats.fetched_count,
                        inserted_count=stats.inserted_count,
                        updated_count=stats.updated_count,
                        skipped_count=stats.skipped_count,
                        skipped_limit=stats.skipped_limit,
                        skipped_duplicate=stats.skipped_duplicate,
                        failed_count=stats.failed_count,
                        duplicate_count=stats.duplicate_count,
                        error_count=stats.failed_count,
                        started_at=started_at,
                        finished_at=finished_at,
                    )
                )
            self.db.commit()
            return summary
        finally:
            if owns_client:
                await client.aclose()
