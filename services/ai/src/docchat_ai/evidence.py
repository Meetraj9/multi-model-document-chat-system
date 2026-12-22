"""What the tools returned during one question, under short ids that the model can cite."""

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from typing import Protocol
from uuid import UUID

import pyarrow as pa
from docchat_core.content import ElementContent
from docchat_core.conversations import Citation, QueryResult, SourceKind
from docchat_core.search import FoundPassage
from docchat_core.tables import ColumnKind, TablePlace, TableValue

from docchat_ai.library import DocumentSummary, LocatedPassage, PageContent, TableContent
from docchat_ai.numbers import KnownNumber, PrintedNumber, is_supported, numbers_in, scales_in
from docchat_ai.sql import QueryParts

_MAX_CITED_CELLS = 24
# A point between digits is kept, so that 1.5 does not equal 15.
_IGNORED = re.compile(r"(?<!\d)\.|\.(?!\d)|[^\w.]|_")


class CitationError(Exception):
    """The source does not prove the claim. The message is written for the model."""


class Source(Protocol):
    def numbers(self) -> Iterator[KnownNumber]: ...

    def cite(self, quote: str | None, stated: Sequence[PrintedNumber]) -> list[Citation]: ...


@dataclass(frozen=True)
class DocumentSource:
    document: DocumentSummary

    def numbers(self) -> Iterator[KnownNumber]:
        yield from numbers_in(f"{self.document.filename} {self.document.opening}")
        if self.document.page_count is not None:
            yield KnownNumber(self.document.page_count)

    def cite(self, quote: str | None, stated: Sequence[PrintedNumber]) -> list[Citation]:
        return [
            Citation(
                kind=SourceKind.DOCUMENT,
                document_id=self.document.id,
                filename=self.document.filename,
                places=[],
            )
        ]


@dataclass(frozen=True)
class PassageSource:
    passage: FoundPassage
    elements: list[ElementContent]

    @property
    def text(self) -> str:
        return "\n".join([*self.passage.heading_path, self.passage.text])

    def numbers(self) -> Iterator[KnownNumber]:
        yield from numbers_in(f"{self.passage.filename} {self.text}")

    def cite(self, quote: str | None, stated: Sequence[PrintedNumber]) -> list[Citation]:
        wanted = require_quote(quote, self.text)
        passage = self.passage
        quoted = [element.region for element in elements_with(wanted, self.elements)]
        return [
            Citation(
                kind=SourceKind.PASSAGE,
                document_id=passage.document_id,
                filename=passage.filename,
                places=[
                    TablePlace(page=passage.page, region=item) for item in quoted or passage.regions
                ],
                quote=quote,
                table_id=passage.table_id,
            )
        ]


@dataclass(frozen=True)
class PageSource:
    page: PageContent

    def numbers(self) -> Iterator[KnownNumber]:
        text = "\n".join(element_text(element) for element in self.page.elements)
        yield from numbers_in(f"{self.page.filename} {text}")
        if self.page.tables:
            scales = scales_in(text) or None
            yield from (KnownNumber(number.value, scales) for number in numbers_in(text))

    def cite(self, quote: str | None, stated: Sequence[PrintedNumber]) -> list[Citation]:
        elements = self.page.elements
        wanted = require_quote(quote, "\n".join(element_text(element) for element in elements))
        return [
            Citation(
                kind=SourceKind.PAGE,
                document_id=self.page.document_id,
                filename=self.page.filename,
                places=[
                    TablePlace(page=self.page.page, region=element.region)
                    for element in elements_with(wanted, elements) or elements
                ],
                quote=quote,
            )
        ]


@dataclass(frozen=True)
class TableSource:
    table: TableContent

    @cached_property
    def column_names(self) -> list[str]:
        """Names for SQL, made unique because printed headers often repeat."""
        names: list[str] = []
        taken = {"row", "section"}
        for index, column in enumerate(self.table.columns, start=1):
            base = " ".join(column.name.split()) or ("label" if index == 1 else f"column {index}")
            name, copy = base, 2
            while name.lower() in taken:
                name, copy = f"{base} ({copy})", copy + 1
            taken.add(name.lower())
            names.append(name)
        return names

    def as_rows(self) -> pa.Table:
        """One row for each printed row. Cells of a number column that hold no number are null."""
        rows: dict[int, dict[int, TableValue]] = defaultdict(dict)
        for value in self.table.values:
            rows[value.row][value.column] = value
        cells = [rows[number] for number in sorted(rows)]
        data = {
            "row": pa.array(sorted(rows), pa.int32()),
            "section": pa.array([next(iter(row.values())).section for row in cells], pa.string()),
        }
        for index, (name, column) in enumerate(
            zip(self.column_names, self.table.columns, strict=True)
        ):
            values = [row.get(index) for row in cells]
            data[name] = (
                pa.array([value.value if value else None for value in values], pa.float64())
                if column.kind is ColumnKind.NUMBER
                else pa.array([value.text if value else None for value in values], pa.string())
            )
        return pa.table(data)

    def as_cells(self) -> pa.Table:
        """One row for each cell, with the text as printed."""
        values = self.table.values
        return pa.table(
            {
                "row": pa.array([value.row for value in values], pa.int32()),
                "section": pa.array([value.section for value in values], pa.string()),
                "column": pa.array(
                    [self.column_names[value.column] for value in values], pa.string()
                ),
                "text": pa.array([value.text for value in values], pa.string()),
                "value": pa.array([value.value for value in values], pa.float64()),
                "unit": pa.array([value.unit for value in values], pa.string()),
                "page": pa.array([value.page for value in values], pa.int32()),
            }
        )

    @cached_property
    def heading(self) -> str:
        names = " ".join(column.name for column in self.table.columns)
        return f"{self.table.title or ''} {self.table.context or ''} {names}"

    @cached_property
    def scales(self) -> frozenset[float] | None:
        """More than one if the heading names exceptions, such as shares given in thousands."""
        stated = {float(self.table.scale)} if self.table.scale else set()
        return frozenset(stated | scales_in(self.heading)) or None

    def numbers(self) -> Iterator[KnownNumber]:
        table = self.table
        yield from numbers_in(f"{table.filename} {self.heading}")
        for value in table.values:
            if value.value is not None:
                yield KnownNumber(value.value, self.scales)
            else:
                yield from numbers_in(f"{value.section} {value.text}")

    def cite(self, quote: str | None, stated: Sequence[PrintedNumber]) -> list[Citation]:
        cells = [
            value
            for value in self.table.values
            if value.value is not None and self._is_stated(value.value, stated)
        ]
        return [self.citation(SourceKind.TABLE, cells)]

    def _is_stated(self, value: float, stated: Sequence[PrintedNumber]) -> bool:
        return any(is_supported(number, [KnownNumber(value, self.scales)]) for number in stated)

    def citation(
        self, kind: SourceKind, cells: Sequence[TableValue], result: QueryResult | None = None
    ) -> Citation:
        places = [TablePlace(page=cell.page, region=cell.region) for cell in cells if cell.region]
        return Citation(
            kind=kind,
            document_id=self.table.document_id,
            filename=self.table.filename,
            # The whole table, if no single cell can be named.
            places=places if 0 < len(places) <= _MAX_CITED_CELLS else self.table.places,
            table_id=self.table.id,
            result=result,
        )


@dataclass(frozen=True)
class QuerySource:
    result: QueryResult
    parts: QueryParts
    tables: list[TableSource]

    def numbers(self) -> Iterator[KnownNumber]:
        known = [table.scales for table in self.tables]
        # Nothing says in which scale typed values are, as for a table without a stated one.
        scales = (
            None
            if None in known or not known
            else frozenset().union(*(item or () for item in known))
        )
        for row in self.result.rows:
            for value in row:
                if isinstance(value, str):
                    yield from numbers_in(value)
                elif value is not None and not isinstance(value, bool):
                    yield KnownNumber(float(value), scales)
        yield KnownNumber(len(self.result.rows))
        for table in self.tables:
            yield from table.numbers()

    def cite(self, quote: str | None, stated: Sequence[PrintedNumber]) -> list[Citation]:
        return [
            table.citation(SourceKind.QUERY, list(self._cells(table)), self.result)
            for table in self.tables
        ]

    def _cells(self, table: TableSource) -> Iterator[TableValue]:
        """Cells in the columns the query names, in the rows whose text it names."""
        texts = [wanted for text in self.parts.texts if (wanted := normalised(text.strip("%")))]
        rows = {
            value.row
            for value in table.table.values
            for text in (value.text, value.section or "")
            if normalised(text) and any(wanted in normalised(text) for wanted in texts)
        }
        named = {name.lower() for name in (*self.parts.columns, *self.parts.texts)}
        for value in table.table.values:
            if value.row in rows and table.column_names[value.column].lower() in named:
                yield value


@dataclass
class Evidence:
    sources: dict[str, Source] = field(default_factory=dict)
    _ids: dict[tuple[str, object], str] = field(default_factory=dict)
    _documents: dict[str, UUID] = field(default_factory=dict)
    _tables: dict[str, UUID] = field(default_factory=dict)

    def add_document(self, document: DocumentSummary) -> str:
        source_id = self._id("D", document.id)
        self._documents[source_id] = document.id
        self.sources[source_id] = DocumentSource(document)
        return source_id

    def add_passage(self, located: LocatedPassage) -> str:
        source_id = self._id("S", located.passage.chunk_id)
        self.sources[source_id] = PassageSource(located.passage, located.elements)
        return source_id

    def add_page(self, page: PageContent) -> str:
        source_id = self._id("P", (page.document_id, page.page))
        self.sources[source_id] = PageSource(page)
        return source_id

    def name_table(self, table_id: UUID) -> str:
        """An id to ask for the table with. It can be cited only once its content was read."""
        source_id = self._id("T", table_id)
        self._tables[source_id] = table_id
        return source_id

    def add_table(self, table: TableContent) -> TableSource:
        source = TableSource(table)
        self.sources[self.name_table(table.id)] = source
        return source

    def add_query(self, source: QuerySource) -> str:
        source_id = self._id("Q", len(self._ids))
        self.sources[source_id] = source
        return source_id

    def document_id(self, source_id: str) -> UUID | None:
        return self._documents.get(source_id)

    def pages_seen(self) -> list[tuple[str, int]]:
        """Pages whose content a tool returned, which shows whether search found the evidence."""
        seen: set[tuple[str, int]] = set()
        for source in self.sources.values():
            match source:
                case PassageSource(passage=passage):
                    seen.add((passage.filename, passage.page))
                case PageSource(page=page):
                    seen.add((page.filename, page.page))
                case TableSource(table=table):
                    seen.update((table.filename, place.page) for place in table.places)
        return sorted(seen)

    def table_id(self, source_id: str) -> UUID | None:
        return self._tables.get(source_id)

    def name_document(self, document_id: UUID) -> str:
        source_id = self._id("D", document_id)
        self._documents[source_id] = document_id
        return source_id

    def _id(self, prefix: str, key: object) -> str:
        if (prefix, key) not in self._ids:
            number = sum(1 for used, _ in self._ids if used == prefix) + 1
            self._ids[(prefix, key)] = f"{prefix}{number}"
        return self._ids[(prefix, key)]


def element_text(element: ElementContent) -> str:
    if element.table is None:
        return element.text
    rows: dict[int, list[str]] = defaultdict(list)
    for cell in element.table.cells:
        rows[cell.row].append(" ".join(cell.text.split()))
    return "\n".join(" | ".join(rows[number]) for number in sorted(rows))


def elements_with(quote: str, elements: Sequence[ElementContent]) -> list[ElementContent]:
    """The elements that hold a normalised quote, which can also run over several of them."""
    texts = [(element, normalised(element_text(element))) for element in elements]
    whole = [element for element, text in texts if quote in text]
    return whole or [element for element, text in texts if text and text in quote]


def normalised(text: str) -> str:
    """Only letters and digits, because line breaks, dashes and quotation marks vary in copies."""
    return _IGNORED.sub("", unicodedata.normalize("NFKC", text).casefold())


def require_quote(quote: str | None, text: str) -> str:
    wanted = normalised(quote or "")
    if not wanted:
        raise CitationError("this source needs an exact quote")
    if wanted not in normalised(text):
        raise CitationError(f'the quote "{quote}" is not in this source')
    return wanted
