from io import BytesIO
from typing import Any, cast

from docchat_core.content import ElementContent, ElementKind, Region, TableCell, TableGrid
from docchat_core.model_limits import SharedRateLimiter
from docchat_worker.parsing import ParsedPage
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


def page(*elements: ElementContent, confidence: float | None = None) -> ParsedPage:
    image = BytesIO()
    Image.new("RGB", (100, 100), "white").save(image, format="WEBP")
    return ParsedPage(
        number=1,
        method=cast(Any, "ocr"),
        width=100,
        height=100,
        image=image.getvalue(),
        elements=list(elements),
        ocr_confidence=confidence,
    )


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


async def test_a_chart_is_described_with_its_values_marked_as_estimates() -> None:
    chart = FigureReading(
        kind="chart",
        description="Output by year.",
        values=[ChartValue(label="2024", series="Steel", value=525, unit="t")],
    )
    model = Model({FigureReading: chart})
    (improved,) = await reader(model).improve([page(element(ElementKind.FIGURE))])
    (figure,) = improved.elements
    assert figure.text == "Output by year.\n2024 (Steel): 525 t"
    assert (figure.read_by_model, figure.approximate) == (True, True)
    assert figure.note.startswith("[Read from the page image by a model; its values are estimates")


async def test_text_is_read_again_only_on_a_poorly_read_scan() -> None:
    model = Model({TextReading: TextReading(text="Sodium 229.5 ppm")})
    text = element(ElementKind.TEXT, "Sod1um 22g.5 pprn")
    (good,) = await reader(model).improve([page(text, confidence=0.95)])
    assert good.elements == [text]
    (poor,) = await reader(model).improve([page(text, confidence=0.4)])
    assert poor.elements[0].text == "Sodium 229.5 ppm"
    assert poor.elements[0].read_by_model


async def test_a_table_with_a_row_that_lost_its_label_is_read_again() -> None:
    rows = [["Metal", "2023", "2024"], ["Steel", "420", "525"], ["", "80", "60"]]
    doubtful = grid([*rows, ["Copper", "1", "2"], ["Tin", "3", "4"]])
    reading = TableReading(rows=[["Metal", "2023", "2024"], ["Steel", "420", "525"]], header_rows=1)
    model = Model({TableReading: reading})
    (improved,) = await reader(model).improve([page(element(ElementKind.TABLE, table=doubtful))])
    table = improved.elements[0].table
    assert model.asked == ["TableReading"]
    assert table is not None and table.row_count == 2
    assert [cell.text for cell in table.cells if cell.row == 1] == ["Steel", "420", "525"]


async def test_a_clean_table_is_left_to_the_parser() -> None:
    model = Model({})
    clean = grid([["Metal", "2023", "2024"], ["Steel", "420", "525"], ["Copper", "80", "60"]])
    await reader(model).improve([page(element(ElementKind.TABLE, table=clean))])
    assert model.asked == []


async def test_a_failed_reading_keeps_what_the_parser_read() -> None:
    model = Model({FigureReading: RuntimeError("unavailable")})
    figure = element(ElementKind.FIGURE)
    (kept,) = await reader(model).improve([page(figure)])
    assert kept.elements == [figure]
