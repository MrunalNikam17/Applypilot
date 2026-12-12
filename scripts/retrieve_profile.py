"""Retrieve the best jobs for the local profile using BM25, pgvector, and RRF."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from sqlalchemy import select  # noqa: E402

from app.db.models import Profile  # noqa: E402
from app.db.session import get_session_factory  # noqa: E402
from app.matching.retrieval import retrieve_profile_jobs  # noqa: E402
from app.profile.routes import DEFAULT_PROFILE_USER_ID  # noqa: E402


def main() -> None:
    """Run retrieval and print per-stage latency and ranked jobs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=20, help="Number of final jobs to print")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit must be positive")

    with get_session_factory()() as db:
        profile = db.scalar(
            select(Profile).where(Profile.user_id == DEFAULT_PROFILE_USER_ID)
        )
        if profile is None:
            raise RuntimeError("The local profile is not seeded.")
        result = retrieve_profile_jobs(db, profile, final_limit=args.limit)

    print(
        f"Latency ms: BM25={result.timings.bm25_ms:.1f}, "
        f"dense_pgvector={result.timings.dense_ms:.1f}, "
        f"RRF={result.timings.rrf_ms:.1f}, "
        f"reranker={result.timings.reranker_ms:.1f}, "
        f"total={result.timings.total_ms:.1f}"
    )
    print(
        f"Candidates: BM25={result.bm25_count}, dense={result.dense_count}, "
        f"fused={result.fused_count}; showing={len(result.results)}"
    )
    for rank, item in enumerate(result.results, start=1):
        reranker = (
            f", reranker={item.reranker_score:.4f}"
            if item.reranker_score is not None
            else ""
        )
        print(
            f"{rank:02d}. {item.job.title} — {item.job.company} "
            f"(RRF={item.rrf_score:.6f}{reranker})"
        )


if __name__ == "__main__":
    main()
