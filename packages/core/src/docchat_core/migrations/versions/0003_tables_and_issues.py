"""tables and issues"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("parser_version", sa.String(64)))
    op.create_index("ix_documents_sha256", "documents", ["sha256"])
    op.add_column("pages", sa.Column("content_key", sa.String(64)))
    op.add_column("pages", sa.Column("source_dpi", sa.Float()))
    op.add_column("pages", sa.Column("text_coverage", sa.Float()))
    op.add_column("pages", sa.Column("rotation", sa.Integer(), server_default="0", nullable=False))
    op.add_column(
        "pages", sa.Column("reused", sa.Boolean(), server_default=sa.false(), nullable=False)
    )
    op.add_column(
        "pages",
        sa.Column("unread", postgresql.JSONB(), server_default=sa.text("'[]'"), nullable=False),
    )
    op.alter_column("pages", "unread", server_default=None)
    op.create_index("ix_pages_content_key", "pages", ["content_key"])
    op.create_table(
        "tables",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("title", sa.Text()),
        sa.Column("context", sa.Text()),
        sa.Column("columns", postgresql.JSONB(), nullable=False),
        sa.Column("places", postgresql.JSONB(), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("scale", sa.BigInteger()),
        sa.Column("flags", postgresql.JSONB(), nullable=False),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_tables_document_position", "tables", ["document_id", "position"])
    op.create_table(
        "issues",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("severity", sa.String(32), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("page", sa.Integer()),
        sa.Column("region", postgresql.JSONB()),
        sa.PrimaryKeyConstraint("document_id", "position"),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
    )
    # Pages parsed earlier lack what tables need, so the worker processes those documents again.
    op.execute("DELETE FROM pages")
    op.execute(
        "UPDATE documents SET status = 'uploaded', attempts = 0, page_count = NULL "
        "WHERE status IN ('parsing', 'completed', 'completed_with_issues')"
    )


def downgrade() -> None:
    op.drop_table("issues")
    op.drop_table("tables")
    op.drop_index("ix_pages_content_key", "pages")
    for column in ("unread", "reused", "rotation", "text_coverage", "source_dpi", "content_key"):
        op.drop_column("pages", column)
    op.drop_index("ix_documents_sha256", "documents")
    op.drop_column("documents", "parser_version")
