from uuid import UUID

import pytest
from docchat_core.chunks import ChunkKind
from docchat_core.content import ElementContent, ElementKind, Region, TableCell, TableGrid
from docchat_core.tables import ColumnKind, TableColumn, TablePlace, TableValue
from docchat_worker.chunking import (
    Draft,
    PageContent,
    TableContent,
    pack,
    split_document,
    texts_to_count,
)

TABLE_ID = UUID(int=1)


def region(top: float = 0) -> Region:
    return Region(left=0, top=top, right=1, bottom=top + 0.1)


def element(text: str, kind: ElementKind = ElementKind.TEXT, top: float = 0) -> ElementContent:
    return ElementContent(kind=kind, text=text, region=region(top))


def chunk(
    *pages: list[ElementContent],
    tables: list[TableContent] | None = None,
    max_tokens: int = 20,
    min_tokens: int = 5,
) -> list[Draft]:
    contents = [PageContent(number, elements) for number, elements in enumerate(pages, start=1)]
    passages = split_document(contents, tables or [])
    # One word counts as one token.
    counts = {text: len(text.split()) for text in texts_to_count(passages)}
    return pack(passages, counts, max_tokens=max_tokens, min_tokens=min_tokens)


def words(count: int, prefix: str = "w") -> str:
    return " ".join(f"{prefix}{number}" for number in range(count))


def test_a_chunk_never_crosses_a_page_and_keeps_its_headings() -> None:
    first, second = chunk(
        [element("Pumps", ElementKind.HEADING), element("They move water.")],
        [element("They need oil.")],
    )
    assert (first.group.page, first.text) == (1, "Pumps\nThey move water.")
    assert (second.group.page, second.heading_path) == (2, ("Pumps",))


def test_headings_nest_by_level() -> None:
    def heading(text: str, level: int) -> ElementContent:
        content = element(text, ElementKind.HEADING)
        return content.model_copy(update={"heading_level": level})

    *_, last = chunk(
        [heading("A", 1), heading("B", 2), heading("C", 1), heading("D", 2)], [element("text")]
    )
    assert last.heading_path == ("C", "D")


def test_a_heading_starts_a_chunk_only_when_the_last_one_is_large_enough() -> None:
    small = [
        element("One", ElementKind.HEADING),
        element("tiny"),
        element("Two", ElementKind.HEADING),
    ]
    assert len(chunk(small)) == 1
    large = [
        element("One", ElementKind.HEADING),
        element(words(9)),
        element("Two", ElementKind.HEADING),
    ]
    assert [draft.text.splitlines()[0] for draft in chunk(large)] == ["One", "Two"]


@pytest.mark.parametrize(
    "text",
    [words(200), " ".join(f"{words(7)}." for _ in range(30)), "字" * 50, "\n".join(["line"] * 90)],
)
def test_long_text_is_split_without_losing_anything(text: str) -> None:
    drafts = chunk([element(text)])
    assert all(draft.tokens <= 20 for draft in drafts)
    assert "".join("".join(draft.text.split()) for draft in drafts) == "".join(text.split())


def test_running_headers_are_left_out_and_empty_pages_make_no_chunk() -> None:
    furniture = [
        element("Report 7", ElementKind.PAGE_HEADER),
        element("7", ElementKind.PAGE_FOOTER),
    ]
    assert chunk(furniture, []) == []


def test_a_figure_is_found_by_its_caption() -> None:
    drafts = chunk(
        [
            element("Before."),
            element("", ElementKind.FIGURE, top=0.3),
            element("Figure 1: Flow", ElementKind.CAPTION, top=0.5),
            element("After."),
        ]
    )
    assert [(draft.group.kind, draft.text) for draft in drafts] == [
        (ChunkKind.TEXT, "Before."),
        (ChunkKind.FIGURE, "Figure 1: Flow"),
        (ChunkKind.TEXT, "After."),
    ]
    assert drafts[1].regions == [region(0.3)]


def value(
    row: int, column: int, text: str, page: int = 1, section: str | None = None
) -> TableValue:
    return TableValue(
        row=row,
        column=column,
        section=section,
        text=text,
        value=None,
        unit=None,
        page=page,
        region=None,
    )


def table(values: list[TableValue], pages: int = 1) -> TableContent:
    return TableContent(
        id=TABLE_ID,
        title="Pump sizes",
        context="All sizes in mm.",
        columns=[
            TableColumn(name="Model", kind=ColumnKind.TEXT),
            TableColumn(name="Size", kind=ColumnKind.NUMBER, unit="mm"),
            TableColumn(name="Use", kind=ColumnKind.TEXT),
        ],
        places=[TablePlace(page=page, region=region()) for page in range(1, pages + 1)],
        values=values,
    )


def grid(*texts: str) -> ElementContent:
    cells = [
        TableCell(
            row=row,
            column=0,
            row_span=1,
            column_span=1,
            text=text,
            is_column_header=False,
            is_row_header=False,
            region=None,
        )
        for row, text in enumerate(texts)
    ]
    content = TableGrid(row_count=len(texts), column_count=1, cells=cells)
    return element("| markdown |", ElementKind.TABLE).model_copy(update={"table": content})


def test_a_table_is_described_by_its_names_and_not_its_numbers() -> None:
    values = [value(0, 0, "A1"), value(0, 1, "17.5"), value(0, 2, "cooling", section=None)]
    (draft,) = chunk([grid("x")], tables=[table(values)], max_tokens=40)
    assert (draft.group.kind, draft.group.table_id) == (ChunkKind.TABLE, TABLE_ID)
    assert draft.text == "Pump sizes\nAll sizes in mm.\nModel; Size (mm); Use\nA1 | cooling"


def test_each_part_of_a_long_table_repeats_what_the_table_is_about() -> None:
    values = [value(row, 0, f"row{row}", page=1 + row // 20, section="Large") for row in range(40)]
    drafts = chunk([grid("x")], [grid("x")], tables=[table(values, pages=2)], max_tokens=30)
    assert {draft.group.page for draft in drafts} == {1, 2}
    assert all(draft.text.startswith("Pump sizes\n") for draft in drafts)
    listed = [line for draft in drafts for line in draft.text.splitlines() if line[:3] == "row"]
    assert listed == [f"row{row}" for row in range(40)]


def test_a_table_with_only_numbers_can_still_be_found() -> None:
    (draft,) = chunk([grid("x")], tables=[table([value(0, 1, "17.5")])], max_tokens=40)
    assert draft.text.endswith("Model; Size (mm); Use")


def test_a_grid_that_is_not_a_table_is_kept_as_text() -> None:
    (draft,) = chunk([grid("Dear reader,", "thank you.")])
    assert (draft.group.kind, draft.text) == (ChunkKind.TEXT, "Dear reader, thank you.")


def test_a_table_description_longer_than_a_chunk_is_shortened() -> None:
    wide = table([value(0, 0, "A1")])
    wide = TableContent(wide.id, words(500), None, wide.columns, wide.places, wide.values)
    (draft,) = chunk([grid("x")], tables=[wide])
    assert draft.tokens <= 20
    assert "…" in draft.text
    assert draft.text.endswith("A1")


def test_with_tables_pending_the_text_around_a_table_is_split_as_it_will_be() -> None:
    page = [element("Before the table."), grid("x"), element("After the table.", top=0.5)]
    contents = [PageContent(1, page)]
    pending = [p for p in split_document(contents, [], tables_pending=True) if p.text]
    final = split_document(contents, [table([value(0, 0, "A1")])])
    assert [p.text for p in pending] == [p.text for p in final if p.group.kind is ChunkKind.TEXT]
    assert len(pending) == 2
