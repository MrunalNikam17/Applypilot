"""Add skipped and failed counts to ingestion runs."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_run_counts"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "ingestion_runs",
        sa.Column("skipped_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "ingestion_runs",
        sa.Column("failed_count", sa.Integer(), server_default="0", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("ingestion_runs", "failed_count")
    op.drop_column("ingestion_runs", "skipped_count")
