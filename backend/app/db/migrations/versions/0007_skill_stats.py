"""Store inverse document frequency statistics for skills in TECH jobs."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_skill_stats"
down_revision: str | None = "0006_job_location_text"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "skill_stats",
        sa.Column("skill_canonical", sa.String(length=128), nullable=False),
        sa.Column("tech_job_count", sa.Integer(), nullable=False),
        sa.Column("total_tech_jobs", sa.Integer(), nullable=False),
        sa.Column("idf_weight", sa.Float(), nullable=False),
        sa.Column(
            "computed_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "tech_job_count >= 0",
            name="ck_skill_stats_nonnegative_job_count",
        ),
        sa.CheckConstraint(
            "total_tech_jobs >= 0",
            name="ck_skill_stats_nonnegative_total",
        ),
        sa.CheckConstraint(
            "tech_job_count <= total_tech_jobs",
            name="ck_skill_stats_job_count_within_total",
        ),
        sa.ForeignKeyConstraint(
            ["skill_canonical"],
            ["skills_taxonomy.canonical"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("skill_canonical"),
    )


def downgrade() -> None:
    op.drop_table("skill_stats")
