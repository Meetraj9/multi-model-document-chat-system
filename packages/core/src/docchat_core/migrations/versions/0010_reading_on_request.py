"""model reading on request, and indexing ahead"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("elements", sa.Column("model_reading", sa.String(length=32), nullable=True))
    op.add_column(
        "issues",
        sa.Column(
            "elements",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="[]",
            nullable=False,
        ),
    )
    op.add_column(
        "pages",
        sa.Column(
            "missing_pictures",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="[]",
            nullable=False,
        ),
    )
    op.add_column(
        "documents",
        sa.Column("details_read", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column(
        "documents",
        sa.Column("indexed_ahead", sa.Integer(), server_default="0", nullable=False),
    )
    # Documents read before this have had their one reading of details.
    op.execute(
        "UPDATE documents SET details_read = true "
        "WHERE status IN ('completed', 'completed_with_issues')"
    )
    op.create_table(
        "model_usage",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=True),
        sa.Column("owner_id", sa.String(length=255), nullable=False),
        sa.Column("purpose", sa.String(length=32), nullable=False),
        sa.Column("calls", sa.Integer(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("cached_input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_model_usage_owner_created", "model_usage", ["owner_id", "created_at"])
    op.create_index("ix_model_usage_document", "model_usage", ["document_id"])


def downgrade() -> None:
    op.drop_index("ix_model_usage_document", table_name="model_usage")
    op.drop_index("ix_model_usage_owner_created", table_name="model_usage")
    op.drop_table("model_usage")
    op.drop_column("documents", "indexed_ahead")
    op.drop_column("documents", "details_read")
    op.drop_column("pages", "missing_pictures")
    op.drop_column("issues", "elements")
    op.drop_column("elements", "model_reading")
