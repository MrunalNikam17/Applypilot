"""CLI entrypoint for idempotent job ingestion."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from uuid import uuid4

from redis import Redis

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.core.config import get_settings  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from app.db.session import get_session_factory  # noqa: E402
from app.extraction.jd_extractor import HybridJDExtractor  # noqa: E402
from app.extraction.llm_client import LLMClient  # noqa: E402
from app.extraction.taxonomy import SkillNormalizer  # noqa: E402
from app.ingestion.pipeline import IngestionPipeline  # noqa: E402


def _get_redis(url: str) -> Redis | None:
    try:
        client = Redis.from_url(url, socket_connect_timeout=2)
        client.ping()
        return client
    except Exception:
        return None


async def _run(args: argparse.Namespace) -> None:
    settings = get_settings()
    configure_logging(settings.ingest_log_level)
    run_id = args.resume_run or str(uuid4())
    print(f"Ingestion run ID: {run_id}")

    redis_client = _get_redis(settings.redis_url)
    normalizer = SkillNormalizer.from_yaml()
    llm_client = LLMClient(redis_client=redis_client) if not args.no_llm else None
    extractor = HybridJDExtractor(normalizer=normalizer, llm_client=llm_client)

    session_factory = get_session_factory()
    with session_factory() as db:
        pipeline = IngestionPipeline(db, normalizer=normalizer, extractor=extractor)
        connectors = pipeline.build_default_connectors(
            filter_tech_roles=not args.include_all_roles
        )
        summary = await pipeline.run(
            connectors,
            limit=args.limit,
            use_llm=(not args.no_llm) and settings.llm_enable_extraction,
            llm_limit=args.llm_limit,
            smart_llm=args.llm_smart,
            run_id=run_id,
        )

    print("\n=== Ingestion Summary ===")
    print(f"Run ID: {summary.run_id}")
    print(
        f"{'Source':14s} | {'Fetched':>8s} | {'Inserted':>8s} | "
        f"{'Updated':>8s} | {'Skip-limit':>10s} | {'Skip-dupe':>9s} | {'Failed':>6s}"
    )
    print("-" * 106)
    for src, st in sorted(summary.by_source.items()):
        print(
            f"{src:14s} | {st.fetched_count:8d} | {st.inserted_count:8d} | "
            f"{st.updated_count:8d} | {st.skipped_limit:10d} | "
            f"{st.skipped_duplicate:9d} | {st.failed_count:6d}"
        )
    print("-" * 106)
    print(
        f"{'TOTAL':14s} | {summary.total_fetched:8d} | {summary.total_inserted:8d} | "
        f"{summary.total_updated:8d} | {summary.total_skipped_limit:10d} | "
        f"{summary.total_skipped_duplicate:9d} | {summary.total_failed:6d}"
    )
    print(
        f"\nLLM extraction: {summary.total_llm_success} succeeded, "
        f"{summary.total_llm_fallback} fell back (rate-limit/error), "
        f"{summary.total_llm_skipped} skipped (rule-only)"
    )
    print("\nBoard progress:")
    for board, stats in sorted(summary.by_board.items()):
        print(
            f"  {board:32s} | fetched={stats.fetched_count:5d} "
            f"inserted={stats.inserted_count:5d} updated={stats.updated_count:5d} "
            f"skipped={stats.skipped_count:5d} failed={stats.failed_count:3d} "
            f"status={stats.status}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run ApplyPilot job ingestion pipeline.")
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Max jobs to process per source (negative values disable the limit)",
    )
    parser.add_argument(
        "--llm-limit",
        type=int,
        default=None,
        help="Max jobs to send to LLM extraction in this run",
    )
    parser.add_argument(
        "--llm-smart",
        action="store_true",
        default=True,
        help="(Default) Run LLM extraction only on weak rule extractions or priority roles",
    )
    parser.add_argument(
        "--no-llm",
        action="store_true",
        help="Run deterministic rule extraction only without LLM calls",
    )
    parser.add_argument(
        "--include-all-roles",
        action="store_true",
        help="Ingest non-tech roles as well instead of filtering to tech/AI/data/intern roles",
    )
    parser.add_argument(
        "--resume-run",
        default=None,
        help="Resume a previous ingestion run ID, skipping boards already completed in it",
    )
    args = parser.parse_args()
    asyncio.run(_run(args))


if __name__ == "__main__":
    main()
