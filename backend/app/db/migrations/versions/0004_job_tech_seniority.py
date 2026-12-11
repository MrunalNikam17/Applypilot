"""Add technical-role flag and separate junior seniority."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.ingestion.schemas import infer_seniority, is_tech_role

revision: str = "0004_job_tech_seniority"
down_revision: str | None = "0003_split_skips"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "jobs",
        sa.Column("is_tech", sa.Boolean(), server_default=sa.false(), nullable=False),
    )

    connection = op.get_bind()
    rows = connection.execute(sa.text("SELECT id, title FROM jobs")).all()
    updates = [
        {
            "job_id": job_id,
            "is_tech": is_tech_role(title),
            "seniority": infer_seniority(title),
        }
        for job_id, title in rows
    ]
    if updates:
        connection.execute(
            sa.text(
                "UPDATE jobs SET is_tech = :is_tech, seniority = :seniority "
                "WHERE id = :job_id"
            ),
            updates,
        )


def downgrade() -> None:
    op.execute("UPDATE jobs SET seniority = 'new_grad' WHERE seniority = 'junior'")
    op.drop_column("jobs", "is_tech")
