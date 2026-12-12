"""Store blind second-pass relevance labels separately."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_label_rechecks"
down_revision: str | None = "0010_label_skips"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "label_rechecks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.Integer(), nullable=False),
        sa.Column("relevance", sa.SmallInteger(), nullable=False),
        sa.Column(
            "relabeled_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["profile_id"], ["profiles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("profile_id", "job_id", name="uq_label_rechecks_profile_job"),
    )
    op.create_index("ix_label_rechecks_profile_id", "label_rechecks", ["profile_id"])
    op.create_index("ix_label_rechecks_job_id", "label_rechecks", ["job_id"])


def downgrade() -> None:
    op.drop_index("ix_label_rechecks_job_id", table_name="label_rechecks")
    op.drop_index("ix_label_rechecks_profile_id", table_name="label_rechecks")
    op.drop_table("label_rechecks")
