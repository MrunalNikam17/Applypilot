"""Track embedding input hashes and store profile vectors."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision: str = "0008_embedding_fingerprints"
down_revision: str | None = "0007_skill_stats"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("embedding_hash", sa.String(length=64), nullable=True))
    op.add_column(
        "skills_taxonomy",
        sa.Column("embedding_hash", sa.String(length=64), nullable=True),
    )
    op.add_column("profiles", sa.Column("embedding", Vector(384), nullable=True))
    op.add_column(
        "profiles",
        sa.Column("embedding_hash", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("profiles", "embedding_hash")
    op.drop_column("profiles", "embedding")
    op.drop_column("skills_taxonomy", "embedding_hash")
    op.drop_column("jobs", "embedding_hash")
