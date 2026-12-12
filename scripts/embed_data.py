"""Batch embed changed TECH jobs, taxonomy skills, and profiles."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.core.config import get_settings  # noqa: E402
from app.db.session import get_session_factory  # noqa: E402
from app.matching.embeddings import embed_all, load_embedding_model  # noqa: E402


def main() -> None:
    """Load the configured model, refresh changed inputs, and report throughput."""
    settings = get_settings()
    encoder = load_embedding_model(settings.embedding_model)
    with get_session_factory()() as db:
        stats = embed_all(
            db,
            encoder,
            model_name=settings.embedding_model,
            batch_size=64,
        )

    print(
        f"Model: {settings.embedding_model}; TECH jobs embedded: {stats.jobs.updated}; "
        f"unchanged jobs skipped: {stats.jobs.skipped}; "
        f"job throughput: {stats.jobs.items_per_second:.2f} jobs/sec."
    )
    print(
        f"Taxonomy skills embedded: {stats.taxonomy.updated}; "
        f"unchanged skills skipped: {stats.taxonomy.skipped}."
    )
    print(
        f"Profiles embedded: {stats.profiles.updated}; "
        f"unchanged profiles skipped: {stats.profiles.skipped}; "
        f"total batch time: {stats.elapsed_seconds:.2f}s."
    )
    print(
        f"Project vectors embedded: {stats.projects.updated}; "
        f"unchanged projects skipped: {stats.projects.skipped}."
    )


if __name__ == "__main__":
    main()
