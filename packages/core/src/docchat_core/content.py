from enum import StrEnum

from pydantic import BaseModel


class ElementKind(StrEnum):
    HEADING = "heading"
    TEXT = "text"
    LIST_ITEM = "list_item"
    TABLE = "table"
    FIGURE = "figure"
    CAPTION = "caption"
    CODE = "code"
    FORMULA = "formula"
    PAGE_HEADER = "page_header"
    PAGE_FOOTER = "page_footer"


class Region(BaseModel):
    left: float
    top: float
    right: float
    bottom: float


class TableCell(BaseModel):
    row: int
    column: int
    row_span: int
    column_span: int
    text: str
    is_column_header: bool
    is_row_header: bool
    region: Region | None


class TableGrid(BaseModel):
    row_count: int
    column_count: int
    cells: list[TableCell]


class ElementContent(BaseModel):
    kind: ElementKind
    heading_level: int | None = None
    text: str
    region: Region
    table: TableGrid | None = None
