import hashlib
import logging
import math
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from importlib.metadata import version
from io import BytesIO
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_raw
from docchat_core.content import ElementContent, ElementKind, Region, TableCell, TableGrid
from docchat_core.documents import MediaType, PageMethod
from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
from docling.datamodel.backend_options import HTMLBackendOptions
from docling.datamodel.base_models import InputFormat
from docling.datamodel.base_models import Page as DoclingPage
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
from docchat_worker.unread import find_unread_text

logger = logging.getLogger(__name__)

# Raise this when a change here alters stored pages, so that older results are not reused.
_REVISION = 4

_INK_CONTRAST = 32
_LONG_PAGE_EDGE_INCHES = 11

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
    content_key: str | None = None
    ocr_confidence: float | None = None
    source_dpi: float | None = None
    text_coverage: float | None = None
    rotation: int = 0
    turned: int = 0
    unread: list[Region] = field(default_factory=list)
    missing_pictures: list[Region] = field(default_factory=list)


@dataclass(frozen=True)
class PagePreview:
    image: Image.Image
    text: str
    content_key: str
    source_dpi: float | None

    @property
    def has_text(self) -> bool:
        return bool(self.text.strip())


class PageParser:
    def __init__(self, settings: WorkerSettings) -> None:
        self._settings = settings
        paged = PdfPipelineOptions(
            artifacts_path=settings.model_dir,
            # Judging the direction of single lines turns short numbers such as "-7" upside down.
            ocr_options=RapidOcrOptions(use_cls=False, detect_orientation=True),
            document_timeout=settings.parse_timeout_seconds,
            generate_page_images=True,
            generate_parsed_pages=True,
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
                # Images inside the file are loaded; those on other websites are not fetched.
                InputFormat.HTML: HTMLFormatOption(
                    backend_options=HTMLBackendOptions(render_page=True, fetch_images=True)
                ),
            },
        )

    def load_models(self) -> None:
        self._converter.initialize_pipeline(InputFormat.PDF)

    @property
    def version(self) -> str:
        return f"{version('docling')}/{_REVISION}/{self._settings.page_image_scale}"

    def preview(
        self, path: Path, media_type: MediaType, numbers: list[int]
    ) -> dict[int, PagePreview]:
        """Pages that cannot be opened are left out. HTML has no pages until it is parsed."""
        match media_type:
            case MediaType.HTML:
                return {}
            case MediaType.PDF:
                return self._preview_pdf(path, numbers)
            case _:
                return self._preview_image(path, numbers)

    def parse(
        self, path: Path, media_type: MediaType, previews: dict[int, PagePreview]
    ) -> list[ParsedPage]:
        if media_type is MediaType.HTML:
            return self._convert(path, None, {})

        blank = {
            number
            for number, preview in previews.items()
            if not preview.has_text
            and _ink_ratio(preview.image) <= self._settings.blank_page_max_ink_ratio
        }
        pages = [_blank_page(number, previews[number]) for number in blank]
        for run in _contiguous_runs(previews.keys() - blank):
            parsed = self._convert(path, run, previews)
            pages += parsed
            missing = set(run) - {page.number for page in parsed}
            if missing and len(run) > 1:
                # One bad page can fail the whole batch, so retry the rest separately.
                for number in sorted(missing):
                    pages += self._convert(path, [number], previews)
        pages = [
            self._upright(path, media_type, page, previews[page.number])
            if page.rotation and page.number in previews
            else page
            for page in pages
        ]
        return sorted(pages, key=lambda page: page.number)

    def _upright(
        self, path: Path, media_type: MediaType, page: ParsedPage, preview: PagePreview
    ) -> ParsedPage:
        """Reads a turned page again upright, because its text order and tables come out wrong."""
        with TemporaryDirectory() as folder:
            if media_type is MediaType.PDF:
                single = Path(folder) / "page.pdf"
                with pdfium.PdfDocument(path) as pdf:
                    copy = pdfium.PdfDocument.new()
                    copy.import_pages(pdf, [page.number - 1])
                    # Keeps the digital text, which an image of the page would lose.
                    copy[0].set_rotation((copy[0].get_rotation() + page.rotation) % 360)
                    copy.save(single)
                    copy.close()
                upright = self._preview_pdf(single, [1])
            else:
                single = Path(folder) / "page.png"
                # The rotation is clockwise, and Pillow turns counterclockwise.
                preview.image.rotate(-page.rotation, expand=True).save(single)
                upright = self._preview_image(single, [1])
            parsed = self._convert(single, [1], upright)
        if not parsed:
            logger.warning(
                "Page %d could not be read upright, so it is kept as it was", page.number
            )
            return page
        return replace(
            parsed[0],
            number=page.number,
            content_key=page.content_key,
            source_dpi=page.source_dpi,
            turned=page.rotation,
        )

    def _convert(
        self, path: Path, run: list[int] | None, previews: dict[int, PagePreview]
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

        elements, missing = _elements_by_page(result.document, html=run is None)
        scanned = {page.page_no: page for page in result.pages}
        pages = []
        for number, page in result.document.pages.items():
            if page.image is None or page.image.pil_image is None:
                continue
            found = elements.get(number, [])
            preview = previews.get(number)
            if preview is None:
                method, source_text = PageMethod.HTML, ""
            elif preview.has_text:
                method, source_text = PageMethod.DIGITAL, preview.text
            else:
                method, source_text = PageMethod.OCR, _recognised_text(scanned.get(number))
            pages.append(
                ParsedPage(
                    number=number,
                    method=method,
                    width=page.size.width,
                    height=page.size.height,
                    image=_encode(preview.image if preview else page.image.pil_image),
                    elements=found,
                    content_key=preview.content_key if preview else None,
                    ocr_confidence=_ocr_confidence(result, number),
                    source_dpi=preview.source_dpi if preview else None,
                    text_coverage=_text_coverage(source_text, found),
                    rotation=_rotation(scanned.get(number)),
                    unread=_unread_text(preview, scanned.get(number), found) if preview else [],
                    missing_pictures=missing.get(number, []),
                )
            )
        return pages

    def _preview_pdf(self, path: Path, numbers: list[int]) -> dict[int, PagePreview]:
        previews = {}
        with pdfium.PdfDocument(path) as pdf:
            # Without this, the values typed into a form are missing from the rendered page.
            pdf.init_forms()
            for number in numbers:
                try:
                    page = pdf[number - 1]
                    text = page.get_textpage().get_text_range()
                    image = page.render(scale=self._settings.page_image_scale).to_pil()
                    dpi = None if text.strip() else _scan_dpi(page)
                except pdfium.PdfiumError:
                    logger.warning("Page %d cannot be opened", number, exc_info=True)
                    continue
                previews[number] = self._make_preview(image.convert("RGB"), text, dpi)
        return previews

    def _preview_image(self, path: Path, numbers: list[int]) -> dict[int, PagePreview]:
        with Image.open(path) as image:
            return {
                number: self._make_preview(
                    frame.convert("RGB"), "", max(frame.size) / _LONG_PAGE_EDGE_INCHES
                )
                for number, frame in enumerate(ImageSequence.Iterator(image), start=1)
                if number in numbers
            }

    def _make_preview(self, image: Image.Image, text: str, dpi: float | None) -> PagePreview:
        digest = hashlib.sha256(f"{self.version}|{image.size}|{len(text)}|{text}".encode())
        digest.update(image.tobytes())
        return PagePreview(image=image, text=text, content_key=digest.hexdigest(), source_dpi=dpi)


def _scan_dpi(page: pdfium.PdfPage) -> float | None:
    """Resolution of the largest image on the page, which on a scan is the page itself."""
    densities = []
    for image in page.get_objects(filter=[pdfium_raw.FPDF_PAGEOBJ_IMAGE]):
        left, bottom, right, top = image.get_bounds()
        area = (right - left) * (top - bottom)
        if area > 0:
            pixels = math.prod(image.get_px_size())
            densities.append((area, math.sqrt(pixels / area) * 72))
    return max(densities)[1] if densities else None


def _recognised_text(page: DoclingPage | None) -> str:
    if page is None or page.parsed_page is None:
        return ""
    return " ".join(cell.text for cell in page.parsed_page.textline_cells)


def _rotation(page: DoclingPage | None) -> int:
    """How far most of the text is turned, in quarter turns given as degrees."""
    if page is None or page.parsed_page is None:
        return 0
    turns: Counter[int] = Counter()
    for cell in page.parsed_page.textline_cells:
        turns[round(cell.rect.angle_360 / 90) * 90 % 360] += len(cell.text)
    return turns.most_common(1)[0][0] if turns else 0


def _unread_text(
    preview: PagePreview, page: DoclingPage | None, elements: list[ElementContent]
) -> list[Region]:
    if page is None or page.parsed_page is None or page.size is None:
        return []
    height, width = page.size.height, page.size.width
    boxes = []
    recognised = []
    for cell in page.parsed_page.textline_cells:
        box = cell.rect.to_bounding_box().to_top_left_origin(height)
        region = Region(
            left=box.l / width, top=box.t / height, right=box.r / width, bottom=box.b / height
        )
        boxes.append(region)
        if cell.from_ocr:
            recognised.append(region)
    if preview.has_text:
        # Text taken from the file itself is complete, so only recognised tables are checked.
        areas = [
            element.region
            for element in elements
            if element.table and any(_contains(element.region, region) for region in recognised)
        ]
    else:
        areas = [Region(left=0, top=0, right=1, bottom=1)]
    pictures = [element.region for element in elements if element.kind is ElementKind.FIGURE]
    return find_unread_text(preview.image, areas, boxes, pictures) if areas else []


def _contains(outer: Region, inner: Region) -> bool:
    x, y = (inner.left + inner.right) / 2, (inner.top + inner.bottom) / 2
    return outer.left <= x <= outer.right and outer.top <= y <= outer.bottom


def _text_coverage(source: str, elements: list[ElementContent]) -> float | None:
    """The share of the page's words that were kept in an element."""
    expected = Counter(_words(source))
    if not expected:
        return None
    kept = Counter(word for element in elements for word in _words(element.text))
    return (expected & kept).total() / expected.total()


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def _ink_ratio(image: Image.Image) -> float:
    histogram = image.convert("L").histogram()
    background = max(range(len(histogram)), key=histogram.__getitem__)
    ink = sum(
        count for level, count in enumerate(histogram) if abs(level - background) > _INK_CONTRAST
    )
    return ink / sum(histogram)


def _blank_page(number: int, preview: PagePreview) -> ParsedPage:
    return ParsedPage(
        number=number,
        method=PageMethod.BLANK,
        width=preview.image.width,
        height=preview.image.height,
        image=_encode(preview.image),
        elements=[],
        content_key=preview.content_key,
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


def _elements_by_page(
    document: DoclingDocument, *, html: bool
) -> tuple[dict[int, list[ElementContent]], dict[int, list[Region]]]:
    """Also returns the places of HTML pictures whose image was not loaded."""
    pages: dict[int, list[ElementContent]] = {}
    missing: dict[int, list[Region]] = {}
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
            if html and isinstance(item, PictureItem) and item.image is None:
                missing.setdefault(number, []).append(region)
                continue
            text = item.text if isinstance(item, TextItem) else ""
            if len(places) > 1:
                text = text[start:end]
            element = _element(document, item, text, number, region)
            if element is not None:
                pages.setdefault(number, []).append(element)
            last_place = (number, region)
    return pages, missing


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
                is_column_header=cell.column_header,
                is_row_header=cell.row_header,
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
