"""Persist match versions and individual profile project embeddings."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision: str = "0009_match_scoring_foundation"
down_revision: str | None = "0008_embedding_fingerprints"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "matches",
        sa.Column(
            "weights_version",
            sa.String(length=64),
            server_default="legacy-v0",
            nullable=False,
        ),
    )
    op.add_column(
        "matches",
        sa.Column("profile_hash", sa.String(length=64), server_default="", nullable=False),
    )
    op.create_table(
        "profile_project_embeddings",
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.String(length=128), nullable=False),
        sa.Column("embedding", Vector(384), nullable=False),
        sa.Column("embedding_hash", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(["profile_id"], ["profiles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("profile_id", "project_id"),
    )


def downgrade() -> None:
    op.drop_table("profile_project_embeddings")
    op.drop_column("matches", "profile_hash")
    op.drop_column("matches", "weights_version")
