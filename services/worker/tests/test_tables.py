from itertools import count
from uuid import UUID

import pytest
from docchat_core.content import ElementContent, ElementKind, Region, TableCell, TableGrid
from docchat_core.issues import IssueKind
from docchat_core.tables import ColumnKind, TableFlag, read_table, write_table
from docchat_worker.tables.build import BuiltTable, PageElements, build_tables

DOCUMENT_ID = UUID(int=1)
Rows = list[list[str]]


def grid(
    rows: Rows, headers: int = 0, spans: dict[tuple[int, int], int] | None = None
) -> TableGrid:
    """Spans give the width of a cell; the positions it covers are left out."""
    spans = spans or {}
    width, height = len(rows[0]), len(rows)
    covered = {(r, c + k) for (r, c), size in spans.items() for k in range(1, size)}
    return TableGrid(
        row_count=height,
        column_count=width,
        cells=[
            TableCell(
                row=r,
                column=c,
                row_span=1,
                column_span=spans.get((r, c), 1),
                text=text,
                is_column_header=r < headers,
                is_row_header=False,
                region=Region(
                    left=c / width,
                    top=r / height,
                    right=(c + 0.8) / width,
                    bottom=(r + 0.03) / height,
                ),
            )
            for r, row in enumerate(rows)
            for c, text in enumerate(row)
            if (r, c) not in covered
        ],
    )


def table(content: TableGrid, top: float = 0.1, bottom: float = 0.9) -> ElementContent:
    region = Region(left=0.1, top=top, right=0.9, bottom=bottom)
    return ElementContent(kind=ElementKind.TABLE, text="", region=region, table=content)


def text(content: str, top: float, kind: ElementKind = ElementKind.TEXT) -> ElementContent:
    region = Region(left=0.1, top=top, right=0.9, bottom=top + 0.02)
    return ElementContent(kind=kind, text=content, region=region)


def build(
    *pages: list[ElementContent], joins: bool = True
) -> tuple[list[BuiltTable], set[IssueKind]]:
    numbers = count(1)
    tables, issues = build_tables(
        DOCUMENT_ID, [PageElements(next(numbers), 600, 800, elements, joins) for elements in pages]
    )
    return tables, {issue.kind for issue in issues}


def column_values(built: BuiltTable, column: int) -> list[float | None]:
    return [value.value for value in built.values if value.column == column]


def names(built: BuiltTable) -> list[str]:
    return [column.name for column in built.columns]


def test_nested_and_merged_headers_become_one_name_per_column() -> None:
    rows = [["", "Group A", "", "Group B"], ["Item", "Low", "High", "Low"], ["x", "1", "2", "3"]]
    (built,), issues = build([table(grid(rows, headers=2, spans={(0, 1): 2}))])
    assert names(built) == ["Item", "Group A / Low", "Group A / High", "Group B / Low"]
    assert (built.flags, issues) == ([], set())


def test_symbol_and_spacer_columns_are_folded_into_their_values() -> None:
    rows = [
        ["", "", "2024", "", "", "", "2023", "", ""],
        ["Cost", "", "$", "1,200", "", "", "$", "(90", ")"],
        ["Share", "", "", "12.5", "%", "", "", "10.0", "%"],
    ]
    (built,), issues = build([table(grid(rows, spans={(0, 2): 3, (0, 6): 3}))])
    assert names(built) == ["Column 1", "2024", "2023"]
    assert column_values(built, 1) == [1200, 12.5]
    assert column_values(built, 2) == [-90, 10]
    assert [value.unit for value in built.values if value.column == 2] == ["$", "%"]
    assert issues == set()


def test_a_header_is_inferred_only_above_numbers() -> None:
    (built,), _ = build([table(grid([["Part", "Mass"], ["Bolt", "2.5"], ["Nut", "1.5"]]))])
    assert (names(built), built.flags) == (["Part", "Mass"], [TableFlag.HEADER_INFERRED])
    (built,), _ = build([table(grid([["Phase", "Owner"], ["Design", "Ana"], ["Build", "Li"]]))])
    assert (built.flags, built.row_count) == ([TableFlag.NO_HEADER], 3)


def test_a_numeric_row_marked_as_header_is_kept_as_data() -> None:
    (built,), _ = build([table(grid([["Bolt", "2.5"], ["Nut", "1.5"]], headers=1))])
    assert built.flags == [TableFlag.NO_HEADER]
    assert column_values(built, 1) == [2.5, 1.5]


def test_values_swallowed_by_the_header_are_reported() -> None:
    rows = [["", "March 31, 2024 $ 63,090"], ["Added", "1,175.5"]]
    _, issues = build([table(grid(rows, headers=1))])
    assert issues == {IssueKind.VALUES_IN_HEADER}


def test_rows_know_the_section_they_belong_to() -> None:
    rows = [["", "2024"], ["Weight:", ""], ["Empty", "2.5"], ["Price:", ""], ["Empty", "9.5"]]
    (built,), _ = build([table(grid(rows, headers=1))])
    assert [v.section for v in built.values if v.text == "Empty"] == ["Weight:", "Price:"]
    assert built.columns[1].kind is ColumnKind.NUMBER


def test_a_column_that_is_not_clean_stays_text_and_is_reported() -> None:
    rows = [["Item", "Size"], ["a", "1.5"], ["b", "2.5"], ["c", "3.5"], ["d", "see note"]]
    (built,), issues = build([table(grid(rows, headers=1))])
    assert built.columns[1].kind is ColumnKind.TEXT
    assert column_values(built, 1) == [1.5, 2.5, 3.5, None]
    assert issues == {IssueKind.MIXED_COLUMN}


def test_several_values_in_one_cell_are_reported() -> None:
    rows = [["Device", "Pages/s"], ["Laptop Server", "1.27 0.60"]]
    _, issues = build([table(grid(rows, headers=1))])
    assert issues == {IssueKind.MERGED_CELLS}


def test_a_cell_that_reaches_over_an_empty_column_is_reported() -> None:
    rows = [
        ["Code", "Name", "Size"],
        ["A1", "pump", "1.5"],
        ["", "B2 valve", "2.5"],
        ["C3", "x", "3.5"],
    ]
    merged = grid(rows, headers=1)
    cell = next(cell for cell in merged.cells if cell.text == "B2 valve")
    assert cell.region is not None
    assert build([table(merged)])[1] == {IssueKind.MISSING_LABEL}
    cell.region = cell.region.model_copy(update={"left": 0.0})
    assert build([table(merged)])[1] == {IssueKind.MISSING_LABEL, IssueKind.MERGED_CELLS}


def test_unclear_separators_follow_the_document_or_are_reported() -> None:
    unclear = table(grid([["Item", "Amount"], ["a", "1.234"], ["b", "5.678"]], headers=1))
    (built,), issues = build([unclear])
    assert column_values(built, 1) == [None, None]
    assert issues == {IssueKind.AMBIGUOUS_NUMBERS}

    clear = table(grid([["Item", "Amount"], ["a", "1.234,50"], ["b", "7,25"]], headers=1))
    tables, issues = build([clear], [], [unclear])
    assert column_values(tables[1], 1) == [1234, 5678]
    assert issues == set()


def test_scale_is_recorded_but_not_applied() -> None:
    rows = [["Item", "Amount"], ["a", "1.5"]]
    note = text("Costs by item (in millions, except per unit amounts)", 0.05)
    (built,), _ = build([note, table(grid(rows, headers=1))])
    assert built.scale == 1_000_000
    assert built.context == note.text
    assert column_values(built, 1) == [1.5]


def test_layout_grids_are_not_tables() -> None:
    tables, issues = build([table(grid([["", "12"]])), table(grid([["", "a"], ["", "b"]]))])
    assert (tables, issues) == ([], set())


def test_an_empty_table_is_reported() -> None:
    assert build([table(grid([["", ""], ["", ""]]))]) == ([], {IssueKind.EMPTY_TABLE})


def test_a_table_printed_sideways_is_reported() -> None:
    sideways = grid([["Item", "Amount"], ["abcdef", "12345"], ["ghijkl", "67890"]], headers=1)
    for cell in sideways.cells:
        cell.region = Region(left=0.1, top=0.1, right=0.12, bottom=0.3)
    assert IssueKind.SIDEWAYS_TABLE in build([table(sideways)])[1]


HEADER = ["Item", "Amount"]
FOOTER = text("page 1", 0.97, ElementKind.PAGE_FOOTER)


@pytest.mark.parametrize("repeated", [True, False])
def test_a_table_over_three_pages_is_joined(repeated: bool) -> None:
    def part(rows: Rows, first: bool = False) -> list[ElementContent]:
        header = first or repeated
        return [table(grid([HEADER, *rows] if header else rows, headers=int(header))), FOOTER]

    (built,), issues = build(
        part([["a", "1.5"], ["b", "2.5"]], first=True),
        part([["c", "3.5"], ["d", "4.5"]]),
        part([["e", "5.5"], ["f", "6.5"]]),
    )
    assert column_values(built, 1) == [1.5, 2.5, 3.5, 4.5, 5.5, 6.5]
    assert [place.page for place in built.places] == [1, 2, 3]
    assert {value.page for value in built.values} == {1, 2, 3}
    assert (built.flags, issues) == ([TableFlag.JOINED], set())


def test_a_repeated_title_does_not_stop_a_join() -> None:
    rows = grid([HEADER, ["a", "1.5"]], headers=1)
    title = text("Table 2: Costs", 0.05, ElementKind.CAPTION)
    again = text("Table 2: Costs (continued)", 0.05, ElementKind.CAPTION)
    tables, issues = build([title, table(rows)], [again, table(rows)])
    assert (len(tables), issues) == (1, set())


def test_similar_tables_with_different_titles_stay_apart_and_are_reported() -> None:
    rows = grid([HEADER, ["a", "1.5"]], headers=1)
    first = [text("Table 2: Costs", 0.05, ElementKind.CAPTION), table(rows)]
    second = [text("Table 3: Prices", 0.05, ElementKind.CAPTION), table(rows)]
    tables, issues = build(first, second)
    assert (len(tables), issues) == (2, {IssueKind.UNCERTAIN_JOIN})


@pytest.mark.parametrize(
    ("first_after", "second"),
    [
        # Text follows the first table, so it ended on its page.
        ([text("More text.", 0.92)], grid([HEADER, ["a", "1.5"]], headers=1)),
        ([], grid([["Name", "Age", "City"], ["a", "41", "x"]], headers=1)),
        ([], grid([["Name", "Age"], ["a", "41"]], headers=1)),
    ],
)
def test_unrelated_tables_are_not_joined(
    first_after: list[ElementContent], second: TableGrid
) -> None:
    first = table(grid([HEADER, ["a", "1.5"]], headers=1))
    tables, _ = build([first, *first_after], [table(second)])
    assert len(tables) == 2


def test_tables_of_rendered_html_are_never_joined() -> None:
    rows = table(grid([HEADER, ["a", "1.5"]], headers=1))
    assert len(build([rows], [rows], joins=False)[0]) == 2


def test_ids_are_stable_and_values_survive_storage() -> None:
    page = [table(grid([HEADER, ["a", "$ 1.5"], ["b", ""]], headers=1))]
    (first,), _ = build(page)
    (second,), _ = build(page)
    assert first.id == second.id
    assert [v.model_dump(exclude={"region"}) for v in read_table(write_table(first.values))] == [
        v.model_dump(exclude={"region"}) for v in first.values
    ]
