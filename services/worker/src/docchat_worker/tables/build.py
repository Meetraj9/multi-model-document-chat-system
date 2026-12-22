import re
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID, uuid5

from docchat_core.content import ElementContent, ElementKind, TableGrid
from docchat_core.issues import Issue, IssueKind, Severity
from docchat_core.tables import ColumnKind, TableColumn, TableFlag, TablePlace, TableValue

from docchat_worker.tables.grids import Cell, CleanTable, Column, clean_table
from docchat_worker.tables.joins import JoinedTable, PlacedTable, join_tables, place_table
from docchat_worker.tables.numbers import (
    CellValue,
    DecimalMark,
    Reading,
    find_decimal_mark,
    read_cell,
)

_MAX_CONTEXT_CHARACTERS = 300
_CONTEXT_ELEMENTS = 2
_MAX_EXAMPLES = 3
_SCALES = {
    "thousand": 10**3,
    "lakh": 10**5,
    "million": 10**6,
    "crore": 10**7,
    "billion": 10**9,
    "trillion": 10**12,
}
_SCALE = re.compile(rf"\bin\s+(?:\w+\s+){{0,2}}?({'|'.join(_SCALES)})s?\b", re.IGNORECASE)

_PROBLEMS = {
    IssueKind.MERGED_CELLS: "Several values share one cell",
    IssueKind.AMBIGUOUS_NUMBERS: "A separator may mean thousands or decimals",
    IssueKind.MIXED_COLUMN: "Some cells are not numbers",
}


@dataclass(frozen=True)
class PageElements:
    number: int
    width: float
    height: float
    elements: list[ElementContent]
    # HTML tables are whole already, and on a turned page the top and bottom are not where
    # a table would continue.
    can_continue: bool


@dataclass(frozen=True)
class BuiltTable:
    id: UUID
    title: str | None
    # The text just above the table, which often states units and exceptions to them.
    context: str | None
    columns: list[TableColumn]
    places: list[TablePlace]
    row_count: int
    scale: int | None
    flags: list[TableFlag]
    values: list[TableValue]


def build_tables(
    document_id: UUID, pages: Sequence[PageElements]
) -> tuple[list[BuiltTable], list[Issue]]:
    document_mark = _document_mark(pages)
    issues: list[Issue] = []
    placed: list[PlacedTable] = []
    whole: list[JoinedTable] = []
    marks: dict[tuple[int, float, float], DecimalMark | None] = {}
    for page in pages:
        for element in page.elements:
            if element.table is None:
                continue
            place = TablePlace(page=page.number, region=element.region)
            if not any(cell.text.strip() for cell in element.table.cells):
                message = "A table was found here, but nothing could be read from it."
                issues.append(_issue(IssueKind.EMPTY_TABLE, Severity.ERROR, message, place))
                continue
            if _is_sideways(element.table, page):
                message = "This table is printed sideways, so its rows and columns may be mixed up."
                issues.append(_issue(IssueKind.SIDEWAYS_TABLE, Severity.WARNING, message, place))
            mark = _table_mark(element.table, document_mark)
            table = clean_table(element.table, page.number, mark)
            if table is None:
                continue
            item = place_table(page.number, element, table, page.elements)
            marks[_place_key(place)] = mark
            if page.can_continue:
                placed.append(item)
            else:
                whole.append(JoinedTable([item], table))

    joined, doubts = join_tables(placed)
    issues += [
        _issue(
            IssueKind.UNCERTAIN_JOIN,
            Severity.WARNING,
            f"This table may continue the one on page {doubt.first.page}. They are kept separate.",
            TablePlace(page=doubt.second.page, region=doubt.second.region),
        )
        for doubt in doubts
    ]
    built = []
    for group in [*joined, *whole]:
        first = group.parts[0]
        key = _place_key(TablePlace(page=first.page, region=first.region))
        finished, found = _finish(document_id, group, marks[key])
        built.append(finished)
        issues += found
    return built, issues


def _finish(
    document_id: UUID, joined: JoinedTable, mark: DecimalMark | None
) -> tuple[BuiltTable, list[Issue]]:
    first, table = joined.parts[0], joined.table
    places = [TablePlace(page=part.page, region=part.region) for part in joined.parts]
    readings = [
        [read_cell(cell.text, mark) if cell else None for cell in row] for row in table.rows
    ]
    has_numbers = any(
        value and value.reading is Reading.NUMBER for row in readings for value in row[1:]
    )
    introduces = [has_numbers and row[0] is not None and not any(row[1:]) for row in table.rows]
    columns = [
        _describe(
            column,
            index,
            [row[index] for row, skip in zip(readings, introduces, strict=True) if not skip],
        )
        for index, column in enumerate(table.columns)
    ]
    title, context = _surroundings(first.before, first.after)
    flags = [
        flag
        for flag, applies in {
            TableFlag.HEADER_INFERRED: table.header_inferred,
            TableFlag.NO_HEADER: not table.has_header,
            TableFlag.JOINED: len(joined.parts) > 1,
            TableFlag.READ_BY_MODEL: any(part.read_by_model for part in joined.parts),
        }.items()
        if applies
    ]
    names = " ".join(column.name for column in table.columns)
    built = BuiltTable(
        # Building the same document again gives the same ids, so citations stay valid.
        id=uuid5(document_id, f"table/{first.page}/{first.region.model_dump_json()}"),
        title=title,
        context=context,
        columns=columns,
        places=places,
        row_count=len(table.rows),
        scale=_find_scale(f"{context or ''} {title or ''} {names}"),
        flags=flags,
        values=_values(table, readings, introduces),
    )
    return built, _check(joined, columns, readings, introduces, places)


def _values(
    table: CleanTable, readings: list[list[CellValue | None]], introduces: list[bool]
) -> list[TableValue]:
    values = []
    section: str | None = None
    for r, row in enumerate(table.rows):
        for c, (cell, reading) in enumerate(zip(row, readings[r], strict=True)):
            if cell is None or reading is None:
                continue
            values.append(
                TableValue(
                    row=r,
                    column=c,
                    section=None if introduces[r] else section,
                    text=cell.text,
                    value=reading.value,
                    unit=reading.unit,
                    page=cell.page,
                    region=cell.region,
                )
            )
        if introduces[r] and row[0] is not None:
            section = row[0].text
    return values


def _describe(column: Column, index: int, values: list[CellValue | None]) -> TableColumn:
    filled = [value for value in values if value and value.reading is not Reading.EMPTY]
    is_number = bool(filled) and all(value.reading is Reading.NUMBER for value in filled)
    unit = None
    if is_number:
        units = {value.unit for value in filled}
        # Accounts often print the currency only on the first row and the total.
        if len(units - {None}) == 1 and not (None in units and "%" in units):
            unit = (units - {None}).pop()
    return TableColumn(
        name=column.name or f"Column {index + 1}",
        kind=ColumnKind.NUMBER if is_number else ColumnKind.TEXT,
        unit=unit,
    )


def _check(
    joined: JoinedTable,
    columns: list[TableColumn],
    readings: list[list[CellValue | None]],
    introduces: list[bool],
    places: list[TablePlace],
) -> list[Issue]:
    table = joined.table
    issues = []
    headers = [text for part in joined.parts for text in part.table.values_in_header]
    if headers:
        message = f"A row of values was read as part of the header: {_examples(headers)}."
        issues.append(_issue(IssueKind.VALUES_IN_HEADER, Severity.WARNING, message, places[0]))

    unlabelled = [
        next(cell for cell in row if cell)
        for row in table.rows
        if row[0] is None and sum(cell is not None for cell in row) > 1
    ]
    if 0 < len(unlabelled) * 2 < len(table.rows):
        message = "Some rows have values but no label in the first column, unlike the others."
        place = _cell_place(unlabelled[0], places)
        issues.append(_issue(IssueKind.MISSING_LABEL, Severity.WARNING, message, place))

    crossing = [
        cell
        for row, skip in zip(table.rows, introduces, strict=True)
        if not skip
        for cell in _cells_over_other_columns(row, table.columns)
    ]
    if crossing:
        message = f"Neighbouring cells were probably read as one: {_examples(crossing)}."
        place = _cell_place(crossing[0], places)
        issues.append(_issue(IssueKind.MERGED_CELLS, Severity.WARNING, message, place))

    problems: dict[IssueKind, list[tuple[str, Cell]]] = {}
    for index, column in enumerate(columns):
        found = [
            (row[index], values[index])
            for row, values, skip in zip(table.rows, readings, introduces, strict=True)
            if not skip
        ]
        by_reading: dict[Reading, list[Cell]] = {}
        for cell, value in found:
            if cell and value:
                by_reading.setdefault(value.reading, []).append(cell)
        numbers, words = by_reading.get(Reading.NUMBER, []), by_reading.get(Reading.TEXT, [])
        # The first column usually holds labels, where a few words among codes are normal.
        mixed = words if index > 0 and len(numbers) > len(words) else []
        for kind, cells in (
            (IssueKind.MERGED_CELLS, by_reading.get(Reading.SEVERAL, [])),
            (IssueKind.AMBIGUOUS_NUMBERS, by_reading.get(Reading.AMBIGUOUS, [])),
            (IssueKind.MIXED_COLUMN, mixed),
        ):
            problems.setdefault(kind, []).extend((column.name, cell) for cell in cells)
    for kind, doubtful in problems.items():
        if doubtful:
            names = ", ".join(dict.fromkeys(f'"{name}"' for name, _ in doubtful))
            examples = _examples([cell for _, cell in doubtful])
            message = f"{_PROBLEMS[kind]} in {names}: {examples}."
            place = _cell_place(doubtful[0][1], places)
            issues.append(_issue(kind, Severity.WARNING, message, place))
    return issues


def _cells_over_other_columns(row: list[Cell | None], columns: list[Column]) -> list[Cell]:
    centres = [
        (index, (column.left + column.right) / 2)
        for index, column in enumerate(columns)
        if column.left is not None and column.right is not None
    ]
    return [
        cell
        for own, cell in enumerate(row)
        if cell
        and cell.region
        and not cell.is_wide
        and any(cell.region.left < x < cell.region.right for index, x in centres if index != own)
    ]


def _cell_place(cell: Cell, places: list[TablePlace]) -> TablePlace:
    table = next(place for place in places if place.page == cell.page)
    return TablePlace(page=cell.page, region=cell.region or table.region)


def _examples(items: Sequence[Cell | str]) -> str:
    texts = [item if isinstance(item, str) else item.text for item in items[:_MAX_EXAMPLES]]
    more = f" and {len(items) - _MAX_EXAMPLES} more" if len(items) > _MAX_EXAMPLES else ""
    return ", ".join(f'"{text[:40]}"' for text in texts) + more


def _issue(kind: IssueKind, severity: Severity, message: str, place: TablePlace) -> Issue:
    return Issue(
        kind=kind, severity=severity, message=message, page=place.page, region=place.region
    )


def _place_key(place: TablePlace) -> tuple[int, float, float]:
    return place.page, place.region.top, place.region.left


def _surroundings(
    before: list[ElementContent], after: list[ElementContent]
) -> tuple[str | None, str | None]:
    nearest = before[-1:] + after[:1]
    title = next((e.text for e in nearest if e.kind is ElementKind.CAPTION), None)
    if title is None:
        title = next((e.text for e in reversed(before) if e.kind is ElementKind.HEADING), None)
    words = (ElementKind.TEXT, ElementKind.CAPTION, ElementKind.HEADING)
    texts = [e.text for e in before[-_CONTEXT_ELEMENTS:] if e.kind in words and e.text != title]
    context = " ".join(texts)[-_MAX_CONTEXT_CHARACTERS:]
    return title, context or None


def _find_scale(text: str) -> int | None:
    found = {name.lower() for name in _SCALE.findall(text)}
    return _SCALES[found.pop()] if len(found) == 1 else None


def _table_mark(grid: TableGrid, document_mark: DecimalMark | None) -> DecimalMark | None:
    texts = [cell.text for cell in grid.cells]
    own = find_decimal_mark(texts)
    if own is not None:
        return own
    # Without evidence of its own a table follows the document, unless it contradicts itself.
    conflicting = any(find_decimal_mark([text]) for text in texts)
    return None if conflicting else document_mark


def _document_mark(pages: Sequence[PageElements]) -> DecimalMark | None:
    elements = [element for page in pages for element in page.elements]
    in_tables = [cell.text for e in elements if e.table for cell in e.table.cells]
    in_text = [e.text for e in elements if e.kind is ElementKind.TEXT]
    return find_decimal_mark(in_tables) or find_decimal_mark(in_text)


def _is_sideways(grid: TableGrid, page: PageElements) -> bool:
    boxes = [
        (cell.region.right - cell.region.left, cell.region.bottom - cell.region.top)
        for cell in grid.cells
        if cell.region
        and len(cell.text) >= 4
        and len(cell.text.split()) == 1
        and cell.row_span == 1
    ]
    tall = [1 for width, height in boxes if height * page.height > 2 * width * page.width]
    return len(tall) * 2 > len(boxes)
