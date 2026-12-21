import logging
import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from io import BytesIO
from itertools import groupby
from pathlib import Path

import pypdfium2 as pdfium
from docchat_core.content import ElementContent, Region, TableCell, TableGrid
from docchat_core.documents import ElementKind, MediaType, PageMethod
from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
from docling.datamodel.backend_options import HTMLBackendOptions
from docling.datamodel.base_models import InputFormat
from docling.datamodel.document import ConversionResult
from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions
from docling.document_converter import (
    DocumentConverter,
    HTMLFormatOption,
    ImageFormatOption,
    PdfFormatOption,
)
from docling_core.types.doc import (
    BoundingBox,
    ContentLayer,
    DocItem,
    DocItemLabel,
    DoclingDocument,
    PictureItem,
    SectionHeaderItem,
    TableItem,
    TextItem,
)
from PIL import Image, ImageSequence

from docchat_worker.settings import WorkerSettings

logger = logging.getLogger(__name__)

_INK_CONTRAST = 32

_KINDS = {
    DocItemLabel.TITLE: ElementKind.HEADING,
    DocItemLabel.SECTION_HEADER: ElementKind.HEADING,
    DocItemLabel.LIST_ITEM: ElementKind.LIST_ITEM,
    DocItemLabel.TABLE: ElementKind.TABLE,
    DocItemLabel.DOCUMENT_INDEX: ElementKind.TABLE,
    DocItemLabel.PICTURE: ElementKind.FIGURE,
    DocItemLabel.CHART: ElementKind.FIGURE,
    DocItemLabel.CAPTION: ElementKind.CAPTION,
    DocItemLabel.CODE: ElementKind.CODE,
    DocItemLabel.FORMULA: ElementKind.FORMULA,
    DocItemLabel.PAGE_HEADER: ElementKind.PAGE_HEADER,
    DocItemLabel.PAGE_FOOTER: ElementKind.PAGE_FOOTER,
}


@dataclass(frozen=True)
class ParsedPage:
    number: int
    method: PageMethod
    width: float
    height: float
    image: bytes
    elements: list[ElementContent]
    ocr_confidence: float | None = None

    @property
    def is_unexpectedly_empty(self) -> bool:
        return not self.elements and self.method in (PageMethod.DIGITAL, PageMethod.OCR)


@dataclass(frozen=True)
class _PagePreview:
    image: Image.Image
    has_text: bool


class PageParser:
    def __init__(self, settings: WorkerSettings) -> None:
        self._settings = settings
        paged = PdfPipelineOptions(
            artifacts_path=settings.model_dir,
            ocr_options=RapidOcrOptions(),
            document_timeout=settings.parse_timeout_seconds,
            generate_page_images=True,
            images_scale=settings.page_image_scale,
            accelerator_options=AcceleratorOptions(
                num_threads=settings.parser_threads, device=AcceleratorDevice.CPU
            ),
        )
        self._converter = DocumentConverter(
            allowed_formats=[InputFormat.PDF, InputFormat.IMAGE, InputFormat.HTML],
            format_options={
                InputFormat.PDF: PdfFormatOption(pipeline_options=paged),
                InputFormat.IMAGE: ImageFormatOption(pipeline_options=paged),
                # Rendering is what gives HTML elements a page and a position.
                InputFormat.HTML: HTMLFormatOption(
                    backend_options=HTMLBackendOptions(render_page=True)
                ),
            },
        )

    def load_models(self) -> None:
        self._converter.initialize_pipeline(InputFormat.PDF)

    def parse(self, path: Path, media_type: MediaType, numbers: list[int]) -> list[ParsedPage]:
        if media_type is MediaType.HTML:
            return self._convert(path, None, {})

        previews = _previews(path, media_type, numbers)
        blank = {
            number
            for number, preview in previews.items()
            if not preview.has_text
            and _ink_ratio(preview.image) <= self._settings.blank_page_max_ink_ratio
        }
        pages = [_blank_page(number, previews[number].image) for number in blank]
        for run in _contiguous_runs(previews.keys() - blank):
            parsed = self._convert(path, run, previews)
            pages += parsed
            missing = set(run) - {page.number for page in parsed}
            if missing and len(run) > 1:
                # One bad page can fail the whole batch, so retry the rest separately.
                for number in sorted(missing):
                    pages += self._convert(path, [number], previews)
        return sorted(pages, key=lambda page: page.number)

    def _convert(
        self, path: Path, run: list[int] | None, previews: dict[int, _PagePreview]
    ) -> list[ParsedPage]:
        try:
            if run is None:
                result = self._converter.convert(path, raises_on_error=False)
            else:
                result = self._converter.convert(
                    path, raises_on_error=False, page_range=(run[0], run[-1])
                )
        except Exception:
            logger.exception("Parser failed on pages %s", run or "all")
            return []
        for error in result.errors:
            logger.warning("Parser error on pages %s: %s", run or "all", error.error_message)

        elements = _elements_by_page(result.document)
        pages = []
        for number, page in result.document.pages.items():
            if page.image is None or page.image.pil_image is None:
                continue
            if run is None:
                method = PageMethod.HTML
            elif previews[number].has_text:
                method = PageMethod.DIGITAL
            else:
                method = PageMethod.OCR
            pages.append(
                ParsedPage(
                    number=number,
                    method=method,
                    width=page.size.width,
                    height=page.size.height,
                    image=_encode(page.image.pil_image),
                    elements=elements.get(number, []),
                    ocr_confidence=_ocr_confidence(result, number),
                )
            )
        return pages


def _previews(path: Path, media_type: MediaType, numbers: list[int]) -> dict[int, _PagePreview]:
    if media_type is MediaType.PDF:
        with pdfium.PdfDocument(path) as pdf:
            previews = {}
            for number in numbers:
                try:
                    previews[number] = _pdf_preview(pdf, number)
                except pdfium.PdfiumError:
                    logger.warning("Page %d cannot be opened", number, exc_info=True)
            return previews
    with Image.open(path) as image:
        frames = {
            number: frame.convert("L")
            for number, frame in enumerate(ImageSequence.Iterator(image), start=1)
            if number in numbers
        }
    return {number: _PagePreview(frame, has_text=False) for number, frame in frames.items()}


def _pdf_preview(pdf: pdfium.PdfDocument, number: int) -> _PagePreview:
    page = pdf[number - 1]
    has_text = bool(page.get_textpage().get_text_range().strip())
    return _PagePreview(page.render(grayscale=True).to_pil(), has_text)


def _ink_ratio(image: Image.Image) -> float:
    histogram = image.histogram()
    background = max(range(len(histogram)), key=histogram.__getitem__)
    ink = sum(
        count for level, count in enumerate(histogram) if abs(level - background) > _INK_CONTRAST
    )
    return ink / sum(histogram)


def _blank_page(number: int, image: Image.Image) -> ParsedPage:
    return ParsedPage(
        number=number,
        method=PageMethod.BLANK,
        width=image.width,
        height=image.height,
        image=_encode(image),
        elements=[],
    )


def _contiguous_runs(numbers: Iterable[int]) -> Iterator[list[int]]:
    for _, group in groupby(enumerate(sorted(numbers)), key=lambda pair: pair[1] - pair[0]):
        yield [number for _, number in group]


def _encode(image: Image.Image) -> bytes:
    buffer = BytesIO()
    image.save(buffer, format="WEBP", quality=80)
    return buffer.getvalue()


def _ocr_confidence(result: ConversionResult, number: int) -> float | None:
    scores = result.confidence.pages.get(number)
    return None if scores is None or math.isnan(scores.ocr_score) else scores.ocr_score


def _elements_by_page(document: DoclingDocument) -> dict[int, list[ElementContent]]:
    pages: dict[int, list[ElementContent]] = {}
    last_place = (1, Region(left=0, top=0, right=1, bottom=1))
    items = document.iterate_items(
        traverse_pictures=True,
        included_content_layers={ContentLayer.BODY, ContentLayer.FURNITURE},
    )
    for item, _ in items:
        if not isinstance(item, DocItem) or _is_table_cell_text(document, item):
            continue
        places = [
            (source.page_no, _region(document, source.page_no, source.bbox), source.charspan)
            for source in item.prov
        ]
        if not places:
            # Content without a position is kept beside the element before it.
            places = [(*last_place, (0, 0))]
        for number, region, (start, end) in places:
            text = item.text if isinstance(item, TextItem) else ""
            if len(places) > 1:
                text = text[start:end]
            element = _element(document, item, text, number, region)
            if element is not None:
                pages.setdefault(number, []).append(element)
            last_place = (number, region)
    return pages


def _is_table_cell_text(document: DoclingDocument, item: DocItem) -> bool:
    if not isinstance(item, TextItem):
        return False
    parent = item.parent.resolve(document) if item.parent else None
    while parent is not None:
        if isinstance(parent, TableItem):
            return True
        parent = parent.parent.resolve(document) if parent.parent else None
    return False


def _element(
    document: DoclingDocument, item: DocItem, text: str, number: int, region: Region
) -> ElementContent | None:
    if isinstance(item, TableItem):
        return ElementContent(
            kind=ElementKind.TABLE,
            text=_clean(item.export_to_markdown(doc=document)),
            region=region,
            table=_table(document, item, number),
        )
    if not text.strip() and not isinstance(item, PictureItem):
        return None
    return ElementContent(
        kind=_KINDS.get(item.label, ElementKind.TEXT),
        heading_level=item.level if isinstance(item, SectionHeaderItem) else None,
        text=_clean(text),
        region=region,
    )


def _clean(text: str) -> str:
    # PostgreSQL cannot store NUL characters, which some PDFs contain.
    return text.replace("\x00", "")


def _table(document: DoclingDocument, item: TableItem, number: int) -> TableGrid:
    return TableGrid(
        row_count=item.data.num_rows,
        column_count=item.data.num_cols,
        cells=[
            TableCell(
                row=cell.start_row_offset_idx,
                column=cell.start_col_offset_idx,
                row_span=cell.row_span,
                column_span=cell.col_span,
                text=_clean(cell.text),
                is_header=cell.column_header or cell.row_header,
                region=_region(document, number, cell.bbox) if cell.bbox else None,
            )
            for cell in item.data.table_cells
        ],
    )


def _region(document: DoclingDocument, number: int, box: BoundingBox) -> Region:
    size = document.pages[number].size
    box = box.to_top_left_origin(size.height)
    return Region(
        left=box.l / size.width,
        top=box.t / size.height,
        right=box.r / size.width,
        bottom=box.b / size.height,
    )
