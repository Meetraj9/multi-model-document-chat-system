import logging
from typing import Annotated
from uuid import UUID

from docchat_core.documents import MediaType
from docchat_core.storage import StorageError
from fastapi import APIRouter, Query, UploadFile, status

from docchat_api import documents
from docchat_api.dependencies import CurrentUser, ResourcesDep
from docchat_api.errors import api_error
from docchat_api.file_types import SIGNATURE_BYTES, detect_media_type
from docchat_api.schemas import DocumentPage, DocumentResponse, ErrorResponse

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/documents",
    tags=["documents"],
    responses={status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse}},
)


@router.post(
    "",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        status.HTTP_413_CONTENT_TOO_LARGE: {"description": "The upload is too large"},
        status.HTTP_415_UNSUPPORTED_MEDIA_TYPE: {"model": ErrorResponse},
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


@router.get("/{document_id}", responses={status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}})
async def get_document(
    document_id: UUID, user_id: CurrentUser, resources: ResourcesDep
) -> DocumentResponse:
    document = await documents.get_document(resources, owner_id=user_id, document_id=document_id)
    if document is None:
        raise api_error(
            status.HTTP_404_NOT_FOUND, "document_not_found", "The document was not found."
        )
    return DocumentResponse.model_validate(document)
