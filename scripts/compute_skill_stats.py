"""Recompute persisted IDF weights for skills in TECH job postings."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.db.session import get_session_factory  # noqa: E402
from app.matching.skill_stats import refresh_skill_stats  # noqa: E402


def main() -> None:
    """Refresh all skill statistics and print representative weights."""
    with get_session_factory()() as db:
        statistics = refresh_skill_stats(db)

    total_tech_jobs = statistics[0].total_tech_jobs if statistics else 0
    observed = [item for item in statistics if item.tech_job_count > 0]
    print(
        f"Computed IDF for {len(statistics)} taxonomy skills across "
        f"{total_tech_jobs} TECH jobs."
    )
    for item in sorted(observed, key=lambda row: (row.idf_weight, row.skill_canonical))[:10]:
        print(
            f"Common: {item.skill_canonical} "
            f"({item.tech_job_count}/{total_tech_jobs}, idf={item.idf_weight:.4f})"
        )
    for item in sorted(
        observed,
        key=lambda row: (-row.idf_weight, row.skill_canonical),
    )[:10]:
        print(
            f"Rare: {item.skill_canonical} "
            f"({item.tech_job_count}/{total_tech_jobs}, idf={item.idf_weight:.4f})"
        )


if __name__ == "__main__":
    main()
