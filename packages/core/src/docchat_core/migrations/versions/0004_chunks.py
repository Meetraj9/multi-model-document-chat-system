"""chunks"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "chunks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("page", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("heading_path", postgresql.JSONB(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("regions", postgresql.JSONB(), nullable=False),
        sa.Column("table_id", sa.Uuid()),
        sa.Column("content_key", sa.String(64), nullable=False),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("document_id", "position"),
    )
    # Documents finished earlier only lack this stage.
    op.execute(
        "UPDATE documents SET status = 'indexing', attempts = 0 "
        "WHERE status IN ('completed', 'completed_with_issues')"
    )


def downgrade() -> None:
    op.drop_table("chunks")
    op.execute("UPDATE documents SET status = 'building_tables' WHERE status = 'indexing'")
