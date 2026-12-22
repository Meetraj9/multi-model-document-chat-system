"""Read access to one user's documents. The user id always comes from the caller's identity."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from io import BytesIO
from uuid import UUID

from docchat_core.chunks import ChunkKind
from docchat_core.content import ElementContent, ElementKind
from docchat_core.database import SessionFactory
from docchat_core.documents import Document, DocumentDetail, DocumentStatus, Element, Table
from docchat_core.index import ChunkIndex
from docchat_core.search import FoundPassage, search_passages
from docchat_core.storage import FileStorage
from docchat_core.tables import TableColumn, TableFlag, TablePlace, TableValue, read_table
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, tuple_

READY = (DocumentStatus.COMPLETED, DocumentStatus.COMPLETED_WITH_ISSUES)
_OPENING_CHARACTERS = 300


class NotFoundError(Exception):
    pass


class DetailSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    value: str
    page: int


class DocumentSummary(BaseModel):
    id: UUID
    filename: str
    status: DocumentStatus
    page_count: int | None
    # The first words of the document, which usually say what it is.
    opening: str
    # Facts such as its title and dates, each as printed on a page.
    details: list[DetailSummary]


class TableSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str | None
    context: str | None
    columns: list[TableColumn]
    places: list[TablePlace]
    row_count: int
    scale: int | None
    flags: list[TableFlag]


class TableContent(TableSummary):
    document_id: UUID
    filename: str
    values: list[TableValue]


class PageContent(BaseModel):
    document_id: UUID
    filename: str
    page: int
    elements: list[ElementContent]
    tables: list[TableSummary]


class LocatedPassage(BaseModel):
    passage: FoundPassage
    # The parts of the page that the passage was made from, so that a quote can be located.
    elements: list[ElementContent]


@dataclass(frozen=True)
class Library:
    sessions: SessionFactory
    storage: FileStorage
    index: ChunkIndex

    async def list_documents(self, *, user_id: str) -> list[DocumentSummary]:
        async with self.sessions() as session:
            documents = list(
                await session.scalars(
                    select(Document)
                    .where(Document.owner_id == user_id)
                    .order_by(Document.filename, Document.created_at)
                )
            )
            words: dict[UUID, str] = defaultdict(str)
            for document_id, text in await session.execute(
                select(Element.document_id, Element.text)
                .where(
                    Element.document_id.in_([document.id for document in documents]),
                    Element.page_number == 1,
                    Element.kind != ElementKind.TABLE,
                    Element.text != "",
                )
                .order_by(Element.document_id, Element.position)
            ):
                if len(words[document_id]) < _OPENING_CHARACTERS:
                    words[document_id] += " ".join(text.split()) + " "
            details: dict[UUID, list[DetailSummary]] = defaultdict(list)
            for detail in await session.scalars(
                select(DocumentDetail)
                .where(DocumentDetail.document_id.in_([document.id for document in documents]))
                .order_by(DocumentDetail.document_id, DocumentDetail.position)
            ):
                details[detail.document_id].append(DetailSummary.model_validate(detail))
        return [
            DocumentSummary(
                id=document.id,
                filename=document.filename,
                status=document.status,
                page_count=document.page_count,
                opening=words[document.id][:_OPENING_CHARACTERS].strip(),
                details=details[document.id],
            )
            for document in documents
        ]

    async def search(
        self,
        *,
        user_id: str,
        query: str,
        document_ids: Sequence[UUID] | None,
        kinds: Sequence[ChunkKind] | None,
        limit: int,
    ) -> list[LocatedPassage]:
        passages = await search_passages(
            self.sessions,
            self.index,
            user_id=user_id,
            query=query,
            document_ids=document_ids,
            kinds=kinds,
            limit=limit,
        )
        # The passages are the user's own, so their pages are too.
        pages: dict[tuple[UUID, int], list[ElementContent]] = defaultdict(list)
        async with self.sessions() as session:
            for element in await session.scalars(
                select(Element)
                .where(
                    tuple_(Element.document_id, Element.page_number).in_(
                        {(passage.document_id, passage.page) for passage in passages}
                    )
                )
                .order_by(Element.position)
            ):
                pages[element.document_id, element.page_number].append(element.content)
        return [
            LocatedPassage(
                passage=passage,
                elements=[
                    element
                    for element in pages[passage.document_id, passage.page]
                    if element.region in passage.regions
                ],
            )
            for passage in passages
        ]

    async def get_page(self, *, user_id: str, document_id: UUID, page: int) -> PageContent:
        async with self.sessions() as session:
            document = await session.scalar(
                select(Document).where(
                    Document.id == document_id,
                    Document.owner_id == user_id,
                    Document.status.in_(READY),
                )
            )
            if document is None:
                raise NotFoundError("There is no such document.")
            if not 1 <= page <= (document.page_count or 0):
                raise NotFoundError(f"The document has pages 1 to {document.page_count}.")
            elements = await session.scalars(
                select(Element)
                .where(Element.document_id == document_id, Element.page_number == page)
                .order_by(Element.position)
            )
            tables = await session.scalars(
                select(Table).where(Table.document_id == document_id).order_by(Table.position)
            )
            summaries = [TableSummary.model_validate(table) for table in tables]
            return PageContent(
                document_id=document.id,
                filename=document.filename,
                page=page,
                elements=[element.content for element in elements],
                tables=[table for table in summaries if any(p.page == page for p in table.places)],
            )

    async def get_table(self, *, user_id: str, table_id: UUID) -> TableContent:
        async with self.sessions() as session:
            row = (
                await session.execute(
                    select(Table, Document.filename)
                    .join(Document, Document.id == Table.document_id)
                    .where(Table.id == table_id, Document.owner_id == user_id)
                )
            ).one_or_none()
        if row is None:
            raise NotFoundError("There is no such table.")
        table, filename = row
        content = BytesIO()
        async for part in self.storage.stream(table.values_key):
            content.write(part)
        return TableContent(
            **TableSummary.model_validate(table).model_dump(),
            document_id=table.document_id,
            filename=filename,
            values=read_table(content.getvalue()),
        )
