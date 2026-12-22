import re
import unicodedata
from enum import StrEnum

from pydantic import BaseModel

# A point between digits is kept, so that 1.5 does not equal 15.
_IGNORED = re.compile(r"(?<!\d)\.|\.(?!\d)|[^\w.]|_")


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
    # Read from the page image by a vision model, in place of the parser.
    read_by_model: bool = False
    # Values estimated from a drawing, such as the bars of a chart.
    approximate: bool = False

    @property
    def note(self) -> str:
        """Tells readers, people and models alike, that the text did not come from the parser."""
        if not self.read_by_model:
            return ""
        estimate = "; its values are estimates" if self.approximate else ""
        return f"[Read from the page image by a model{estimate}.] "


def normalised(text: str) -> str:
    """Only letters and digits, because line breaks, dashes and quotation marks vary in copies."""
    return _IGNORED.sub("", unicodedata.normalize("NFKC", text).casefold())
