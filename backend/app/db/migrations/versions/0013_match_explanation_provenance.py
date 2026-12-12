"""Track whether saved match explanations came from the LLM or a template."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013_explanation_source"
down_revision: str | None = "0012_frozen_test_labels"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "matches",
        sa.Column("explanation_source", sa.String(length=16), nullable=True),
    )
    op.create_check_constraint(
        "ck_matches_explanation_source",
        "matches",
        "explanation_source IS NULL OR explanation_source IN ('llm', 'template')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_matches_explanation_source", "matches", type_="check")
    op.drop_column("matches", "explanation_source")
