"""pages and elements"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Files are now stored under a different path, so earlier uploads cannot be parsed.
    op.execute(
        "UPDATE documents SET status = 'failed', error_code = 'upload_again', "
        "error_message = 'Upload this file again to process it.' WHERE status <> 'failed'"
    )
    op.drop_column("documents", "storage_key")
    op.create_table(
        "pages",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("method", sa.String(32)),
        sa.Column("width", sa.Float()),
        sa.Column("height", sa.Float()),
        sa.Column("ocr_confidence", sa.Float()),
        sa.Column("duration_ms", sa.Integer()),
        sa.Column("error_code", sa.String(64)),
        sa.Column("error_message", sa.Text()),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("document_id", "number"),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_pages_status_updated", "pages", ["status", "updated_at"])
    op.create_table(
        "elements",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("heading_level", sa.Integer()),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("left", sa.Float(), nullable=False),
        sa.Column("top", sa.Float(), nullable=False),
        sa.Column("right", sa.Float(), nullable=False),
        sa.Column("bottom", sa.Float(), nullable=False),
        sa.Column("table", postgresql.JSONB()),
        sa.PrimaryKeyConstraint("document_id", "page_number", "position"),
        sa.ForeignKeyConstraint(
            ["document_id", "page_number"],
            ["pages.document_id", "pages.number"],
            ondelete="CASCADE",
        ),
    )


def downgrade() -> None:
    op.drop_table("elements")
    op.drop_table("pages")
    op.add_column("documents", sa.Column("storage_key", sa.String(255)))
