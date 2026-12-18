"""Add anonymous visitor profile fields and per-profile recompute status.

Revision ID: 0017_visitor_profiles
Revises: 0016_remove_verification_status
Create Date: 2026-12-18
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017_visitor_profiles"
down_revision: str | None = "0016_remove_verification_status"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "profiles",
        sa.Column(
            "is_owner",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "profiles",
        sa.Column("created_ip", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "profiles",
        sa.Column(
            "last_active_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index("ix_profiles_created_ip", "profiles", ["created_ip"])
    op.create_index("ix_profiles_last_active_at", "profiles", ["last_active_at"])

    # Mark existing owner profile without modifying matches, labels, or skills
    op.execute(
        "UPDATE profiles SET is_owner = true, last_active_at = now() "
        "WHERE user_id = 'phase2a-profile-seed'"
    )

    # Replace singleton match_recompute_status with profile_id-keyed table
    existing_status = op.get_bind().execute(
        sa.text(
            "SELECT run_id, state, processed, total, started_at "
            "FROM match_recompute_status ORDER BY id LIMIT 1"
        )
    ).first()
    owner_row = op.get_bind().execute(
        sa.text("SELECT id FROM profiles WHERE is_owner = true ORDER BY id LIMIT 1")
    ).first()

    op.drop_table("match_recompute_status")
    op.create_table(
        "match_recompute_status",
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("state", sa.String(length=16), nullable=False, server_default="idle"),
        sa.Column("processed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["profile_id"], ["profiles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("profile_id"),
    )
    if existing_status is not None and owner_row is not None:
        op.get_bind().execute(
            sa.text(
                "INSERT INTO match_recompute_status "
                "(profile_id, run_id, state, processed, total, started_at) "
                "VALUES (:pid, :run_id, :state, :processed, :total, :started_at)"
            ),
            {
                "pid": owner_row[0],
                "run_id": existing_status[0],
                "state": existing_status[1],
                "processed": existing_status[2],
                "total": existing_status[3],
                "started_at": existing_status[4],
            },
        )


def downgrade() -> None:
    op.drop_table("match_recompute_status")
    op.create_table(
        "match_recompute_status",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_id", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("state", sa.String(length=16), nullable=False, server_default="idle"),
        sa.Column("processed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.drop_index("ix_profiles_last_active_at", table_name="profiles")
    op.drop_index("ix_profiles_created_ip", table_name="profiles")
    op.drop_column("profiles", "last_active_at")
    op.drop_column("profiles", "created_ip")
    op.drop_column("profiles", "is_owner")
