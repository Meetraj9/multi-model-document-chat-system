"""What the document tools return, shared by the MCP server and the AI service that calls it."""

from collections import defaultdict
from uuid import UUID

import pyarrow as pa
from pydantic import BaseModel, ConfigDict

from docchat_core.chunks import ChunkKind
from docchat_core.content import ElementContent
from docchat_core.conversations import QueryResult
from docchat_core.documents import DocumentStatus
from docchat_core.search import FoundPassage
from docchat_core.tables import ColumnKind, TableColumn, TableFlag, TablePlace, TableValue

READY = (DocumentStatus.COMPLETED, DocumentStatus.COMPLETED_WITH_ISSUES)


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


class DocumentList(BaseModel):
    documents: list[DocumentSummary]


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


class SearchResults(BaseModel):
    passages: list[LocatedPassage]


class SearchRequest(BaseModel):
    query: str
    document_ids: list[UUID] | None
    kinds: list[ChunkKind] | None
    limit: int


class QueryAnswer(BaseModel):
    result: QueryResult


def column_names(table: TableContent) -> list[str]:
    """Names for SQL, made unique because printed headers often repeat."""
    names: list[str] = []
    taken = {"row", "section"}
    for index, column in enumerate(table.columns, start=1):
        base = " ".join(column.name.split()) or ("label" if index == 1 else f"column {index}")
        name, copy = base, 2
        while name.lower() in taken:
            name, copy = f"{base} ({copy})", copy + 1
        taken.add(name.lower())
        names.append(name)
    return names


def table_rows(table: TableContent) -> pa.Table:
    """One row for each printed row. Cells of a number column that hold no number are null."""
    rows: dict[int, dict[int, TableValue]] = defaultdict(dict)
    for value in table.values:
        rows[value.row][value.column] = value
    cells = [rows[number] for number in sorted(rows)]
    data = {
        "row": pa.array(sorted(rows), pa.int32()),
        "section": pa.array([next(iter(row.values())).section for row in cells], pa.string()),
    }
    for index, (name, column) in enumerate(zip(column_names(table), table.columns, strict=True)):
        values = [row.get(index) for row in cells]
        data[name] = (
            pa.array([value.value if value else None for value in values], pa.float64())
            if column.kind is ColumnKind.NUMBER
            else pa.array([value.text if value else None for value in values], pa.string())
        )
    return pa.table(data)


def table_cells(table: TableContent) -> pa.Table:
    """One row for each cell, with the text as printed."""
    names = column_names(table)
    values = table.values
    return pa.table(
        {
            "row": pa.array([value.row for value in values], pa.int32()),
            "section": pa.array([value.section for value in values], pa.string()),
            "column": pa.array([names[value.column] for value in values], pa.string()),
            "text": pa.array([value.text for value in values], pa.string()),
            "value": pa.array([value.value for value in values], pa.float64()),
            "unit": pa.array([value.unit for value in values], pa.string()),
            "page": pa.array([value.page for value in values], pa.int32()),
        }
    )
