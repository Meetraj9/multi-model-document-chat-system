import logging
from collections.abc import AsyncIterator
from typing import Annotated, Any
from uuid import UUID

from docchat_core.documents import MediaType, PageStatus
from docchat_core.storage import StorageError
from fastapi import APIRouter, Header, HTTPException, Query, UploadFile, status
from fastapi.responses import StreamingResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent

from docchat_api import documents, progress
from docchat_api.dependencies import CurrentUser, OwnedDocument, ResourcesDep
from docchat_api.errors import api_error, limit_error
from docchat_api.file_types import SIGNATURE_BYTES, detect_media_type
from docchat_api.limits import LimitReachedError
from docchat_api.schemas import (
    DetailResponse,
    DocumentPage,
    DocumentResponse,
    DocumentUsageResponse,
    ErrorResponse,
    IssueResponse,
    ModelRunResponse,
    PageContentResponse,
    PageResponse,
    ReadRegionsRequest,
    RegionOffer,
    RegionRef,
    TableContentResponse,
    TableResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/documents",
    tags=["documents"],
    responses={status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse}},
)


NOT_FOUND: dict[int | str, dict[str, Any]] = {status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}}


def page_not_found() -> HTTPException:
    return api_error(status.HTTP_404_NOT_FOUND, "page_not_found", "The page was not found.")


@router.post(
    "",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        status.HTTP_413_CONTENT_TOO_LARGE: {"description": "The upload is too large"},
        status.HTTP_415_UNSUPPORTED_MEDIA_TYPE: {"model": ErrorResponse},
        status.HTTP_429_TOO_MANY_REQUESTS: {"model": ErrorResponse},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ErrorResponse},
    },
)
async def upload_document(
    file: UploadFile, user_id: CurrentUser, resources: ResourcesDep
) -> DocumentResponse:
    head = await file.read(SIGNATURE_BYTES)
    await file.seek(0)
    media_type = detect_media_type(head)
    if media_type is None:
        supported = ", ".join(media_type.name for media_type in MediaType)
        raise api_error(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            "unsupported_file_type",
            f"The file is empty or not a supported type. Supported types: {supported}.",
        )
    try:
        document = await documents.create_document(
            resources,
            owner_id=user_id,
            filename=file.filename,
            media_type=media_type,
            size_bytes=file.size or 0,
            body=file.file,
        )
    except LimitReachedError as error:
        raise limit_error(status.HTTP_429_TOO_MANY_REQUESTS, error) from error
    except StorageError as error:
        logger.exception("Could not store an upload")
        raise api_error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "storage_unavailable",
            "The file could not be saved. Try again shortly.",
        ) from error
    return DocumentResponse.model_validate(document)


@router.get("")
async def list_documents(
    user_id: CurrentUser,
    resources: ResourcesDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DocumentPage:
    items, total = await documents.list_documents(
        resources, owner_id=user_id, limit=limit, offset=offset
    )
    return DocumentPage(
        items=[DocumentResponse.model_validate(document) for document in items], total=total
    )


@router.get("/{document_id}", responses=NOT_FOUND)
async def get_document(document: OwnedDocument) -> DocumentResponse:
    return DocumentResponse.model_validate(document)


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT, responses=NOT_FOUND)
async def delete_document(document: OwnedDocument, resources: ResourcesDep) -> None:
    await documents.delete_document(resources, document.id)


@router.post(
    "/{document_id}/retry",
    status_code=status.HTTP_202_ACCEPTED,
    responses={**NOT_FOUND, status.HTTP_409_CONFLICT: {"model": ErrorResponse}},
)
async def retry_document(document: OwnedDocument, resources: ResourcesDep) -> DocumentResponse:
    retried = await documents.retry_document(resources, document.id)
    if retried is None:
        raise api_error(
            status.HTTP_409_CONFLICT,
            "nothing_to_retry",
            "Nothing in this document failed in a way that a retry can fix.",
        )
    return DocumentResponse.model_validate(retried)


@router.get("/{document_id}/regions", responses=NOT_FOUND)
async def list_regions(document: OwnedDocument, resources: ResourcesDep) -> RegionOffer:
    offered = await documents.offered_regions(resources, document.id)
    return RegionOffer(
        regions=[RegionRef(page=page, position=position) for page, position in offered],
        cost_per_region_usd=await documents.region_cost(resources),
    )


@router.post(
    "/{document_id}/regions",
    status_code=status.HTTP_202_ACCEPTED,
    responses={**NOT_FOUND, status.HTTP_409_CONFLICT: {"model": ErrorResponse}},
)
async def read_regions(
    body: ReadRegionsRequest, document: OwnedDocument, resources: ResourcesDep
) -> DocumentResponse:
    """Has the vision model read regions that the parser read poorly, then updates the document.

    The document is unavailable to questions until its tables and passages are rebuilt."""
    regions = None if body.regions is None else [(ref.page, ref.position) for ref in body.regions]
    started = await documents.read_regions(resources, document.id, regions)
    if started is None:
        raise api_error(
            status.HTTP_409_CONFLICT,
            "nothing_to_read",
            "The document is still being processed, or none of these regions can be read.",
        )
    return DocumentResponse.model_validate(started)


@router.get("/{document_id}/usage", responses=NOT_FOUND)
async def get_usage(document: OwnedDocument, resources: ResourcesDep) -> DocumentUsageResponse:
    runs = await documents.list_model_runs(resources, document.id)
    return DocumentUsageResponse(
        cost_usd=sum(run.cost_usd for run in runs),
        runs=[ModelRunResponse.model_validate(run) for run in runs],
    )


@router.get(
    "/{document_id}/file",
    response_class=StreamingResponse,
    responses={
        **NOT_FOUND,
        status.HTTP_200_OK: {"content": {media_type.value: {} for media_type in MediaType}},
    },
)
async def get_file(document: OwnedDocument, resources: ResourcesDep) -> StreamingResponse:
    return StreamingResponse(
        resources.storage.stream(document.original_key), media_type=document.media_type.value
    )


@router.get("/{document_id}/details", responses=NOT_FOUND)
async def list_details(document: OwnedDocument, resources: ResourcesDep) -> list[DetailResponse]:
    details = await documents.list_details(resources, document.id)
    return [DetailResponse.model_validate(detail) for detail in details]


@router.get("/{document_id}/pages", responses=NOT_FOUND)
async def list_pages(document: OwnedDocument, resources: ResourcesDep) -> list[PageResponse]:
    pages = await documents.list_pages(resources, document.id)
    return [PageResponse.model_validate(page) for page in pages]


@router.get("/{document_id}/pages/{number}", responses=NOT_FOUND)
async def get_page(
    number: int, document: OwnedDocument, resources: ResourcesDep
) -> PageContentResponse:
    found = await documents.get_page(resources, document.id, number)
    if found is None:
        raise page_not_found()
    page, elements = found
    return PageContentResponse(page=PageResponse.model_validate(page), elements=elements)


@router.get(
    "/{document_id}/pages/{number}/image",
    response_class=StreamingResponse,
    responses={**NOT_FOUND, status.HTTP_200_OK: {"content": {"image/webp": {}}}},
)
async def get_page_image(
    number: int, document: OwnedDocument, resources: ResourcesDep
) -> StreamingResponse:
    found = await documents.get_page(resources, document.id, number)
    if found is None or found[0].status is not PageStatus.PARSED:
        raise page_not_found()
    return StreamingResponse(resources.storage.stream(found[0].image_key), media_type="image/webp")


@router.get("/{document_id}/tables", responses=NOT_FOUND)
async def list_tables(document: OwnedDocument, resources: ResourcesDep) -> list[TableResponse]:
    tables = await documents.list_tables(resources, document.id)
    return [TableResponse.model_validate(table) for table in tables]


@router.get("/{document_id}/tables/{table_id}", responses=NOT_FOUND)
async def get_table(
    table_id: UUID, document: OwnedDocument, resources: ResourcesDep
) -> TableContentResponse:
    found = await documents.get_table(resources, document.id, table_id)
    if found is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "table_not_found", "The table was not found.")
    table, values = found
    return TableContentResponse(table=TableResponse.model_validate(table), values=values)


@router.get("/{document_id}/issues", responses=NOT_FOUND)
async def list_issues(document: OwnedDocument, resources: ResourcesDep) -> list[IssueResponse]:
    issues = await documents.list_issues(resources, document.id)
    return [IssueResponse.model_validate(issue) for issue in issues]


@router.get("/{document_id}/events", response_class=EventSourceResponse, responses=NOT_FOUND)
async def stream_events(
    document: OwnedDocument,
    resources: ResourcesDep,
    last_event_id: Annotated[str | None, Header(pattern=r"^\d+-\d+$")] = None,
) -> AsyncIterator[ServerSentEvent]:
    async for event_id, event in progress.follow(resources, document, last_event_id):
        yield ServerSentEvent(id=event_id, event=resources.events.name(event), data=event)
