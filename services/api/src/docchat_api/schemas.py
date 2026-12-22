from datetime import datetime
from typing import Annotated
from uuid import UUID

from docchat_core.chunks import ChunkKind
from docchat_core.content import ElementContent, Region
from docchat_core.conversations import Chart, Claim, MessageStatus, Usage
from docchat_core.documents import DocumentStatus, MediaType, PageMethod, PageStatus
from docchat_core.issues import IssueKind, Severity
from docchat_core.search import FoundPassage
from docchat_core.tables import TableColumn, TableFlag, TablePlace, TableValue
from docchat_core.usage import ModelPurpose
from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class ErrorDetail(BaseModel):
    code: str
    message: str
    # When a limit that was reached frees up again.
    resets_at: datetime | None = None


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


class DetailResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    value: str
    page: int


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
    # Degrees the page was turned clockwise before it was read; regions refer to the turned page.
    turned: int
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
    # Positions of the elements on the page that the vision model could read to resolve it.
    elements: list[int]


class RegionRef(BaseModel):
    page: int
    position: int


class ReadRegionsRequest(BaseModel):
    regions: list[RegionRef] | None = Field(
        default=None, description="The regions to read; all that are offered if left out."
    )


class RegionOffer(BaseModel):
    """Regions the vision model could read better than the parser did, and their likely cost."""

    regions: list[RegionRef]
    cost_per_region_usd: float = Field(
        description="Average cost of reading one region, from earlier readings or an estimate."
    )


class ModelRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    purpose: ModelPurpose
    calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    duration_ms: int
    created_at: datetime


class DocumentUsageResponse(BaseModel):
    cost_usd: float
    runs: list[ModelRunResponse]


class ErrorResponse(BaseModel):
    detail: ErrorDetail


class ReadinessResponse(BaseModel):
    ready: bool
    checks: dict[str, bool]


class SearchRequest(BaseModel):
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2_000)]
    document_ids: list[UUID] | None = Field(default=None, max_length=1_000)
    kinds: list[ChunkKind] | None = None
    limit: int = Field(default=10, ge=1, le=50)


class SearchResponse(BaseModel):
    passages: list[FoundPassage]


class ConversationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


class ConversationPage(BaseModel):
    items: list[ConversationResponse]
    total: int


class QuestionRequest(BaseModel):
    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4_000)
    ]


class MessageResponse(BaseModel):
    """A question and its answer."""

    id: UUID
    conversation_id: UUID
    question: str
    status: MessageStatus
    claims: list[Claim]
    chart: Chart | None
    # What the documents do not say.
    missing: str | None
    # Statements that were left out because they could not be verified.
    removed_claims: int
    error_code: str | None
    error_message: str | None
    model: str | None
    usage: Usage
    created_at: datetime
