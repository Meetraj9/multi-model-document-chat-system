from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Index, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from docchat_core.database import Base
from docchat_core.documents import string_enum
from docchat_core.settings import CoreSettings


class ModelPurpose(StrEnum):
    DETAILS = "details"
    REGIONS = "regions"


class ModelUsage(Base):
    """What the model cost while reading a document. Kept when the document is deleted."""

    __tablename__ = "model_usage"
    __table_args__ = (
        Index("ix_model_usage_owner_created", "owner_id", "created_at"),
        Index("ix_model_usage_document", "document_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    document_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL")
    )
    owner_id: Mapped[str] = mapped_column(String(255))
    purpose: Mapped[ModelPurpose] = mapped_column(string_enum(ModelPurpose))
    calls: Mapped[int]
    input_tokens: Mapped[int]
    cached_input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    cost_usd: Mapped[float] = mapped_column(Numeric(12, 6, asdecimal=False))
    duration_ms: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TokenCounts(Protocol):
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int


def cost_usd(counter: TokenCounts, settings: CoreSettings) -> float:
    new_input = counter.input_tokens - counter.cached_input_tokens
    per_million = (
        new_input * settings.model_input_price
        + counter.cached_input_tokens * settings.model_cached_input_price
        + counter.output_tokens * settings.model_output_price
    )
    return per_million / 1_000_000
