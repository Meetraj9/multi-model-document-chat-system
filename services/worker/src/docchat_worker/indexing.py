import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from io import BytesIO
from itertools import batched
from uuid import UUID, uuid5

from docchat_core.chunks import Chunk, content_key, embedded_text
from docchat_core.database import SessionFactory
from docchat_core.documents import (
    Document,
    DocumentStatus,
    Element,
    MediaType,
    Page,
    PageStatus,
    Table,
)
from docchat_core.embedding import EmbeddingClient
from docchat_core.index import ChunkIndex, IndexedChunk
from docchat_core.storage import FileStorage
from docchat_core.tables import TableColumn, TablePlace, read_table
from sqlalchemy import delete, func, select, update

from docchat_worker.chunking import (
    Draft,
    PageContent,
    Passage,
    TableContent,
    pack,
    split_document,
    texts_to_count,
)
from docchat_worker.settings import WorkerSettings


@dataclass(frozen=True)
class DocumentIndexer:
    settings: WorkerSettings
    sessions: SessionFactory
    storage: FileStorage
    embedder: EmbeddingClient
    index: ChunkIndex

    async def index_document(self, document: Document) -> None:
        """Stops early if the document was deleted or finished by another worker meanwhile."""
        chunks = await self._make_chunks(document.id)
        async with self.sessions.begin() as session:
            if not await session.scalar(
                select(Document.id).where(Document.id == document.id).with_for_update()
            ):
                return
            await session.execute(delete(Chunk).where(Chunk.document_id == document.id))
            session.add_all(chunks)

        batches = list(batched(chunks, self.settings.index_batch_size, strict=False))
        for group in batched(batches, self.settings.index_concurrency, strict=False):
            await asyncio.gather(
                *(self.index.add([_indexed(document, chunk) for chunk in batch]) for batch in group)
            )
            if not await self._still_running(document.id):
                return
        await self.index.keep_only(document.id, [chunk.id for chunk in chunks])

    async def index_ahead(self, document_id: UUID) -> None:
        """Embeds the passages of the pages read so far, while later pages are parsed.

        Only a run of pages from the first is used, because a passage carries the headings above
        it. Tables are left for the end, as they may continue on pages not read yet. The points
        are hidden from search; indexing the document reuses their vectors and removes them.
        """
        async with self.sessions.begin() as session:
            document = await session.get(Document, document_id, with_for_update=True)
            if (
                document is None
                or document.status is not DocumentStatus.PARSING
                or document.media_type is MediaType.HTML
            ):
                return
            statuses = await session.scalars(
                select(Page.status).where(Page.document_id == document_id).order_by(Page.number)
            )
            done = 0
            for status in statuses:
                if status not in (PageStatus.PARSED, PageStatus.FAILED):
                    break
                done += 1
            start = document.indexed_ahead
            if done <= start:
                return
            document.indexed_ahead = done
        pages, _ = await self._load(document_id, last_page=done)
        passages = [
            passage
            for passage in split_document(pages, [], tables_pending=True)
            if passage.group.page > start
        ]
        if not passages:
            return
        chunks = _chunk_rows(document_id, await self._pack(passages), prefix="ahead")
        await self.index.add([_indexed(document, chunk, ready=False) for chunk in chunks])
        async with self.sessions() as session:
            status = await session.scalar(select(Document.status).where(Document.id == document_id))
        if status not in (DocumentStatus.PARSING, DocumentStatus.BUILDING_TABLES):
            # The document was indexed or deleted while these were embedded.
            await self.index.remove_not_ready(document_id)

    async def index_stored_chunks(self) -> int:
        """Indexes every finished document from its stored passages, without making new ones."""
        async with self.sessions() as session:
            documents = list(
                await session.scalars(
                    select(Document).where(
                        Document.status.in_(
                            [DocumentStatus.COMPLETED, DocumentStatus.COMPLETED_WITH_ISSUES]
                        )
                    )
                )
            )
        for document in documents:
            async with self.sessions() as session:
                chunks = list(
                    await session.scalars(
                        select(Chunk)
                        .where(Chunk.document_id == document.id)
                        .order_by(Chunk.position)
                    )
                )
            for batch in batched(chunks, self.settings.index_batch_size, strict=False):
                await self.index.add([_indexed(document, chunk) for chunk in batch])
            async with self.sessions() as session:
                if await session.get(Document, document.id) is None:
                    await self.index.remove_document(document.id)
        return len(documents)

    async def _still_running(self, document_id: UUID) -> bool:
        """Also marks the document as active, so that the sweep does not restart it."""
        async with self.sessions.begin() as session:
            found = await session.scalar(
                update(Document)
                .where(Document.id == document_id, Document.status == DocumentStatus.INDEXING)
                .values(updated_at=func.now())
                .returning(Document.id)
            )
        return found is not None

    async def _make_chunks(self, document_id: UUID) -> list[Chunk]:
        pages, tables = await self._load(document_id)
        return _chunk_rows(document_id, await self._pack(split_document(pages, tables)))

    async def _pack(self, passages: list[Passage]) -> list[Draft]:
        texts = texts_to_count(passages)
        counts = dict(zip(texts, await self.embedder.count_tokens(texts), strict=True))
        return pack(
            passages,
            counts,
            max_tokens=self.settings.chunk_max_tokens,
            min_tokens=self.settings.chunk_min_tokens,
        )

    async def _load(
        self, document_id: UUID, *, last_page: int | None = None
    ) -> tuple[list[PageContent], list[TableContent]]:
        """Tables are loaded only for the whole document."""
        elements = select(Element).where(Element.document_id == document_id)
        if last_page is not None:
            elements = elements.where(Element.page_number <= last_page)
        async with self.sessions() as session:
            pages: dict[int, PageContent] = {}
            for element in await session.scalars(
                elements.order_by(Element.page_number, Element.position)
            ):
                number = element.page_number
                pages.setdefault(number, PageContent(number, [])).elements.append(element.content)
            tables = []
            if last_page is None:
                rows = await session.scalars(select(Table).where(Table.document_id == document_id))
                tables = list(rows)
        return list(pages.values()), [await self._load_table(table) for table in tables]

    async def _load_table(self, table: Table) -> TableContent:
        content = BytesIO()
        async for part in self.storage.stream(table.values_key):
            content.write(part)
        return TableContent(
            id=table.id,
            title=table.title,
            context=table.context,
            columns=[TableColumn.model_validate(column) for column in table.columns],
            places=[TablePlace.model_validate(place) for place in table.places],
            values=read_table(content.getvalue()),
        )


def _chunk_rows(
    document_id: UUID, drafts: Sequence[Draft], *, prefix: str = "chunk"
) -> list[Chunk]:
    rows: dict[UUID, Chunk] = {}
    for draft in drafts:
        page = draft.group.page
        key = content_key(embedded_text(draft.heading_path, draft.text))
        # The same content on the same page keeps its id when the document is indexed again.
        copy = 0
        while (chunk_id := uuid5(document_id, f"{prefix}/{page}/{key}/{copy}")) in rows:
            copy += 1
        rows[chunk_id] = Chunk(
            id=chunk_id,
            document_id=document_id,
            position=len(rows),
            page=page,
            kind=draft.group.kind,
            heading_path=list(draft.heading_path),
            text=draft.text,
            regions=[region.model_dump() for region in draft.regions],
            table_id=draft.group.table_id,
            content_key=key,
        )
    return list(rows.values())


def _indexed(document: Document, chunk: Chunk, *, ready: bool = True) -> IndexedChunk:
    return IndexedChunk(
        ready=ready,
        id=chunk.id,
        user_id=document.owner_id,
        document_id=document.id,
        page=chunk.page,
        kind=chunk.kind,
        content_key=chunk.content_key,
        text=embedded_text(chunk.heading_path, chunk.text),
    )
