"""Track resumable ingestion progress per board."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_ingestion_board_runs"
down_revision: str | None = "0004_job_tech_seniority"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ingestion_board_runs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("connector_key", sa.String(length=128), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("fetched_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("inserted_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("updated_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("skipped_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("skipped_limit", sa.Integer(), server_default="0", nullable=False),
        sa.Column("skipped_duplicate", sa.Integer(), server_default="0", nullable=False),
        sa.Column("failed_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("llm_calls_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("llm_success_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("llm_fallback_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("llm_skipped_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "run_id",
            "connector_key",
            name="uq_ingestion_board_runs_run_connector",
        ),
    )
    op.create_index(
        "ix_ingestion_board_runs_run_id", "ingestion_board_runs", ["run_id"]
    )
    op.create_index(
        "ix_ingestion_board_runs_source", "ingestion_board_runs", ["source"]
    )


def downgrade() -> None:
    op.drop_index("ix_ingestion_board_runs_source", table_name="ingestion_board_runs")
    op.drop_index("ix_ingestion_board_runs_run_id", table_name="ingestion_board_runs")
    op.drop_table("ingestion_board_runs")
