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
    false,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from docchat_core.content import ElementContent, ElementKind, Region, TableGrid
from docchat_core.database import Base
from docchat_core.issues import IssueKind, Severity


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
    BUILDING_TABLES = "building_tables"
    INDEXING = "indexing"
    # The user asked for regions to be read by the model; tables and passages are then rebuilt.
    READING_REGIONS = "reading_regions"
    COMPLETED = "completed"
    COMPLETED_WITH_ISSUES = "completed_with_issues"
    FAILED = "failed"


FINAL_DOCUMENT_STATUSES = frozenset(
    {DocumentStatus.COMPLETED, DocumentStatus.COMPLETED_WITH_ISSUES, DocumentStatus.FAILED}
)


class PageStatus(StrEnum):
    PENDING = "pending"
    # Sent to the queue. Only a few pages of each user are, so that users take turns.
    QUEUED = "queued"
    PARSING = "parsing"
    PARSED = "parsed"
    FAILED = "failed"


class ModelReading(StrEnum):
    """Whether the model could read an element better than the parser did."""

    SUGGESTED = "suggested"
    REQUESTED = "requested"
    FAILED = "failed"


class PageMethod(StrEnum):
    DIGITAL = "digital"
    OCR = "ocr"
    HTML = "html"
    BLANK = "blank"


def string_enum(enum: type[StrEnum]) -> Enum:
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
        Index("ix_documents_sha256", "sha256"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[str] = mapped_column(String(255))
    filename: Mapped[str] = mapped_column(String(255))
    media_type: Mapped[MediaType] = mapped_column(string_enum(MediaType))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[DocumentStatus] = mapped_column(
        string_enum(DocumentStatus), default=DocumentStatus.UPLOADED
    )
    attempts: Mapped[int] = mapped_column(default=0)
    page_count: Mapped[int | None]
    parser_version: Mapped[str | None] = mapped_column(String(64))
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    # Details are read once, also when tables are built again after regions are read.
    details_read: Mapped[bool] = mapped_column(default=False, server_default=false())
    # Pages from the first whose passages were indexed ahead, while later pages were parsed.
    indexed_ahead: Mapped[int] = mapped_column(default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    @property
    def original_key(self) -> str:
        return f"{document_prefix(self.id)}/original"


class Page(Base):
    __tablename__ = "pages"
    __table_args__ = (
        Index("ix_pages_status_updated", "status", "updated_at"),
        Index("ix_pages_content_key", "content_key"),
    )

    document_id: Mapped[UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    number: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[PageStatus] = mapped_column(string_enum(PageStatus), default=PageStatus.PENDING)
    attempts: Mapped[int] = mapped_column(default=0)
    method: Mapped[PageMethod | None] = mapped_column(string_enum(PageMethod))
    width: Mapped[float | None]
    height: Mapped[float | None]
    # Identifies what the page shows, so that an equal page need not be parsed again.
    content_key: Mapped[str | None] = mapped_column(String(64))
    ocr_confidence: Mapped[float | None]
    source_dpi: Mapped[float | None]
    text_coverage: Mapped[float | None]
    # Degrees by which the text on the page is turned from upright.
    rotation: Mapped[int] = mapped_column(default=0, server_default="0")
    # Degrees by which the page was turned clockwise to make it upright before it was read.
    turned: Mapped[int] = mapped_column(default=0, server_default="0")
    unread: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    # Pictures whose image is on another website, which is not fetched.
    missing_pictures: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )
    reused: Mapped[bool] = mapped_column(default=False, server_default=false())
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
    kind: Mapped[ElementKind] = mapped_column(string_enum(ElementKind))
    heading_level: Mapped[int | None]
    text: Mapped[str] = mapped_column(Text)
    # Fractions of the page size, measured from the top-left corner.
    left: Mapped[float]
    top: Mapped[float]
    right: Mapped[float]
    bottom: Mapped[float]
    table: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    read_by_model: Mapped[bool] = mapped_column(default=False, server_default=false())
    approximate: Mapped[bool] = mapped_column(default=False, server_default=false())
    model_reading: Mapped[ModelReading | None] = mapped_column(string_enum(ModelReading))

    @property
    def content(self) -> ElementContent:
        return ElementContent(
            kind=self.kind,
            heading_level=self.heading_level,
            text=self.text,
            region=Region(left=self.left, top=self.top, right=self.right, bottom=self.bottom),
            table=TableGrid.model_validate(self.table) if self.table else None,
            read_by_model=self.read_by_model,
            approximate=self.approximate,
        )


class Table(Base):
    __tablename__ = "tables"
    __table_args__ = (Index("ix_tables_document_position", "document_id", "position"),)

    id: Mapped[UUID] = mapped_column(primary_key=True)
    document_id: Mapped[UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    position: Mapped[int]
    title: Mapped[str | None] = mapped_column(Text)
    context: Mapped[str | None] = mapped_column(Text)
    columns: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    places: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    row_count: Mapped[int]
    scale: Mapped[int | None] = mapped_column(BigInteger)
    flags: Mapped[list[str]] = mapped_column(JSONB)

    @property
    def values_key(self) -> str:
        return table_values_key(self.document_id, self.id)


class DocumentIssue(Base):
    __tablename__ = "issues"

    document_id: Mapped[UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[IssueKind] = mapped_column(string_enum(IssueKind))
    severity: Mapped[Severity] = mapped_column(string_enum(Severity))
    message: Mapped[str] = mapped_column(Text)
    page: Mapped[int | None]
    region: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Positions of the elements on the page that the model could read to resolve this issue.
    elements: Mapped[list[int]] = mapped_column(JSONB, default=list, server_default="[]")


class DocumentDetail(Base):
    """A fact that identifies a document, such as its title or date, as printed on a page."""

    __tablename__ = "document_details"

    document_id: Mapped[UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    value: Mapped[str] = mapped_column(Text)
    page: Mapped[int]


def document_prefix(document_id: UUID) -> str:
    return f"documents/{document_id}"


def page_image_key(document_id: UUID, number: int) -> str:
    return f"{document_prefix(document_id)}/pages/{number}.webp"


def table_values_key(document_id: UUID, table_id: UUID) -> str:
    return f"{document_prefix(document_id)}/tables/{table_id}.parquet"
