from enum import StrEnum
from io import BytesIO

import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import BaseModel

from docchat_core.content import Region


class ColumnKind(StrEnum):
    NUMBER = "number"
    TEXT = "text"


class TableFlag(StrEnum):
    # The parser marked no header, so one was recognised from the content.
    HEADER_INFERRED = "header_inferred"
    NO_HEADER = "no_header"
    JOINED = "joined"
    # Read from the page image by a vision model, because the parser's reading was doubtful.
    READ_BY_MODEL = "read_by_model"


class TableColumn(BaseModel):
    name: str
    kind: ColumnKind
    unit: str | None = None


class TablePlace(BaseModel):
    page: int
    region: Region


class TableValue(BaseModel):
    row: int
    column: int
    # The row above that introduces a group of rows, such as "Weight:".
    section: str | None
    text: str
    value: float | None
    unit: str | None
    page: int
    region: Region | None


_SCHEMA = pa.schema(
    [
        pa.field("row", pa.int32(), nullable=False),
        pa.field("column", pa.int32(), nullable=False),
        pa.field("section", pa.string()),
        pa.field("text", pa.string(), nullable=False),
        pa.field("value", pa.float64()),
        pa.field("unit", pa.string()),
        pa.field("page", pa.int32(), nullable=False),
        pa.field(
            "region",
            pa.struct([(side, pa.float32()) for side in ("left", "top", "right", "bottom")]),
        ),
    ]
)


def write_table(values: list[TableValue]) -> bytes:
    table = pa.Table.from_pylist([value.model_dump() for value in values], schema=_SCHEMA)
    buffer = BytesIO()
    pq.write_table(table, buffer, compression="zstd")
    return buffer.getvalue()


def read_table(content: bytes) -> list[TableValue]:
    rows = pq.read_table(BytesIO(content)).to_pylist()
    return [TableValue.model_validate(row) for row in rows]
