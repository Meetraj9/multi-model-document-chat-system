from datetime import datetime
from uuid import UUID

from docchat_core.documents import DocumentStatus, MediaType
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


class ErrorResponse(BaseModel):
    detail: ErrorDetail


class ReadinessResponse(BaseModel):
    ready: bool
    checks: dict[str, bool]
