import asyncio
import logging
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Executor
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO
from itertools import batched
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from docchat_core.database import SessionFactory
from docchat_core.documents import (
    Document,
    DocumentStatus,
    Element,
    MediaType,
    Page,
    PageStatus,
    document_prefix,
    page_image_key,
)
from docchat_core.events import DocumentEvent, IngestionEvents, PageEvent
from docchat_core.queue import enqueue_document, enqueue_pages
from docchat_core.storage import FileStorage
from sqlalchemy import case, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from taskiq import AsyncBroker

from docchat_worker.inspection import DocumentRejectedError, count_pages
from docchat_worker.parsing import PageParser, ParsedPage
from docchat_worker.settings import WorkerSettings

logger = logging.getLogger(__name__)

ORPHAN_LIST_LIMIT = 1_000


@dataclass(frozen=True)
class Ingestion:
    settings: WorkerSettings
    sessions: SessionFactory
    storage: FileStorage
    events: IngestionEvents
    broker: AsyncBroker
    parser: PageParser
    executor: Executor

    async def process_document(self, document_id: UUID) -> None:
        document = await self._claim_document(document_id)
        if document is not None:
            await self._inspect(document)
        for numbers in await self._pending_batches(document_id):
            await enqueue_pages(self.broker, document_id, numbers)

    async def parse_pages(self, document_id: UUID, numbers: list[int]) -> None:
        claimed = await self._claim_pages(document_id, numbers)
        if claimed is None:
            logger.info("Skipping pages %s of %s: already handled", numbers, document_id)
            return
        document, numbers = claimed

        started = time.monotonic()
        pages = await self._with_original(
            document, lambda path: self.parser.parse(path, document.media_type, numbers)
        )
        duration_ms = round((time.monotonic() - started) * 1000 / max(len(pages), 1))

        for page in pages:
            await self.storage.upload(
                page_image_key(document_id, page.number), BytesIO(page.image), "image/webp"
            )
        if not await self._save_pages(document_id, numbers, pages, duration_ms):
            await self.storage.delete_folder(document_prefix(document_id))

    async def release_stale_work(self) -> None:
        document_ids = await self._release_stale_documents() | await self._release_stale_pages()
        for document_id in document_ids:
            logger.warning("Requeueing stale work for document %s", document_id)
            await enqueue_document(self.broker, document_id)

    async def delete_orphaned_files(self) -> int:
        deleted = 0
        after = ""
        while folders := await self.storage.list_folders(
            "documents", after=after, limit=ORPHAN_LIST_LIMIT
        ):
            after = folders[-1].path.name
            cutoff = datetime.now(UTC) - self.settings.orphan_after
            old = {UUID(folder.path.name) for folder in folders if folder.created_at < cutoff}
            async with self.sessions() as session:
                known = await session.scalars(select(Document.id).where(Document.id.in_(old)))
                orphans = old - set(known)
            for document_id in orphans:
                await self.storage.delete_folder(document_prefix(document_id))
            deleted += len(orphans)
        return deleted

    async def _with_original[T](self, document: Document, work: Callable[[Path], T]) -> T:
        with TemporaryDirectory() as directory:
            path = Path(directory) / f"original{_SUFFIXES[document.media_type]}"
            await self.storage.download(document.original_key, path)
            return await asyncio.get_running_loop().run_in_executor(self.executor, work, path)

    async def _claim_document(self, document_id: UUID) -> Document | None:
        async with self.sessions.begin() as session:
            document: Document | None = await session.scalar(
                update(Document)
                .where(Document.id == document_id, Document.status == DocumentStatus.UPLOADED)
                .values(status=DocumentStatus.INSPECTING, attempts=Document.attempts + 1)
                .returning(Document)
            )
        if document is not None:
            await self.events.publish(document_id, DocumentEvent(status=document.status))
        return document

    async def _inspect(self, document: Document) -> None:
        try:
            page_count = await self._with_original(
                document, lambda path: count_pages(path, document.media_type)
            )
        except DocumentRejectedError as error:
            logger.info("Rejected %s: %s", document.id, error.code)
            values: dict[str, object] = {
                "status": DocumentStatus.FAILED,
                "error_code": error.code,
                "error_message": error.message,
            }
            event = DocumentEvent(status=DocumentStatus.FAILED, error_code=error.code)
            page_count = None
        else:
            values = {"status": DocumentStatus.PARSING, "page_count": page_count}
            event = DocumentEvent(status=DocumentStatus.PARSING, page_count=page_count)

        async with self.sessions.begin() as session:
            updated = await session.scalar(
                update(Document)
                .where(Document.id == document.id, Document.status == DocumentStatus.INSPECTING)
                .values(**values)
                .returning(Document.id)
            )
            if updated is None:
                return
            if event.status is DocumentStatus.PARSING:
                # HTML starts as one unit; parsing it produces the real pages.
                session.add_all(
                    Page(document_id=document.id, number=number)
                    for number in range(1, (page_count or 1) + 1)
                )
        await self.events.publish(document.id, event)

    async def _pending_batches(self, document_id: UUID) -> list[list[int]]:
        async with self.sessions() as session:
            rows = await session.execute(
                select(Page.number, Page.attempts)
                .where(Page.document_id == document_id, Page.status == PageStatus.PENDING)
                .order_by(Page.number)
            )
            pages = rows.all()
        fresh = [page.number for page in pages if page.attempts == 0]
        # A page that was running when a worker died is retried alone, in case it was the cause.
        suspect = [[page.number] for page in pages if page.attempts > 0]
        size = self.settings.page_batch_size
        return [list(batch) for batch in batched(fresh, size, strict=False)] + suspect

    async def _claim_pages(
        self, document_id: UUID, numbers: list[int]
    ) -> tuple[Document, list[int]] | None:
        async with self.sessions.begin() as session:
            document = await session.get(Document, document_id)
            claimed = await session.scalars(
                update(Page)
                .where(
                    Page.document_id == document_id,
                    Page.number.in_(numbers),
                    Page.status == PageStatus.PENDING,
                )
                .values(status=PageStatus.PARSING, attempts=Page.attempts + 1)
                .returning(Page.number)
            )
            claimed_numbers = sorted(claimed)
        if document is None or not claimed_numbers:
            return None
        for number in claimed_numbers:
            await self.events.publish(
                document_id, PageEvent(number=number, status=PageStatus.PARSING)
            )
        return document, claimed_numbers

    async def _save_pages(
        self, document_id: UUID, numbers: list[int], pages: Sequence[ParsedPage], duration_ms: int
    ) -> bool:
        parsed = {page.number: page for page in pages}
        async with self.sessions.begin() as session:
            document = await _lock_document(session, document_id)
            if document is None:
                return False
            rows = {
                row.number: row
                for row in await session.scalars(
                    select(Page).where(
                        Page.document_id == document_id, Page.number.in_({*numbers, *parsed})
                    )
                )
            }
            saved = []
            for number in sorted({*numbers, *parsed}):
                row = rows.get(number)
                if row is None:
                    row = Page(document_id=document_id, number=number, status=PageStatus.PARSING)
                    session.add(row)
                if row.status is not PageStatus.PARSING:
                    continue
                _record_result(row, parsed.get(number), duration_ms)
                saved.append(row)
            await session.flush()
            await session.execute(
                delete(Element).where(
                    Element.document_id == document_id,
                    Element.page_number.in_([row.number for row in saved]),
                )
            )
            session.add_all(
                element
                for row in saved
                if row.number in parsed
                for element in _element_rows(document_id, parsed[row.number])
            )
            finished = await _finish_if_done(session, document)

        for row in saved:
            await self.events.publish(
                document_id,
                PageEvent(
                    number=row.number,
                    status=row.status,
                    method=row.method,
                    error_code=row.error_code,
                ),
            )
        if finished:
            await self._publish_document(document)
        return True

    async def _release_stale_documents(self) -> set[UUID]:
        exhausted = Document.attempts >= self.settings.max_attempts
        async with self.sessions.begin() as session:
            documents = list(
                await session.scalars(
                    update(Document)
                    .where(
                        Document.status.in_([DocumentStatus.UPLOADED, DocumentStatus.INSPECTING]),
                        Document.updated_at < func.now() - self.settings.stale_after,
                    )
                    .values(
                        status=case(
                            (exhausted, DocumentStatus.FAILED.value),
                            else_=DocumentStatus.UPLOADED.value,
                        ),
                        error_code=case((exhausted, "processing_failed"), else_=None),
                        error_message=case(
                            (exhausted, "Processing failed repeatedly."), else_=None
                        ),
                    )
                    .returning(Document)
                )
            )
        for document in documents:
            await self._publish_document(document)
        return {document.id for document in documents if document.status is DocumentStatus.UPLOADED}

    async def _release_stale_pages(self) -> set[UUID]:
        exhausted = Page.attempts >= self.settings.max_attempts
        async with self.sessions.begin() as session:
            pages = list(
                await session.scalars(
                    update(Page)
                    .where(
                        Page.status.in_([PageStatus.PENDING, PageStatus.PARSING]),
                        Page.updated_at < func.now() - self.settings.stale_after,
                    )
                    .values(
                        status=case(
                            (exhausted, PageStatus.FAILED.value), else_=PageStatus.PENDING.value
                        ),
                        error_code=case((exhausted, "processing_failed"), else_=None),
                        error_message=case(
                            (exhausted, "Processing this page failed repeatedly."), else_=None
                        ),
                    )
                    .returning(Page)
                )
            )
        for document_id in {page.document_id for page in pages}:
            async with self.sessions.begin() as session:
                document = await _lock_document(session, document_id)
                finished = document is not None and await _finish_if_done(session, document)
            if document is not None and finished:
                await self._publish_document(document)
        return {page.document_id for page in pages if page.status is PageStatus.PENDING}

    async def _publish_document(self, document: Document) -> None:
        await self.events.publish(
            document.id,
            DocumentEvent(
                status=document.status,
                page_count=document.page_count,
                error_code=document.error_code,
            ),
        )


_SUFFIXES = {
    MediaType.PDF: ".pdf",
    MediaType.PNG: ".png",
    MediaType.JPEG: ".jpg",
    MediaType.TIFF: ".tiff",
    MediaType.HTML: ".html",
}


async def _lock_document(session: AsyncSession, document_id: UUID) -> Document | None:
    document: Document | None = await session.scalar(
        select(Document).where(Document.id == document_id).with_for_update()
    )
    return document


async def _finish_if_done(session: AsyncSession, document: Document) -> bool:
    if document.status is not DocumentStatus.PARSING:
        return False
    row = (
        await session.execute(
            select(
                func.count().label("total"),
                func.count()
                .filter(Page.status.in_([PageStatus.PENDING, PageStatus.PARSING]))
                .label("unfinished"),
                func.count().filter(Page.status == PageStatus.FAILED).label("failed"),
                func.count(Page.error_code).label("with_errors"),
            ).where(Page.document_id == document.id)
        )
    ).one()
    if row.unfinished:
        return False
    document.page_count = row.total
    if row.failed == row.total:
        document.status = DocumentStatus.FAILED
        document.error_code = "no_readable_pages"
        document.error_message = "None of the pages could be read."
    elif row.with_errors:
        document.status = DocumentStatus.COMPLETED_WITH_ISSUES
    else:
        document.status = DocumentStatus.COMPLETED
    return True


def _record_result(row: Page, page: ParsedPage | None, duration_ms: int) -> None:
    if page is None:
        row.status = PageStatus.FAILED
        row.error_code = "unreadable_page"
        row.error_message = "This page could not be read."
        return
    row.status = PageStatus.PARSED
    row.method = page.method
    row.width = page.width
    row.height = page.height
    row.ocr_confidence = page.ocr_confidence
    row.duration_ms = duration_ms
    row.error_code = None
    row.error_message = None
    if page.is_unexpectedly_empty:
        row.error_code = "no_content_found"
        row.error_message = "This page is not blank, but nothing could be read from it."


def _element_rows(document_id: UUID, page: ParsedPage) -> list[Element]:
    return [
        Element(
            document_id=document_id,
            page_number=page.number,
            position=position,
            kind=element.kind,
            heading_level=element.heading_level,
            text=element.text,
            left=element.region.left,
            top=element.region.top,
            right=element.region.right,
            bottom=element.region.bottom,
            table=element.table.model_dump(mode="json") if element.table else None,
        )
        for position, element in enumerate(page.elements)
    ]
