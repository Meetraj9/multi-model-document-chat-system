import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable, Sequence
from concurrent.futures import Executor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from io import BytesIO
from itertools import batched
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from docchat_core.content import ElementContent, ElementKind
from docchat_core.database import SessionFactory, lock_owner
from docchat_core.documents import (
    Document,
    DocumentDetail,
    DocumentIssue,
    DocumentStatus,
    Element,
    MediaType,
    ModelReading,
    Page,
    PageMethod,
    PageStatus,
    Table,
    document_prefix,
    page_image_key,
    table_values_key,
)
from docchat_core.events import DocumentEvent, IngestionEvents, PageEvent
from docchat_core.index import ChunkIndex
from docchat_core.issues import Issue, Severity
from docchat_core.model_limits import TokenCounter
from docchat_core.queue import (
    enqueue_document,
    enqueue_indexing,
    enqueue_pages,
    enqueue_regions,
    enqueue_tables,
)
from docchat_core.storage import FileStorage
from docchat_core.tables import write_table
from docchat_core.usage import ModelPurpose, ModelUsage, cost_usd
from sqlalchemy import and_, case, delete, exists, func, or_, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession
from taskiq import AsyncBroker

from docchat_worker.details import Detail, DetailsReader, PageText
from docchat_worker.indexing import DocumentIndexer
from docchat_worker.inspection import DocumentRejectedError, count_pages
from docchat_worker.parsing import PageParser, ParsedPage
from docchat_worker.quality import check_pages, link_to_elements, model_readings
from docchat_worker.reuse import PageReuse
from docchat_worker.settings import WorkerSettings
from docchat_worker.tables.build import BuiltTable, PageElements, build_tables
from docchat_worker.vision import VisionReader

logger = logging.getLogger(__name__)

ORPHAN_LIST_LIMIT = 1_000


class Deleted:
    """The document was deleted while a stage was working on it."""


@dataclass(frozen=True)
class Ingestion:
    settings: WorkerSettings
    sessions: SessionFactory
    storage: FileStorage
    events: IngestionEvents
    broker: AsyncBroker
    parser: PageParser
    executor: Executor
    reuse: PageReuse
    indexer: DocumentIndexer
    index: ChunkIndex
    vision: VisionReader | None = None
    details: DetailsReader | None = None
    indexing_ahead: set[asyncio.Task[None]] = field(default_factory=set)

    async def process_document(self, document_id: UUID) -> None:
        document = await self._claim_document(document_id)
        if document is not None:
            await self._inspect(document)
        async with self.sessions() as session:
            found = await session.get(Document, document_id)
        if found is None:
            return
        if found.status is DocumentStatus.PARSING:
            await self._queue_pages(found.owner_id)
        elif found.status is DocumentStatus.BUILDING_TABLES:
            await enqueue_tables(self.broker, document_id)
        elif found.status is DocumentStatus.INDEXING:
            await enqueue_indexing(self.broker, document_id)
        elif found.status is DocumentStatus.READING_REGIONS:
            await enqueue_regions(self.broker, document_id)

    async def parse_pages(self, document_id: UUID, numbers: list[int]) -> None:
        claimed = await self._claim_pages(document_id, numbers)
        if claimed is None:
            logger.info("Skipping pages %s of %s: already handled", numbers, document_id)
            return
        document, numbers = claimed

        started = time.monotonic()
        reused = await self.reuse.find_document_pages(document, numbers)
        parsed: list[ParsedPage] = []
        if not reused:
            async with self._original(document) as path:
                previews = await self._run(self.parser.preview, path, document.media_type, numbers)
                reused = await self.reuse.find_pages(previews)
                new = {number: page for number, page in previews.items() if number not in reused}
                if new or document.media_type is MediaType.HTML:
                    parsed = await self._run(self.parser.parse, path, document.media_type, new)
        pages = [*reused.values(), *parsed]
        duration_ms = round((time.monotonic() - started) * 1000 / max(len(pages), 1))

        for page in pages:
            await self.storage.upload(
                page_image_key(document_id, page.number), BytesIO(page.image), "image/webp"
            )
        saved = await self._save_pages(document_id, numbers, pages, set(reused), duration_ms)
        await self._continue(document_id, saved)
        await self._queue_pages(document.owner_id)
        ahead = asyncio.create_task(self.indexer.index_ahead(document_id))
        self.indexing_ahead.add(ahead)
        ahead.add_done_callback(self._ahead_done)

    def _ahead_done(self, task: asyncio.Task[None]) -> None:
        self.indexing_ahead.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error("Indexing ahead failed; the document is indexed in full", exc_info=error)

    async def build_tables(self, document_id: UUID) -> None:
        document = await self._claim_stage(document_id, DocumentStatus.BUILDING_TABLES)
        if document is None:
            logger.info("Skipping tables of %s: already handled", document_id)
            return
        pages, elements = await self._load_pages(document_id)
        tables, table_issues = await self._run(
            build_tables, document_id, _page_elements(pages, elements)
        )
        details: list[Detail] | None = None
        detail_issues: list[Issue] = []
        if not document.details_read:
            details, detail_issues = await self._read_details(document, pages, elements)
        issues = link_to_elements(
            [*check_pages(pages, elements, self.settings), *table_issues, *detail_issues], elements
        )
        for table in tables:
            await self.storage.upload(
                table_values_key(document_id, table.id),
                BytesIO(write_table(table.values)),
                "application/vnd.apache.parquet",
            )
        readings = model_readings(issues, elements)
        outcome = await self._save_tables(document_id, pages, tables, details, issues, readings)
        await self._continue(document_id, outcome)

    async def _read_details(
        self, document: Document, pages: Sequence[Page], elements: dict[int, list[Element]]
    ) -> tuple[list[Detail], list[Issue]]:
        if self.details is None:
            return [], []
        texts = [
            PageText(
                number=page.number,
                # A figure's text is a description, not what is printed.
                text="\n".join(
                    element.text
                    for element in elements.get(page.number, [])
                    if element.kind is not ElementKind.FIGURE
                ),
            )
            for page in pages
        ]
        counter = self.details.counter()
        started = time.monotonic()
        found = await self.details.read(texts, counter)
        await self._record_usage(document, ModelPurpose.DETAILS, counter, started)
        return found

    async def read_regions(self, document_id: UUID) -> None:
        """Reads the regions the user asked for with the vision model, then rebuilds the rest."""
        document = await self._claim_stage(document_id, DocumentStatus.READING_REGIONS)
        if document is None:
            logger.info("Skipping regions of %s: already handled", document_id)
            return
        async with self.sessions() as session:
            requested = list(
                await session.scalars(
                    select(Element)
                    .where(
                        Element.document_id == document_id,
                        Element.model_reading == ModelReading.REQUESTED,
                    )
                    .order_by(Element.page_number, Element.position)
                )
            )
        by_page: dict[int, list[Element]] = {}
        for element in requested:
            by_page.setdefault(element.page_number, []).append(element)
        results: dict[tuple[int, int], ElementContent | None] = {}
        if self.vision is None:
            logger.warning("No model key is set, so the regions of %s were not read", document_id)
            results = {(element.page_number, element.position): None for element in requested}
        else:
            counter = self.vision.counter()
            started = time.monotonic()
            for number, elements in by_page.items():
                image = BytesIO()
                async for part in self.storage.stream(page_image_key(document_id, number)):
                    image.write(part)
                read = await self.vision.read(
                    image.getvalue(), [element.content for element in elements], counter
                )
                for element, content in zip(elements, read, strict=True):
                    results[(number, element.position)] = content
            await self._record_usage(document, ModelPurpose.REGIONS, counter, started)
        await self._continue(document_id, await self._save_regions(document_id, results))

    async def _save_regions(
        self, document_id: UUID, results: dict[tuple[int, int], ElementContent | None]
    ) -> Document | Deleted | None:
        async with self.sessions.begin() as session:
            document = await _lock_document(session, document_id)
            if document is None:
                return Deleted()
            if document.status is not DocumentStatus.READING_REGIONS:
                return None
            for (number, position), content in results.items():
                values: dict[str, object] = {"model_reading": ModelReading.FAILED}
                if content is not None:
                    values = {
                        "model_reading": None,
                        "text": content.text,
                        "table": content.table.model_dump(mode="json") if content.table else None,
                        "read_by_model": content.read_by_model,
                        "approximate": content.approximate,
                    }
                await session.execute(
                    update(Element)
                    .where(
                        Element.document_id == document_id,
                        Element.page_number == number,
                        Element.position == position,
                    )
                    .values(**values)
                )
            document.status = DocumentStatus.BUILDING_TABLES
            document.attempts = 0
        return document

    async def _record_usage(
        self, document: Document, purpose: ModelPurpose, counter: TokenCounter, started: float
    ) -> None:
        if not counter.calls:
            return
        async with self.sessions.begin() as session:
            session.add(
                ModelUsage(
                    document_id=document.id,
                    owner_id=document.owner_id,
                    purpose=purpose,
                    calls=counter.calls,
                    input_tokens=counter.input_tokens,
                    cached_input_tokens=counter.cached_input_tokens,
                    output_tokens=counter.output_tokens,
                    cost_usd=cost_usd(counter, self.settings),
                    duration_ms=round((time.monotonic() - started) * 1000),
                )
            )

    async def index_document(self, document_id: UUID) -> None:
        document = await self._claim_stage(document_id, DocumentStatus.INDEXING)
        if document is None:
            logger.info("Skipping indexing of %s: already handled", document_id)
            return
        await self.indexer.index_document(document)
        await self._continue(document_id, await self._finish_indexing(document_id))

    async def _continue(self, document_id: UUID, outcome: Document | Deleted | None) -> None:
        """Acts on a stage's result: the document if its status changed, None if it did not."""
        if isinstance(outcome, Deleted):
            await self._delete_content(document_id)
        elif outcome is not None:
            await self._publish_document(outcome)
            if outcome.status is DocumentStatus.BUILDING_TABLES:
                await enqueue_tables(self.broker, document_id)
            elif outcome.status is DocumentStatus.INDEXING:
                await enqueue_indexing(self.broker, document_id)

    async def _delete_content(self, document_id: UUID) -> None:
        # The files go last: they are what the sweep looks for if this is interrupted.
        await self.index.remove_document(document_id)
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
                await self._delete_content(document_id)
            deleted += len(orphans)
        return deleted

    @asynccontextmanager
    async def _original(self, document: Document) -> AsyncIterator[Path]:
        with TemporaryDirectory() as directory:
            path = Path(directory) / f"original{_SUFFIXES[document.media_type]}"
            await self.storage.download(document.original_key, path)
            yield path

    async def _run[**P, T](self, work: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        call = partial(work, *args, **kwargs)
        return await asyncio.get_running_loop().run_in_executor(self.executor, call)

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
            async with self._original(document) as path:
                page_count = await self._run(count_pages, path, document.media_type)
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
            values = {
                "status": DocumentStatus.PARSING,
                "page_count": page_count,
                "parser_version": self.parser.version,
            }
            event = DocumentEvent(status=DocumentStatus.PARSING, page_count=page_count)

        async with self.sessions.begin() as session:
            if event.status is DocumentStatus.PARSING:
                await lock_owner(session, document.owner_id)
                if rejection := await self._over_page_limit(session, document, page_count or 1):
                    logger.info("Rejected %s: %s", document.id, rejection.code)
                    values = {
                        "status": DocumentStatus.FAILED,
                        "error_code": rejection.code,
                        "error_message": rejection.message,
                    }
                    event = DocumentEvent(status=DocumentStatus.FAILED, error_code=rejection.code)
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

    async def _over_page_limit(
        self, session: AsyncSession, document: Document, page_count: int
    ) -> DocumentRejectedError | None:
        """HTML counts as one page here, because its pages are known only after parsing."""
        used = await session.scalar(
            select(func.coalesce(func.sum(Document.page_count), 0)).where(
                Document.owner_id == document.owner_id,
                Document.id != document.id,
                Document.status != DocumentStatus.FAILED,
            )
        )
        limit = self.settings.max_pages_per_user
        if (used or 0) + page_count <= limit:
            return None
        return DocumentRejectedError(
            "page_limit_reached",
            f"This document has {page_count} pages, and your documents already hold {used} of "
            f"the {limit} pages allowed. Delete documents to make room, then upload it again.",
        )

    async def _queue_pages(self, owner_id: str) -> None:
        """Sends the user's next pages to the queue, keeping only a few of them there at once.

        Users take turns: each has at most a few batches waiting, so a large upload does not make
        everyone else's documents wait behind all of its pages.
        """
        async with self.sessions.begin() as session:
            await lock_owner(session, owner_id)
            owned = select(Document.id).where(
                Document.owner_id == owner_id, Document.status == DocumentStatus.PARSING
            )
            in_flight = await session.scalar(
                select(func.count()).where(
                    Page.document_id.in_(owned),
                    Page.status.in_([PageStatus.QUEUED, PageStatus.PARSING]),
                )
            )
            room = self.settings.max_queued_pages_per_user - (in_flight or 0)
            if room <= 0:
                return
            rows = await session.execute(
                select(Page.document_id, Page.number, Page.attempts)
                .join(Document, Document.id == Page.document_id)
                .where(Page.document_id.in_(owned), Page.status == PageStatus.PENDING)
                .order_by(Document.created_at, Document.id, Page.number)
                .limit(room)
            )
            pending = [(row.document_id, row.number, row.attempts) for row in rows.all()]
            batches = _batches(pending, self.settings.page_batch_size)
            for document_id, numbers in batches:
                await session.execute(
                    update(Page)
                    .where(Page.document_id == document_id, Page.number.in_(numbers))
                    .values(status=PageStatus.QUEUED)
                )
        for document_id, numbers in batches:
            await enqueue_pages(self.broker, document_id, numbers)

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
                    Page.status.in_([PageStatus.QUEUED, PageStatus.PENDING]),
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
        self,
        document_id: UUID,
        numbers: list[int],
        pages: Sequence[ParsedPage],
        reused: set[int],
        duration_ms: int,
    ) -> Document | Deleted | None:
        parsed = {page.number: page for page in pages}
        async with self.sessions.begin() as session:
            document = await _lock_document(session, document_id)
            if document is None:
                return Deleted()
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
                row.reused = number in reused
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
            finished = await _finish_parsing(session, document)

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
        return document if finished else None

    async def _claim_stage(self, document_id: UUID, stage: DocumentStatus) -> Document | None:
        async with self.sessions.begin() as session:
            document: Document | None = await session.scalar(
                update(Document)
                .where(Document.id == document_id, Document.status == stage)
                .values(attempts=Document.attempts + 1)
                .returning(Document)
            )
        return document

    async def _load_pages(self, document_id: UUID) -> tuple[list[Page], dict[int, list[Element]]]:
        async with self.sessions() as session:
            pages = await session.scalars(
                select(Page).where(Page.document_id == document_id).order_by(Page.number)
            )
            elements: dict[int, list[Element]] = {}
            for element in await session.scalars(
                select(Element)
                .where(Element.document_id == document_id)
                .order_by(Element.page_number, Element.position)
            ):
                elements.setdefault(element.page_number, []).append(element)
            return list(pages), elements

    async def _save_tables(
        self,
        document_id: UUID,
        pages: Sequence[Page],
        tables: Sequence[BuiltTable],
        details: Sequence[Detail] | None,
        issues: Sequence[Issue],
        readings: dict[tuple[int, int], ModelReading | None],
    ) -> Document | Deleted | None:
        """Details that are None were read before and are kept."""
        async with self.sessions.begin() as session:
            document = await _lock_document(session, document_id)
            if document is None:
                return Deleted()
            if document.status is not DocumentStatus.BUILDING_TABLES:
                return None
            await session.execute(delete(Table).where(Table.document_id == document_id))
            await session.execute(
                delete(DocumentIssue).where(DocumentIssue.document_id == document_id)
            )
            session.add_all(
                Table(
                    id=table.id,
                    document_id=document_id,
                    position=position,
                    title=table.title,
                    context=table.context,
                    columns=[column.model_dump(mode="json") for column in table.columns],
                    places=[place.model_dump(mode="json") for place in table.places],
                    row_count=table.row_count,
                    scale=table.scale,
                    flags=list(table.flags),
                )
                for position, table in enumerate(tables)
            )
            if details is not None:
                await session.execute(
                    delete(DocumentDetail).where(DocumentDetail.document_id == document_id)
                )
                session.add_all(
                    DocumentDetail(
                        document_id=document_id,
                        position=position,
                        name=detail.name,
                        value=detail.value,
                        page=detail.page,
                    )
                    for position, detail in enumerate(details)
                )
                document.details_read = True
            await _mark_readings(session, document_id, readings)
            session.add_all(
                DocumentIssue(
                    document_id=document_id,
                    position=position,
                    kind=issue.kind,
                    severity=issue.severity,
                    message=issue.message,
                    page=issue.page,
                    region=issue.region.model_dump() if issue.region else None,
                    elements=issue.elements,
                )
                for position, issue in enumerate(issues)
            )
            if all(page.status is PageStatus.FAILED for page in pages):
                document.status = DocumentStatus.FAILED
                document.error_code = "no_readable_pages"
                document.error_message = "None of the pages could be read."
            else:
                document.status = DocumentStatus.INDEXING
                document.attempts = 0
        return document

    async def _finish_indexing(self, document_id: UUID) -> Document | Deleted | None:
        async with self.sessions.begin() as session:
            document = await _lock_document(session, document_id)
            if document is None:
                return Deleted()
            if document.status is not DocumentStatus.INDEXING:
                return None
            has_issues = await session.scalar(
                select(
                    exists().where(
                        DocumentIssue.document_id == document_id,
                        DocumentIssue.severity != Severity.INFO,
                    )
                )
            )
            document.status = (
                DocumentStatus.COMPLETED_WITH_ISSUES if has_issues else DocumentStatus.COMPLETED
            )
        return document

    async def _release_stale_documents(self) -> set[UUID]:
        exhausted = Document.attempts >= self.settings.max_attempts
        async with self.sessions.begin() as session:
            documents = list(
                await session.scalars(
                    update(Document)
                    .where(
                        Document.status.in_(
                            [
                                DocumentStatus.UPLOADED,
                                DocumentStatus.INSPECTING,
                                DocumentStatus.BUILDING_TABLES,
                                DocumentStatus.INDEXING,
                                DocumentStatus.READING_REGIONS,
                            ]
                        ),
                        Document.updated_at < func.now() - self.settings.stale_after,
                    )
                    .values(
                        status=case(
                            (exhausted, DocumentStatus.FAILED.value),
                            (
                                Document.status == DocumentStatus.INSPECTING,
                                DocumentStatus.UPLOADED.value,
                            ),
                            else_=Document.status,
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
        return {
            document.id for document in documents if document.status is not DocumentStatus.FAILED
        }

    async def _release_stale_pages(self) -> set[UUID]:
        exhausted = (Page.attempts >= self.settings.max_attempts) & (
            Page.status == PageStatus.PARSING
        )
        async with self.sessions.begin() as session:
            pages = list(
                await session.scalars(
                    update(Page)
                    .where(
                        or_(
                            and_(
                                Page.status == PageStatus.PARSING,
                                Page.updated_at < func.now() - self.settings.stale_after,
                            ),
                            # Waiting this long means its message was lost; waiting is not stale.
                            and_(
                                Page.status == PageStatus.QUEUED,
                                Page.updated_at < func.now() - self.settings.requeue_after,
                            ),
                        )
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
                finished = document is not None and await _finish_parsing(session, document)
            await self._continue(document_id, document if finished else None)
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


async def _finish_parsing(session: AsyncSession, document: Document) -> bool:
    if document.status is not DocumentStatus.PARSING:
        return False
    total, unfinished = (
        await session.execute(
            select(
                func.count(),
                func.count().filter(
                    Page.status.in_([PageStatus.PENDING, PageStatus.QUEUED, PageStatus.PARSING])
                ),
            ).where(Page.document_id == document.id)
        )
    ).one()
    if unfinished:
        return False
    document.page_count = total
    document.status = DocumentStatus.BUILDING_TABLES
    document.attempts = 0
    return True


def _batches(pages: Sequence[tuple[UUID, int, int]], size: int) -> list[tuple[UUID, list[int]]]:
    """Fresh pages go in batches by document. A page that was running when a worker died goes
    alone, in case it was the cause."""
    batches: list[tuple[UUID, list[int]]] = []
    fresh: dict[UUID, list[int]] = {}
    for document_id, number, attempts in pages:
        if attempts:
            batches.append((document_id, [number]))
        else:
            fresh.setdefault(document_id, []).append(number)
    for document_id, numbers in fresh.items():
        batches += [(document_id, list(batch)) for batch in batched(numbers, size, strict=False)]
    return batches


async def _mark_readings(
    session: AsyncSession, document_id: UUID, readings: dict[tuple[int, int], ModelReading | None]
) -> None:
    await session.execute(
        update(Element).where(Element.document_id == document_id).values(model_reading=None)
    )
    for state in ModelReading:
        keys = [key for key, value in readings.items() if value is state]
        if keys:
            await session.execute(
                update(Element)
                .where(
                    Element.document_id == document_id,
                    tuple_(Element.page_number, Element.position).in_(keys),
                )
                .values(model_reading=state)
            )


def _page_elements(pages: Sequence[Page], elements: dict[int, list[Element]]) -> list[PageElements]:
    return [
        PageElements(
            number=page.number,
            width=page.width,
            height=page.height,
            elements=[element.content for element in elements.get(page.number, [])],
            can_continue=page.method is not PageMethod.HTML and not page.rotation,
        )
        for page in pages
        if page.width and page.height
    ]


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
    row.content_key = page.content_key
    row.ocr_confidence = page.ocr_confidence
    row.source_dpi = page.source_dpi
    row.rotation = page.rotation
    row.turned = page.turned
    row.text_coverage = page.text_coverage
    row.unread = [region.model_dump() for region in page.unread]
    row.missing_pictures = [region.model_dump() for region in page.missing_pictures]
    row.duration_ms = duration_ms
    row.error_code = None
    row.error_message = None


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
            read_by_model=element.read_by_model,
            approximate=element.approximate,
        )
        for position, element in enumerate(page.elements)
    ]
