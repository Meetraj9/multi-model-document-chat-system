from datetime import datetime
from uuid import UUID

from docchat_core.content import ElementContent, Region
from docchat_core.documents import DocumentStatus, MediaType, PageMethod, PageStatus
from docchat_core.issues import IssueKind, Severity
from docchat_core.tables import TableColumn, TableFlag, TablePlace, TableValue
from pydantic import BaseModel, ConfigDict


class ErrorDetail(BaseModel):
    code: str
    message: str


class DocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    filename: str
    media_type: MediaType
    size_bytes: int
    status: DocumentStatus
    page_count: int | None
    error_code: str | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime


class DocumentPage(BaseModel):
    items: list[DocumentResponse]
    total: int


class PageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    number: int
    status: PageStatus
    method: PageMethod | None
    width: float | None
    height: float | None
    ocr_confidence: float | None
    duration_ms: int | None
    error_code: str | None
    error_message: str | None


class PageContentResponse(BaseModel):
    page: PageResponse
    elements: list[ElementContent]


class TableResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str | None
    context: str | None
    columns: list[TableColumn]
    places: list[TablePlace]
    row_count: int
    # What the text says the numbers are counted in, such as 1000000. Values are as printed.
    scale: int | None
    flags: list[TableFlag]


class TableContentResponse(BaseModel):
    table: TableResponse
    values: list[TableValue]


class IssueResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: IssueKind
    severity: Severity
    message: str
    page: int | None
    region: Region | None


class ErrorResponse(BaseModel):
    detail: ErrorDetail


class ReadinessResponse(BaseModel):
    ready: bool
    checks: dict[str, bool]
