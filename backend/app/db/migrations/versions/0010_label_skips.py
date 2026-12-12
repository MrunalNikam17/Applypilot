"""Persist skipped jobs in resumable relevance-labeling sessions."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_label_skips"
down_revision: str | None = "0009_match_scoring_foundation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "label_skips",
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.Integer(), nullable=False),
        sa.Column(
            "skipped_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["profile_id"], ["profiles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("profile_id", "job_id"),
    )


def downgrade() -> None:
    op.drop_table("label_skips")
