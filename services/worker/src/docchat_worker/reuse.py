import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace
from io import BytesIO
from typing import Any

from docchat_core.content import Region
from docchat_core.database import SessionFactory
from docchat_core.documents import (
    Document,
    DocumentStatus,
    Element,
    MediaType,
    Page,
    PageStatus,
)
from docchat_core.storage import FileStorage, StorageError
from sqlalchemy import ColumnElement, select, tuple_
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import InstrumentedAttribute

from docchat_worker.parsing import PagePreview, ParsedPage

logger = logging.getLogger(__name__)

# The stages that start once every page has been handled.
STATUSES_AFTER_PARSING = (
    DocumentStatus.BUILDING_TABLES,
    DocumentStatus.INDEXING,
    DocumentStatus.COMPLETED,
    DocumentStatus.COMPLETED_WITH_ISSUES,
)


@dataclass(frozen=True)
class PageReuse:
    """Finds pages that were already parsed, for any user. Callers copy them; nothing is shared."""

    sessions: SessionFactory
    storage: FileStorage

    async def find_document_pages(
        self, document: Document, numbers: list[int]
    ) -> dict[int, ParsedPage]:
        """Pages of an equal file that the same parser version parsed in full."""
        async with self.sessions() as session:
            source = await session.scalar(
                select(Document.id)
                .where(
                    Document.sha256 == document.sha256,
                    Document.id != document.id,
                    Document.parser_version == document.parser_version,
                    Document.status.in_(STATUSES_AFTER_PARSING),
                    ~select(Page)
                    .where(Page.document_id == Document.id, Page.status != PageStatus.PARSED)
                    .exists(),
                )
                .limit(1)
            )
        if source is None:
            return {}
        # The first unit of an HTML file stands for all the pages that it renders to.
        whole = document.media_type is MediaType.HTML
        wanted = Page.document_id == source
        if not whole:
            wanted &= Page.number.in_(numbers)
        return {page.number: page for page in await self._load(wanted, Page.number)}

    async def find_pages(self, previews: dict[int, PagePreview]) -> dict[int, ParsedPage]:
        keys = [preview.content_key for preview in previews.values()]
        # Equal pages exist in many documents, and one copy is enough.
        loaded = await self._load(Page.content_key.in_(keys), Page.content_key)
        by_key = {page.content_key: page for page in loaded}
        return {
            number: replace(by_key[preview.content_key], number=number)
            for number, preview in previews.items()
            if preview.content_key in by_key
        }

    async def _load(
        self, wanted: ColumnElement[bool], one_per: InstrumentedAttribute[Any]
    ) -> list[ParsedPage]:
        async with self.sessions() as session:
            # One snapshot, so that a page deleted meanwhile is not read without its elements.
            await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            pages = list(
                await session.scalars(
                    select(Page)
                    .ext(distinct_on(one_per))
                    .where(wanted, Page.status == PageStatus.PARSED)
                )
            )
            elements = await session.scalars(
                select(Element)
                .where(
                    tuple_(Element.document_id, Element.page_number).in_(
                        [(page.document_id, page.number) for page in pages]
                    )
                )
                .order_by(Element.position)
            )
            by_page: dict[tuple[object, int], list[Element]] = {}
            for element in elements:
                by_page.setdefault((element.document_id, element.page_number), []).append(element)
        return await self._copy(pages, by_page)

    async def _copy(
        self, pages: Sequence[Page], elements: dict[tuple[object, int], list[Element]]
    ) -> list[ParsedPage]:
        copies = []
        for page in pages:
            if page.method is None or page.width is None or page.height is None:
                return []
            image = BytesIO()
            try:
                async for chunk in self.storage.stream(page.image_key):
                    image.write(chunk)
            except StorageError:
                logger.warning("Could not reuse pages, so they are parsed again", exc_info=True)
                return []
            found = elements.get((page.document_id, page.number), [])
            copies.append(
                ParsedPage(
                    number=page.number,
                    method=page.method,
                    width=page.width,
                    height=page.height,
                    image=image.getvalue(),
                    elements=[element.content for element in found],
                    content_key=page.content_key,
                    ocr_confidence=page.ocr_confidence,
                    source_dpi=page.source_dpi,
                    rotation=page.rotation,
                    turned=page.turned,
                    text_coverage=page.text_coverage,
                    unread=[Region.model_validate(region) for region in page.unread],
                )
            )
        return copies
