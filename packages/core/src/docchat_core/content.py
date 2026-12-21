from pydantic import BaseModel

from docchat_core.documents import ElementKind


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
    is_header: bool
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
