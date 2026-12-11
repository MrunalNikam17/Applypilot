"""Split ingestion skips into limit and duplicate counts."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_split_skips"
down_revision: str | None = "0002_run_counts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "ingestion_runs",
        sa.Column("skipped_limit", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "ingestion_runs",
        sa.Column("skipped_duplicate", sa.Integer(), server_default="0", nullable=False),
    )
    op.execute(
        sa.text(
            """
            UPDATE ingestion_runs
            SET skipped_duplicate = duplicate_count,
                skipped_limit = GREATEST(skipped_count - duplicate_count, 0)
            """
        )
    )


def downgrade() -> None:
    op.drop_column("ingestion_runs", "skipped_duplicate")
    op.drop_column("ingestion_runs", "skipped_limit")
