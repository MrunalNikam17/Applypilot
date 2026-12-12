"""Allow long multi-location job descriptions."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_job_location_text"
down_revision: str | None = "0005_ingestion_board_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "jobs",
        "location",
        existing_type=sa.String(length=255),
        type_=sa.Text(),
        existing_nullable=True,
    )


def downgrade() -> None:
    op.alter_column(
        "jobs",
        "location",
        existing_type=sa.Text(),
        type_=sa.String(length=255),
        existing_nullable=True,
    )
