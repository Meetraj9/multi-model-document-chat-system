import asyncio
import hashlib
import logging
from pathlib import PurePath
from typing import BinaryIO
from uuid import UUID, uuid4

from docchat_core.content import ElementContent, Region, TableGrid
from docchat_core.documents import (
    Document,
    DocumentStatus,
    Element,
    MediaType,
    Page,
    PageStatus,
    document_prefix,
)
from docchat_core.queue import enqueue_document
from docchat_core.storage import StorageError
from sqlalchemy import delete, func, select, update
from taskiq.exceptions import SendTaskError

from docchat_api.resources import Resources

logger = logging.getLogger(__name__)

MAX_FILENAME_LENGTH = 255
HASH_CHUNK_BYTES = 1024 * 1024


def clean_filename(filename: str | None) -> str:
    name = PurePath(filename or "").name
    printable = "".join(character for character in name if character.isprintable())
    return printable[-MAX_FILENAME_LENGTH:] or "untitled"


def hash_file(body: BinaryIO) -> str:
    digest = hashlib.sha256()
    while chunk := body.read(HASH_CHUNK_BYTES):
        digest.update(chunk)
    return digest.hexdigest()


async def create_document(
    resources: Resources,
    *,
    owner_id: str,
    filename: str | None,
    media_type: MediaType,
    size_bytes: int,
    body: BinaryIO,
) -> Document:
    sha256 = await asyncio.to_thread(hash_file, body)
    document_id = uuid4()
    document = Document(
        id=document_id,
        owner_id=owner_id,
        filename=clean_filename(filename),
        media_type=media_type,
        size_bytes=size_bytes,
        sha256=sha256,
    )
    await resources.storage.upload(document.original_key, body, media_type)
    async with resources.sessions.begin() as session:
        session.add(document)

    await _enqueue(resources, document_id)
    return document


async def _enqueue(resources: Resources, document_id: UUID) -> None:
    try:
        await enqueue_document(resources.broker, document_id)
    except SendTaskError:
        # The worker's sweep queues documents that never got a job.
        logger.exception("Could not queue document %s", document_id)


async def list_documents(
    resources: Resources, *, owner_id: str, limit: int, offset: int
) -> tuple[list[Document], int]:
    owned = Document.owner_id == owner_id
    async with resources.sessions() as session:
        total = await session.scalar(select(func.count()).select_from(Document).where(owned))
        documents = await session.scalars(
            select(Document)
            .where(owned)
            .order_by(Document.created_at.desc(), Document.id)
            .limit(limit)
            .offset(offset)
        )
        return list(documents), total or 0


async def get_document(
    resources: Resources, *, owner_id: str, document_id: UUID
) -> Document | None:
    async with resources.sessions() as session:
        document: Document | None = await session.scalar(
            select(Document).where(Document.id == document_id, Document.owner_id == owner_id)
        )
        return document


async def list_pages(resources: Resources, document_id: UUID) -> list[Page]:
    async with resources.sessions() as session:
        pages = await session.scalars(
            select(Page).where(Page.document_id == document_id).order_by(Page.number)
        )
        return list(pages)


async def get_page(
    resources: Resources, document_id: UUID, number: int
) -> tuple[Page, list[ElementContent]] | None:
    async with resources.sessions() as session:
        page = await session.get(Page, (document_id, number))
        if page is None:
            return None
        elements = await session.scalars(
            select(Element)
            .where(Element.document_id == document_id, Element.page_number == number)
            .order_by(Element.position)
        )
        return page, [_element_content(element) for element in elements]


def _element_content(element: Element) -> ElementContent:
    return ElementContent(
        kind=element.kind,
        heading_level=element.heading_level,
        text=element.text,
        region=Region(
            left=element.left, top=element.top, right=element.right, bottom=element.bottom
        ),
        table=TableGrid.model_validate(element.table) if element.table else None,
    )


async def retry_document(resources: Resources, document_id: UUID) -> Document | None:
    async with resources.sessions.begin() as session:
        document = await session.scalar(
            select(Document).where(Document.id == document_id).with_for_update()
        )
        if document is None or document.status not in (
            DocumentStatus.FAILED,
            DocumentStatus.COMPLETED_WITH_ISSUES,
        ):
            return None
        reset_pages = (
            await session.scalars(
                update(Page)
                .where(Page.document_id == document_id, Page.status == PageStatus.FAILED)
                .values(status=PageStatus.PENDING, attempts=0, error_code=None, error_message=None)
                .returning(Page.number)
            )
        ).all()
        if reset_pages:
            document.status = DocumentStatus.PARSING
        elif document.error_code == "processing_failed":
            document.status = DocumentStatus.UPLOADED
            document.attempts = 0
        else:
            return None
        document.error_code = None
        document.error_message = None
        await session.flush()
        await session.refresh(document)
    await _enqueue(resources, document_id)
    return document


async def delete_document(resources: Resources, document_id: UUID) -> None:
    async with resources.sessions.begin() as session:
        await session.execute(delete(Document).where(Document.id == document_id))
    try:
        await resources.storage.delete_folder(document_prefix(document_id))
    except StorageError:
        # The worker removes files that no longer belong to a document.
        logger.exception("Could not delete the files of document %s", document_id)
