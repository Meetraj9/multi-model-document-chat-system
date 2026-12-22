from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel
from sqlalchemy import DateTime, ForeignKey, Index, Numeric, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from docchat_core.database import Base
from docchat_core.documents import string_enum
from docchat_core.tables import TablePlace


class MessageStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    ANSWERED = "answered"
    # Some of the question is answered, and the rest is not in the documents.
    PARTLY_ANSWERED = "partly_answered"
    REFUSED = "refused"
    # Not about the user's documents, so it was not looked up.
    DECLINED = "declined"
    FAILED = "failed"
    CANCELLED = "cancelled"


ACTIVE_MESSAGE_STATUSES = frozenset({MessageStatus.QUEUED, MessageStatus.RUNNING})


class SourceKind(StrEnum):
    DOCUMENT = "document"
    PASSAGE = "passage"
    PAGE = "page"
    TABLE = "table"
    QUERY = "query"


class QueryResult(BaseModel):
    sql: str
    columns: list[str]
    rows: list[list[str | float | int | bool | None]]
    truncated: bool


class Citation(BaseModel):
    kind: SourceKind
    document_id: UUID
    filename: str
    places: list[TablePlace]
    quote: str | None = None
    table_id: UUID | None = None
    result: QueryResult | None = None


class Claim(BaseModel):
    text: str
    citations: list[Citation]


class Chart(BaseModel):
    """A Vega-Lite specification whose data is a query result that a claim cites."""

    title: str
    spec: dict[str, Any]


class Usage(BaseModel):
    model_calls: int = 0
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0
    duration_ms: int = 0


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (Index("ix_conversations_owner_updated", "owner_id", "updated_at"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[str] = mapped_column(String(255))
    title: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Message(Base):
    """A question and its answer."""

    __tablename__ = "messages"
    __table_args__ = (
        Index("ix_messages_conversation_created", "conversation_id", "created_at"),
        # One question at a time in each conversation.
        Index(
            "uq_messages_active",
            "conversation_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    question: Mapped[str] = mapped_column(Text)
    status: Mapped[MessageStatus] = mapped_column(
        string_enum(MessageStatus), default=MessageStatus.QUEUED
    )
    claims: Mapped[list[str]] = mapped_column(JSONB, default=list)
    # What the documents do not say, in the words of the answer.
    missing: Mapped[str | None] = mapped_column(Text)
    removed_claims: Mapped[int] = mapped_column(default=0)
    chart: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(String(255))
    model_calls: Mapped[int] = mapped_column(default=0)
    input_tokens: Mapped[int] = mapped_column(default=0)
    cached_input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)
    cost_usd: Mapped[float] = mapped_column(Numeric(12, 6, asdecimal=False), default=0)
    duration_ms: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Kept fresh while the question is being answered.
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    @property
    def usage(self) -> Usage:
        return Usage(
            model_calls=self.model_calls,
            input_tokens=self.input_tokens,
            cached_input_tokens=self.cached_input_tokens,
            output_tokens=self.output_tokens,
            cost_usd=self.cost_usd,
            duration_ms=self.duration_ms,
        )


class TokenUsage(Base):
    """What a question used. It outlives the question, so deleting one does not reset a limit."""

    __tablename__ = "token_usage"
    __table_args__ = (Index("ix_token_usage_owner_created", "owner_id", "created_at"),)

    message_id: Mapped[UUID] = mapped_column(primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(255))
    tokens: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class StoredCitation(Base):
    __tablename__ = "citations"
    __table_args__ = (Index("ix_citations_document", "document_id"),)

    message_id: Mapped[UUID] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True
    )
    claim: Mapped[int] = mapped_column(primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    # Deleting a document also removes what was quoted from it.
    document_id: Mapped[UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    content: Mapped[dict[str, Any]] = mapped_column(JSONB)
