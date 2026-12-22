import asyncio
import hashlib
import logging
from io import BytesIO
from pathlib import PurePath
from typing import BinaryIO
from uuid import UUID, uuid4

from docchat_core.content import ElementContent
from docchat_core.database import lock_owner
from docchat_core.documents import (
    Document,
    DocumentDetail,
    DocumentIssue,
    DocumentStatus,
    Element,
    MediaType,
    ModelReading,
    Page,
    PageStatus,
    Table,
    document_prefix,
)
from docchat_core.index import SearchIndexError
from docchat_core.queue import enqueue_document
from docchat_core.storage import StorageError
from docchat_core.tables import TableValue, read_table
from docchat_core.usage import ModelPurpose, ModelUsage
from sqlalchemy import delete, exists, func, select, tuple_, update
from taskiq.exceptions import SendTaskError

from docchat_api.limits import LimitReachedError, check_documents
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
    # Checked before the file is stored too, so that a refused upload costs little.
    async with resources.sessions() as session:
        await check_documents(session, resources.settings, owner_id)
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
    try:
        async with resources.sessions.begin() as session:
            await lock_owner(session, owner_id)
            await check_documents(session, resources.settings, owner_id)
            session.add(document)
    except LimitReachedError:
        await resources.storage.delete_folder(document_prefix(document_id))
        raise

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
        return page, [element.content for element in elements]


async def list_tables(resources: Resources, document_id: UUID) -> list[Table]:
    async with resources.sessions() as session:
        tables = await session.scalars(
            select(Table).where(Table.document_id == document_id).order_by(Table.position)
        )
        return list(tables)


async def get_table(
    resources: Resources, document_id: UUID, table_id: UUID
) -> tuple[Table, list[TableValue]] | None:
    async with resources.sessions() as session:
        table = await session.scalar(
            select(Table).where(Table.id == table_id, Table.document_id == document_id)
        )
    if table is None:
        return None
    content = BytesIO()
    async for chunk in resources.storage.stream(table.values_key):
        content.write(chunk)
    return table, await asyncio.to_thread(read_table, content.getvalue())


async def list_details(resources: Resources, document_id: UUID) -> list[DocumentDetail]:
    async with resources.sessions() as session:
        details = await session.scalars(
            select(DocumentDetail)
            .where(DocumentDetail.document_id == document_id)
            .order_by(DocumentDetail.position)
        )
        return list(details)


async def list_issues(resources: Resources, document_id: UUID) -> list[DocumentIssue]:
    async with resources.sessions() as session:
        issues = await session.scalars(
            select(DocumentIssue)
            .where(DocumentIssue.document_id == document_id)
            .order_by(DocumentIssue.page.nulls_first(), DocumentIssue.position)
        )
        return list(issues)


async def offered_regions(resources: Resources, document_id: UUID) -> list[tuple[int, int]]:
    """Pages and positions of the elements the vision model could read, in page order."""
    async with resources.sessions() as session:
        rows = await session.execute(
            select(Element.page_number, Element.position)
            .where(
                Element.document_id == document_id,
                Element.model_reading.in_([ModelReading.SUGGESTED, ModelReading.FAILED]),
            )
            .order_by(Element.page_number, Element.position)
        )
        return [(row.page_number, row.position) for row in rows]


async def region_cost(resources: Resources) -> float:
    settings = resources.settings
    async with resources.sessions() as session:
        recent = (
            select(ModelUsage.calls, ModelUsage.cost_usd)
            .where(ModelUsage.purpose == ModelPurpose.REGIONS)
            .order_by(ModelUsage.created_at.desc())
            .limit(settings.region_cost_sample_runs)
            .subquery()
        )
        calls, cost = (
            await session.execute(select(func.sum(recent.c.calls), func.sum(recent.c.cost_usd)))
        ).one()
    return float(cost) / calls if calls else settings.region_cost_estimate_usd


async def read_regions(
    resources: Resources, document_id: UUID, regions: list[tuple[int, int]] | None
) -> Document | None:
    """Asks for regions to be read; None if the document is busy or none of them is offered."""
    async with resources.sessions.begin() as session:
        document = await session.scalar(
            select(Document).where(Document.id == document_id).with_for_update()
        )
        if document is None or document.status not in (
            DocumentStatus.COMPLETED,
            DocumentStatus.COMPLETED_WITH_ISSUES,
        ):
            return None
        chosen = update(Element).where(
            Element.document_id == document_id,
            Element.model_reading.in_([ModelReading.SUGGESTED, ModelReading.FAILED]),
        )
        if regions is not None:
            chosen = chosen.where(tuple_(Element.page_number, Element.position).in_(regions))
        requested = (
            await session.scalars(
                chosen.values(model_reading=ModelReading.REQUESTED).returning(Element.position)
            )
        ).all()
        if not requested:
            return None
        document.status = DocumentStatus.READING_REGIONS
        document.attempts = 0
        await session.flush()
        await session.refresh(document)
    await _enqueue(resources, document_id)
    return document


async def list_model_runs(resources: Resources, document_id: UUID) -> list[ModelUsage]:
    async with resources.sessions() as session:
        runs = await session.scalars(
            select(ModelUsage)
            .where(ModelUsage.document_id == document_id)
            .order_by(ModelUsage.created_at)
        )
        return list(runs)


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
            document.indexed_ahead = 0
        elif document.error_code == "processing_failed":
            has_pages = await session.scalar(
                select(exists().where(Page.document_id == document_id))
            )
            document.status = (
                DocumentStatus.BUILDING_TABLES if has_pages else DocumentStatus.UPLOADED
            )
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
        await resources.index.remove_document(document_id)
        # The files go last: the worker cleans up after files that belong to no document.
        await resources.storage.delete_folder(document_prefix(document_id))
    except (SearchIndexError, StorageError):
        logger.exception("Could not delete all content of document %s", document_id)
