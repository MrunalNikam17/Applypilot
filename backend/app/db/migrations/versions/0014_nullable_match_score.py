"""Allow missing required-skill data to produce a null displayed score."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014_nullable_match_score"
down_revision: str | None = "0013_explanation_source"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "matches",
        "score",
        existing_type=sa.Float(),
        nullable=True,
    )


def downgrade() -> None:
    op.alter_column(
        "matches",
        "score",
        existing_type=sa.Float(),
        nullable=False,
    )
