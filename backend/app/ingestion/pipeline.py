"""Idempotent job ingestion pipeline connecting boards, extraction, and persistence."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import uuid4

import httpx
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import get_logger
from app.db.models import IngestionBoardRun, IngestionRun, Job, JobSkill
from app.extraction.jd_extractor import HybridExtractionResult, HybridJDExtractor
from app.extraction.taxonomy import SkillNormalizer, seed_taxonomy_db
from app.ingestion.base import BaseConnector
from app.ingestion.company_loader import build_board_connector, load_companies
from app.ingestion.connectors.adzuna import AdzunaConnector
from app.ingestion.connectors.remotive import RemotiveConnector
from app.ingestion.schemas import NormalizedJob, infer_seniority, is_tech_role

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
    llm_calls_count: int = 0
    llm_success_count: int = 0
    llm_fallback_count: int = 0
    llm_skipped_count: int = 0
    status: str = "pending"


@dataclass
class IngestionSummary:
    """Aggregate statistics returned by an ingestion run."""

    run_id: str = ""
    by_source: dict[str, SourceStats] = field(default_factory=dict)
    by_board: dict[str, SourceStats] = field(default_factory=dict)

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
    def total_llm_calls(self) -> int:
        return sum(s.llm_calls_count for s in self.by_source.values())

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
    seniority = infer_seniority(job_data.title, min_exp)
    is_tech = is_tech_role(job_data.title)
    role_type = (extraction.effective_role_type or job_data.role_type) if is_tech else "other"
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
        existing.is_tech = is_tech
        existing.remote_type = remote_type
        existing.role_type = role_type
        existing.seniority = seniority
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
            is_tech=is_tech,
            remote_type=remote_type,
            role_type=role_type,
            seniority=seniority,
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
    ) -> tuple[BaseConnector, list[NormalizedJob], bool]:
        async with sem:
            try:
                jobs = await connector.fetch_normalized(client)
                return connector, jobs, False
            except Exception as exc:
                logger.warning("Connector %s failed: %s", connector.connector_key, exc)
                return connector, [], True

    @staticmethod
    def _stats_from_board_run(board_run: IngestionBoardRun) -> SourceStats:
        return SourceStats(
            source=board_run.source,
            fetched_count=board_run.fetched_count,
            inserted_count=board_run.inserted_count,
            updated_count=board_run.updated_count,
            skipped_count=board_run.skipped_count,
            skipped_limit=board_run.skipped_limit,
            skipped_duplicate=board_run.skipped_duplicate,
            failed_count=board_run.failed_count,
            duplicate_count=board_run.skipped_duplicate,
            llm_calls_count=board_run.llm_calls_count,
            llm_success_count=board_run.llm_success_count,
            llm_fallback_count=board_run.llm_fallback_count,
            llm_skipped_count=board_run.llm_skipped_count,
            status=board_run.status,
        )

    @staticmethod
    def _add_stats(target: SourceStats, value: SourceStats) -> None:
        target.fetched_count += value.fetched_count
        target.inserted_count += value.inserted_count
        target.updated_count += value.updated_count
        target.skipped_count += value.skipped_count
        target.skipped_limit += value.skipped_limit
        target.skipped_duplicate += value.skipped_duplicate
        target.failed_count += value.failed_count
        target.duplicate_count += value.duplicate_count
        target.llm_calls_count += value.llm_calls_count
        target.llm_success_count += value.llm_success_count
        target.llm_fallback_count += value.llm_fallback_count
        target.llm_skipped_count += value.llm_skipped_count

    @staticmethod
    def _print_board_progress(connector_key: str, stats: SourceStats) -> None:
        print(
            f"Board {connector_key}: fetched={stats.fetched_count} "
            f"inserted={stats.inserted_count} updated={stats.updated_count} "
            f"skipped={stats.skipped_count} failed={stats.failed_count} "
            f"status={stats.status}"
        )

    async def run(
        self,
        connectors: list[BaseConnector] | None = None,
        *,
        limit: int | None = None,
        use_llm: bool = True,
        llm_limit: int | None = None,
        smart_llm: bool = False,
        run_id: str | None = None,
        seed_taxonomy: bool = True,
        http_client: httpx.AsyncClient | None = None,
    ) -> IngestionSummary:
        """Fetch jobs from connectors, extract skills, and persist idempotently."""
        settings = get_settings()
        active_run_id = run_id or str(uuid4())
        if seed_taxonomy:
            seed_taxonomy_db(self.db, self.normalizer)

        active_connectors = (
            connectors if connectors is not None else self.build_default_connectors()
        )
        connectors_by_key = {connector.connector_key: connector for connector in active_connectors}
        if len(connectors_by_key) != len(active_connectors):
            raise ValueError("Ingestion connector keys must be unique within a run.")

        sem = asyncio.Semaphore(self.concurrency)
        summary = IngestionSummary(run_id=active_run_id)
        started_at = datetime.now(UTC)

        existing_runs = {
            board_run.connector_key: board_run
            for board_run in self.db.scalars(
                select(IngestionBoardRun).where(IngestionBoardRun.run_id == active_run_id)
            ).all()
        }
        board_runs: dict[str, IngestionBoardRun] = {}
        pending_connectors: list[BaseConnector] = []
        processed_by_source: dict[str, int] = {}
        for connector_key, connector in connectors_by_key.items():
            board_run = existing_runs.get(connector_key)
            if board_run is None:
                board_run = IngestionBoardRun(
                    run_id=active_run_id,
                    connector_key=connector_key,
                    source=connector.source_name,
                    status="pending",
                )
                self.db.add(board_run)
            board_runs[connector_key] = board_run

            if board_run.status == "completed":
                board_stats = self._stats_from_board_run(board_run)
                summary.by_board[connector_key] = board_stats
                source_stats = summary.by_source.setdefault(
                    connector.source_name, SourceStats(source=connector.source_name)
                )
                self._add_stats(source_stats, board_stats)
                processed_by_source[connector.source_name] = (
                    processed_by_source.get(connector.source_name, 0)
                    + board_stats.fetched_count
                    - board_stats.skipped_limit
                )
                self._print_board_progress(connector_key, board_stats)
                continue

            board_run.source = connector.source_name
            board_run.status = "running"
            board_run.started_at = started_at
            board_run.finished_at = None
            board_run.fetched_count = 0
            board_run.inserted_count = 0
            board_run.updated_count = 0
            board_run.skipped_count = 0
            board_run.skipped_limit = 0
            board_run.skipped_duplicate = 0
            board_run.failed_count = 0
            pending_connectors.append(connector)

        self.db.commit()
        llm_calls_used = (
            self.db.scalar(
                select(func.coalesce(func.sum(IngestionBoardRun.llm_calls_count), 0)).where(
                    IngestionBoardRun.run_id == active_run_id
                )
            )
            or 0
        )
        llm_call_limit = settings.llm_max_calls_per_run
        if llm_limit is not None:
            llm_call_limit = min(llm_call_limit, max(llm_limit, 0))

        owns_client = http_client is None
        client = http_client or httpx.AsyncClient(
            timeout=self.timeout_seconds,
            headers={"User-Agent": "ApplyPilot/0.1 (+https://github.com/applypilot)"},
            follow_redirects=True,
        )

        try:
            tasks = [
                self._fetch_connector(conn, client, sem)
                for conn in pending_connectors
            ]
            fetched_batches = await asyncio.gather(*tasks)
            llm_ready = bool(
                use_llm
                and self.extractor.llm_client
                and self.extractor.llm_client.is_configured
            )

            for connector, jobs, failed in fetched_batches:
                connector_key = connector.connector_key
                source_name = connector.source_name
                board_run = board_runs[connector_key]
                board_stats = SourceStats(source=source_name, status="running")
                summary.by_board[connector_key] = board_stats
                stats = summary.by_source.setdefault(source_name, SourceStats(source=source_name))
                stats.llm_calls_count += board_run.llm_calls_count
                stats.llm_success_count += board_run.llm_success_count
                stats.llm_fallback_count += board_run.llm_fallback_count
                stats.llm_skipped_count += board_run.llm_skipped_count
                board_stats.llm_calls_count = board_run.llm_calls_count
                board_stats.llm_success_count = board_run.llm_success_count
                board_stats.llm_fallback_count = board_run.llm_fallback_count
                board_stats.llm_skipped_count = board_run.llm_skipped_count

                if failed:
                    stats.failed_count += 1
                    board_stats.failed_count += 1
                    board_stats.status = "failed"
                    board_run.status = "failed"
                    board_run.failed_count = 1
                    self.db.commit()
                    self._print_board_progress(connector_key, board_stats)
                    continue

                stats.fetched_count += len(jobs)
                board_stats.fetched_count += len(jobs)
                if limit is None or limit < 0:
                    source_jobs = jobs
                else:
                    remaining = max(limit - processed_by_source.get(source_name, 0), 0)
                    source_jobs = jobs[:remaining]
                    limit_skipped = len(jobs) - len(source_jobs)
                    stats.skipped_limit += limit_skipped
                    stats.skipped_count += limit_skipped
                    board_stats.skipped_limit += limit_skipped
                    board_stats.skipped_count += limit_skipped
                processed_by_source[source_name] = (
                    processed_by_source.get(source_name, 0) + len(source_jobs)
                )

                for idx, job_data in enumerate(source_jobs, start=1):
                    allow_llm = llm_ready and llm_calls_used < llm_call_limit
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
                            job_data.domain == "ai_ml"
                            or job_data.role_type in {"sde", "intern", "research"}
                            or job_data.seniority in {"intern", "new_grad"}
                        )
                        allow_llm = rule_skill_count < 4 or is_priority_role

                    if allow_llm:
                        llm_calls_used += 1
                        stats.llm_calls_count += 1
                        board_run.llm_calls_count += 1
                        board_stats.llm_calls_count += 1
                        self.db.commit()

                    extraction = await self.extractor.extract(
                        title=job_data.title,
                        description=job_data.description_raw,
                        location=job_data.location,
                        use_llm=allow_llm,
                        http_client=client,
                    )
                    if extraction.llm_status == "success":
                        stats.llm_success_count += 1
                        board_stats.llm_success_count += 1
                        board_run.llm_success_count += 1
                    elif extraction.llm_status == "fallback":
                        stats.llm_fallback_count += 1
                        board_stats.llm_fallback_count += 1
                        board_run.llm_fallback_count += 1
                    else:
                        stats.llm_skipped_count += 1
                        board_stats.llm_skipped_count += 1
                        board_run.llm_skipped_count += 1

                    _, status = upsert_job_with_skills(self.db, job_data, extraction)
                    if status == "inserted":
                        stats.inserted_count += 1
                        board_stats.inserted_count += 1
                    elif status == "updated":
                        stats.updated_count += 1
                        board_stats.updated_count += 1
                    else:
                        stats.duplicate_count += 1
                        stats.skipped_duplicate += 1
                        stats.skipped_count += 1
                        board_stats.duplicate_count += 1
                        board_stats.skipped_duplicate += 1
                        board_stats.skipped_count += 1

                    if idx % 200 == 0:
                        self.db.commit()

                board_stats.status = "completed"
                board_run.status = "completed"
                board_run.fetched_count = board_stats.fetched_count
                board_run.inserted_count = board_stats.inserted_count
                board_run.updated_count = board_stats.updated_count
                board_run.skipped_count = board_stats.skipped_count
                board_run.skipped_limit = board_stats.skipped_limit
                board_run.skipped_duplicate = board_stats.skipped_duplicate
                board_run.failed_count = board_stats.failed_count
                board_run.finished_at = datetime.now(UTC)
                self.db.commit()
                self._print_board_progress(connector_key, board_stats)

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
