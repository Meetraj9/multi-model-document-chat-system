from collections.abc import Iterable
from pathlib import Path

import pypdfium2 as pdfium
import pytest
from docchat_core.content import ElementKind
from docchat_core.documents import MediaType, PageMethod
from docchat_worker import parsing
from docchat_worker.parsing import PageParser, ParsedPage
from docchat_worker.settings import WorkerSettings
from docling_core.types.doc import (
    BoundingBox,
    CoordOrigin,
    DocItemLabel,
    DoclingDocument,
    ProvenanceItem,
    Size,
    TableCell,
    TableData,
)
from PIL import Image, ImageDraw


def place(page: int, span: tuple[int, int] = (0, 0)) -> ProvenanceItem:
    box = BoundingBox(l=10, t=180, r=50, b=100, coord_origin=CoordOrigin.BOTTOMLEFT)
    return ProvenanceItem(page_no=page, bbox=box, charspan=span)


@pytest.fixture
def document() -> DoclingDocument:
    document = DoclingDocument(name="sample")
    document.add_page(page_no=1, size=Size(width=100, height=200))
    document.add_page(page_no=2, size=Size(width=100, height=200))
    return document


def test_positions_become_page_fractions_from_the_top_left(document: DoclingDocument) -> None:
    document.add_heading("Title", level=2, prov=place(1))
    (element,) = parsing._elements_by_page(document, html=False)[0][1]
    assert (element.kind, element.heading_level) == (ElementKind.HEADING, 2)
    region = element.region
    assert (region.left, region.top, region.right, region.bottom) == (0.1, 0.1, 0.5, 0.5)


def test_text_that_crosses_pages_is_split_between_them(document: DoclingDocument) -> None:
    item = document.add_text(DocItemLabel.TEXT, "first second", prov=place(1, (0, 6)))
    item.prov.append(place(2, (6, 12)))
    pages, _ = parsing._elements_by_page(document, html=False)
    assert [element.text for element in pages[1]] == ["first "]
    assert [element.text for element in pages[2]] == ["second"]


def test_text_inside_a_table_is_not_repeated_beside_it(document: DoclingDocument) -> None:
    cell = TableCell(
        text="42\x00",
        start_row_offset_idx=0,
        end_row_offset_idx=1,
        start_col_offset_idx=0,
        end_col_offset_idx=1,
    )
    data = TableData(num_rows=1, num_cols=1, table_cells=[cell])
    table = document.add_table(data=data, prov=place(1))
    group = document.add_group(parent=table)
    document.add_text(DocItemLabel.TEXT, "42", prov=place(1), parent=group)
    (element,) = parsing._elements_by_page(document, html=False)[0][1]
    assert element.table is not None
    assert [cell.text for cell in element.table.cells] == ["42"]


def test_content_without_a_position_stays_beside_its_neighbour(document: DoclingDocument) -> None:
    document.add_text(DocItemLabel.TEXT, "placed", prov=place(2))
    document.add_text(DocItemLabel.TEXT, "unplaced")
    assert [element.text for element in parsing._elements_by_page(document, html=False)[0][2]] == [
        "placed",
        "unplaced",
    ]


def test_pages_are_grouped_into_contiguous_runs() -> None:
    assert list(parsing._contiguous_runs([7, 1, 2, 4, 5])) == [[1, 2], [4, 5], [7]]


@pytest.fixture
def parser(monkeypatch: pytest.MonkeyPatch) -> tuple[PageParser, list[list[int]]]:
    parser = PageParser(WorkerSettings())
    calls: list[list[int]] = []

    def convert(path: Path, run: list[int], previews: object) -> Iterable[ParsedPage]:
        calls.append(run)
        if 2 in run:
            return []
        return [ParsedPage(number, PageMethod.DIGITAL, 1, 1, b"", []) for number in run]

    monkeypatch.setattr(parser, "_convert", convert)
    return parser, calls


def parse(parser: PageParser, path: Path, media_type: MediaType, *numbers: int) -> list[ParsedPage]:
    return parser.parse(path, media_type, parser.preview(path, media_type, list(numbers)))


def test_one_bad_page_does_not_lose_the_rest_of_its_batch(
    parser: tuple[PageParser, list[list[int]]], tmp_path: Path
) -> None:
    subject, calls = parser
    path = tmp_path / "a.tiff"
    page = Image.new("L", (100, 100), "white")
    ImageDraw.Draw(page).rectangle((10, 10, 50, 50), fill="black")
    page.save(path, save_all=True, append_images=[page, page])
    pages = parse(subject, path, MediaType.TIFF, 1, 2, 3)
    assert [page.number for page in pages] == [1, 3]
    assert calls == [[1, 2, 3], [1], [2], [3]]


@pytest.mark.parametrize("shade", ["white", "black", "#f4ecd8"])
def test_blank_pages_skip_the_parser(
    parser: tuple[PageParser, list[list[int]]], tmp_path: Path, shade: str
) -> None:
    subject, calls = parser
    path = tmp_path / "a.png"
    Image.new("RGB", (100, 100), shade).save(path)
    (page,) = parse(subject, path, MediaType.PNG, 1)
    assert (page.method, calls) == (PageMethod.BLANK, [])


def test_a_page_with_only_a_small_mark_is_not_blank(
    parser: tuple[PageParser, list[list[int]]], tmp_path: Path
) -> None:
    subject, calls = parser
    pdf = pdfium.PdfDocument.new()
    page = pdf.new_page(612, 792)
    mark = pdfium.PdfImage.new(pdf)
    mark.set_bitmap(pdfium.PdfBitmap.from_pil(Image.new("RGB", (8, 8), "black")))
    mark.set_matrix(pdfium.PdfMatrix().scale(6, 6).translate(300, 400))
    page.insert_obj(mark)
    page.gen_content()
    path = tmp_path / "a.pdf"
    pdf.save(path)
    parse(subject, path, MediaType.PDF, 1)
    assert calls == [[1]]


def test_a_page_that_cannot_be_opened_is_left_out(
    parser: tuple[PageParser, list[list[int]]], tmp_path: Path
) -> None:
    subject, _ = parser
    path = tmp_path / "a.pdf"
    path.write_bytes(
        b"""%PDF-1.4
1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj
2 0 obj<</Type/Pages/Kids[3 0 R 4 0 R]/Count 2>>endobj
3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 72 72]>>endobj
4 0 obj<</Type/Broken>>endobj
trailer<</Root 1 0 R/Size 5>>
%%EOF"""
    )
    assert [page.number for page in parse(subject, path, MediaType.PDF, 1, 2)] == [1]


def text_pdf(path: Path, content: bytes) -> Path:
    stream = b"BT /F1 12 Tf 10 100 Td (" + content + b") Tj ET"
    path.write_bytes(
        b"""%%PDF-1.4
1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj
2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj
3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]/Contents 4 0 R
/Resources<</Font<</F1 5 0 R>>>>>>endobj
4 0 obj<</Length %d>>stream
%s
endstream endobj
5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj
trailer<</Root 1 0 R/Size 6>>
%%%%EOF"""
        % (len(stream), stream)
    )
    return path


def test_equal_pages_share_a_key_and_a_changed_digit_does_not(
    parser: tuple[PageParser, list[list[int]]], tmp_path: Path
) -> None:
    def key(name: str, content: bytes) -> str:
        path = text_pdf(tmp_path / name, content)
        return parser[0].preview(path, MediaType.PDF, [1])[1].content_key

    assert key("a", b"Total 1,234") == key("b", b"Total 1,234")
    assert key("a", b"Total 1,234") != key("c", b"Total 1,235")


def test_words_that_no_element_kept_lower_the_coverage(document: DoclingDocument) -> None:
    document.add_text(DocItemLabel.TEXT, "one two three", prov=place(1))
    elements = parsing._elements_by_page(document, html=False)[0][1]
    assert parsing._text_coverage("One two, three four", elements) == 0.75
    assert parsing._text_coverage(" ", elements) is None


def test_an_html_picture_that_was_not_loaded_is_recorded_not_kept(
    document: DoclingDocument,
) -> None:
    document.add_picture(prov=place(1))
    pages, missing = parsing._elements_by_page(document, html=True)
    assert 1 not in pages
    assert [(region.left, region.top) for region in missing[1]] == [(0.1, 0.1)]
    pages, missing = parsing._elements_by_page(document, html=False)
    assert [element.kind for element in pages[1]] == [ElementKind.FIGURE]
    assert not missing
