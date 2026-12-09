"""Nightly ingestion worker entrypoint."""

from __future__ import annotations

import asyncio

from redis import Redis

from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.db.session import get_session_factory
from app.extraction.jd_extractor import HybridJDExtractor
from app.extraction.llm_client import LLMClient
from app.extraction.taxonomy import SkillNormalizer
from app.ingestion.pipeline import IngestionPipeline

logger = get_logger(__name__)


def _connect_redis(redis_url: str) -> Redis | None:
    try:
        client = Redis.from_url(redis_url, socket_connect_timeout=2)
        client.ping()
        return client
    except Exception:
        logger.warning("Redis unavailable; proceeding without LLM cache.")
        return None


async def run_nightly_ingest(
    *,
    limit: int | None = None,
    use_llm: bool = True,
    llm_limit: int | None = None,
    filter_tech_roles: bool = True,
) -> None:
    """Execute one idempotent ingestion pass across all configured sources."""
    settings = get_settings()
    configure_logging(settings.ingest_log_level)

    redis_client = _connect_redis(settings.redis_url)
    normalizer = SkillNormalizer.from_yaml()
    llm_client = LLMClient(redis_client=redis_client)
    extractor = HybridJDExtractor(normalizer=normalizer, llm_client=llm_client)

    session_factory = get_session_factory()
    with session_factory() as db:
        pipeline = IngestionPipeline(db, normalizer=normalizer, extractor=extractor)
        connectors = pipeline.build_default_connectors(filter_tech_roles=filter_tech_roles)
        summary = await pipeline.run(
            connectors,
            limit=limit,
            use_llm=use_llm and settings.llm_enable_extraction,
            llm_limit=llm_limit,
        )
        logger.info(
            "Nightly ingestion complete",
            extra={
                "extra": {
                    "fetched": summary.total_fetched,
                    "inserted": summary.total_inserted,
                    "updated": summary.total_updated,
                    "duplicates": summary.total_duplicates,
                    "errors": summary.total_errors,
                }
            },
        )


if __name__ == "__main__":
    asyncio.run(run_nightly_ingest())
