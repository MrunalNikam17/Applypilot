"""Create a separate table for labels held out from fitting and tuning."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_frozen_test_labels"
down_revision: str | None = "0011_label_rechecks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "frozen_test_labels",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.Integer(), nullable=False),
        sa.Column("relevance", sa.SmallInteger(), nullable=True),
        sa.Column(
            "sampled_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("labeled_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "relevance IS NULL OR relevance IN (0, 1, 2)",
            name="ck_frozen_test_labels_relevance",
        ),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["profile_id"], ["profiles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("profile_id", "job_id", name="uq_frozen_test_labels_profile_job"),
    )
    op.create_index("ix_frozen_test_labels_profile_id", "frozen_test_labels", ["profile_id"])
    op.create_index("ix_frozen_test_labels_job_id", "frozen_test_labels", ["job_id"])


def downgrade() -> None:
    op.drop_index("ix_frozen_test_labels_job_id", table_name="frozen_test_labels")
    op.drop_index("ix_frozen_test_labels_profile_id", table_name="frozen_test_labels")
    op.drop_table("frozen_test_labels")
