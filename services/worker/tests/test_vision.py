from io import BytesIO
from typing import Any, cast

from docchat_core.content import ElementContent, ElementKind, Region, TableCell, TableGrid
from docchat_core.model_limits import SharedRateLimiter
from docchat_worker.settings import WorkerSettings
from docchat_worker.vision import ChartValue, FigureReading, TableReading, TextReading, VisionReader
from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import RunnableLambda
from PIL import Image
from pydantic import BaseModel

REGION = Region(left=0.1, top=0.1, right=0.9, bottom=0.5)


class Limiter:
    async def add_tokens(self, count: int) -> None:
        pass


class Model:
    """Answers each kind of request with a fixed reading, or fails."""

    def __init__(self, readings: dict[type[BaseModel], BaseModel | Exception]) -> None:
        self.readings = readings
        self.asked: list[str] = []

    def with_structured_output(self, schema: type[BaseModel], **_: Any) -> Any:
        async def read(_: Any) -> BaseModel:
            self.asked.append(schema.__name__)
            reading = self.readings[schema]
            if isinstance(reading, Exception):
                raise reading
            return reading

        return RunnableLambda(read)


def image() -> bytes:
    body = BytesIO()
    Image.new("RGB", (100, 100), "white").save(body, format="WEBP")
    return body.getvalue()


def element(kind: ElementKind, text: str = "", table: TableGrid | None = None) -> ElementContent:
    return ElementContent(kind=kind, text=text, region=REGION, table=table)


def grid(rows: list[list[str]], header_rows: int = 1) -> TableGrid:
    cells = [
        TableCell(
            row=row,
            column=column,
            row_span=1,
            column_span=1,
            text=text,
            is_column_header=row < header_rows,
            is_row_header=False,
            region=Region(
                left=column / 3, top=row / 10, right=(column + 1) / 3, bottom=(row + 1) / 10
            ),
        )
        for row, texts in enumerate(rows)
        for column, text in enumerate(texts)
    ]
    return TableGrid(row_count=len(rows), column_count=len(rows[0]), cells=cells)


def reader(model: Model) -> VisionReader:
    return VisionReader(
        cast(BaseChatModel, model), cast(SharedRateLimiter, Limiter()), WorkerSettings()
    )


async def read(model: Model, *elements: ElementContent) -> list[ElementContent | None]:
    vision = reader(model)
    return await vision.read(image(), elements, vision.counter())


async def test_a_chart_is_described_with_its_values_marked_as_estimates() -> None:
    chart = FigureReading(
        kind="chart",
        description="Output by year.",
        values=[ChartValue(label="2024", series="Steel", value=525, unit="t")],
    )
    (figure,) = await read(Model({FigureReading: chart}), element(ElementKind.FIGURE))
    assert figure is not None
    assert figure.text == "Output by year.\n2024 (Steel): 525 t"
    assert (figure.read_by_model, figure.approximate) == (True, True)


async def test_text_is_copied_from_the_image() -> None:
    model = Model({TextReading: TextReading(text="Sodium 229.5 ppm")})
    (text,) = await read(model, element(ElementKind.TEXT, "Sod1um 22g.5 pprn"))
    assert text is not None
    assert (text.text, text.read_by_model) == ("Sodium 229.5 ppm", True)


async def test_a_table_is_copied_row_by_row() -> None:
    doubtful = grid([["Metal", "2023", "2024"], ["Steel", "420", "525"], ["", "80", "60"]])
    reading = TableReading(rows=[["Metal", "2023", "2024"], ["Steel", "420", "525"]], header_rows=1)
    model = Model({TableReading: reading})
    (read_table,) = await read(model, element(ElementKind.TABLE, table=doubtful))
    assert read_table is not None and read_table.table is not None
    assert read_table.table.row_count == 2
    assert [cell.text for cell in read_table.table.cells if cell.row == 1] == [
        "Steel",
        "420",
        "525",
    ]


async def test_a_failed_reading_is_returned_as_none_beside_the_others() -> None:
    model = Model({FigureReading: RuntimeError("unavailable"), TextReading: TextReading(text="x")})
    results = await read(model, element(ElementKind.FIGURE), element(ElementKind.TEXT, "y"))
    assert results[0] is None
    assert results[1] is not None and results[1].text == "x"
