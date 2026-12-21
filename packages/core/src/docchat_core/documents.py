from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from docchat_core.database import Base


class MediaType(StrEnum):
    PDF = "application/pdf"
    PNG = "image/png"
    JPEG = "image/jpeg"
    TIFF = "image/tiff"
    HTML = "text/html"


class DocumentStatus(StrEnum):
    UPLOADED = "uploaded"
    INSPECTING = "inspecting"
    PARSING = "parsing"
    COMPLETED = "completed"
    COMPLETED_WITH_ISSUES = "completed_with_issues"
    FAILED = "failed"


FINAL_DOCUMENT_STATUSES = frozenset(
    {DocumentStatus.COMPLETED, DocumentStatus.COMPLETED_WITH_ISSUES, DocumentStatus.FAILED}
)


class PageStatus(StrEnum):
    PENDING = "pending"
    PARSING = "parsing"
    PARSED = "parsed"
    FAILED = "failed"


class PageMethod(StrEnum):
    DIGITAL = "digital"
    OCR = "ocr"
    HTML = "html"
    BLANK = "blank"


class ElementKind(StrEnum):
    HEADING = "heading"
    TEXT = "text"
    LIST_ITEM = "list_item"
    TABLE = "table"
    FIGURE = "figure"
    CAPTION = "caption"
    CODE = "code"
    FORMULA = "formula"
    PAGE_HEADER = "page_header"
    PAGE_FOOTER = "page_footer"


def _string_enum(enum: type[StrEnum]) -> Enum:
    return Enum(
        enum,
        native_enum=False,
        create_constraint=False,
        length=32,
        values_callable=lambda members: [member.value for member in members],
    )


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        Index("ix_documents_owner_created", "owner_id", "created_at"),
        Index("ix_documents_status_updated", "status", "updated_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[str] = mapped_column(String(255))
    filename: Mapped[str] = mapped_column(String(255))
    media_type: Mapped[MediaType] = mapped_column(_string_enum(MediaType))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[DocumentStatus] = mapped_column(
        _string_enum(DocumentStatus), default=DocumentStatus.UPLOADED
    )
    attempts: Mapped[int] = mapped_column(default=0)
    page_count: Mapped[int | None]
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    @property
    def original_key(self) -> str:
        return f"{document_prefix(self.id)}/original"


class Page(Base):
    __tablename__ = "pages"
    __table_args__ = (Index("ix_pages_status_updated", "status", "updated_at"),)

    document_id: Mapped[UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    number: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[PageStatus] = mapped_column(_string_enum(PageStatus), default=PageStatus.PENDING)
    attempts: Mapped[int] = mapped_column(default=0)
    method: Mapped[PageMethod | None] = mapped_column(_string_enum(PageMethod))
    width: Mapped[float | None]
    height: Mapped[float | None]
    ocr_confidence: Mapped[float | None]
    duration_ms: Mapped[int | None]
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    @property
    def image_key(self) -> str:
        return page_image_key(self.document_id, self.number)


class Element(Base):
    __tablename__ = "elements"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "page_number"],
            ["pages.document_id", "pages.number"],
            ondelete="CASCADE",
        ),
    )

    document_id: Mapped[UUID] = mapped_column(primary_key=True)
    page_number: Mapped[int] = mapped_column(primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[ElementKind] = mapped_column(_string_enum(ElementKind))
    heading_level: Mapped[int | None]
    text: Mapped[str] = mapped_column(Text)
    # Fractions of the page size, measured from the top-left corner.
    left: Mapped[float]
    top: Mapped[float]
    right: Mapped[float]
    bottom: Mapped[float]
    table: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


def document_prefix(document_id: UUID) -> str:
    return f"documents/{document_id}"


def page_image_key(document_id: UUID, number: int) -> str:
    return f"{document_prefix(document_id)}/pages/{number}.webp"
