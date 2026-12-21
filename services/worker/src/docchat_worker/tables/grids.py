from collections.abc import Callable
from dataclasses import dataclass, field, replace

from docchat_core.content import Region, TableCell, TableGrid

from docchat_worker.tables.numbers import (
    DecimalMark,
    Reading,
    is_leading_symbol,
    is_symbol,
    read_cell,
)

_MAX_INFERRED_HEADER_ROWS = 6
_HEADER_SEPARATOR = " / "


@dataclass(frozen=True)
class Cell:
    text: str
    page: int
    region: Region | None
    # The source says that this cell covers several columns.
    is_wide: bool = False


@dataclass(frozen=True)
class Column:
    # One entry per header row, so that repeated headers can be compared.
    header: tuple[str, ...]
    left: float | None = None
    right: float | None = None

    @property
    def name(self) -> str:
        parts = dict.fromkeys(part for part in self.header if part)
        return _HEADER_SEPARATOR.join(parts)


@dataclass(frozen=True)
class CleanTable:
    columns: list[Column]
    rows: list[list[Cell | None]]
    has_header: bool
    header_inferred: bool = False
    # Parts of the header that look like values, which means a data row was read as a header.
    values_in_header: list[str] = field(default_factory=list)


@dataclass
class _Slot:
    """One position of the grid. Positions covered by the same source cell share its index."""

    source: int | None = None
    text: str = ""
    region: Region | None = None


def clean_table(grid: TableGrid, page: int, mark: DecimalMark | None) -> CleanTable | None:
    """Returns None for a grid used only for layout, which has no rows and columns to query."""
    slots = _expand(grid)
    header_rows, inferred = _find_header(grid, slots, mark)
    header, body = slots[:header_rows], slots[header_rows:]
    columns = _merge_columns(header, body)
    body = [row for row in body if any(row[c].text for group in columns for c in group)]
    if len(columns) < 2 or len(body) + (header_rows > 0) < 2:
        return None

    return CleanTable(
        columns=[
            Column(
                header=tuple(_joined_text(row, group) for row in header),
                left=_edge(slots, group, lambda region: region.left, min),
                right=_edge(slots, group, lambda region: region.right, max),
            )
            for group in columns
        ],
        rows=[[_joined_cell(row, group, page) for group in columns] for row in body],
        has_header=header_rows > 0,
        header_inferred=inferred,
        values_in_header=[
            cell.text
            for cell in grid.cells
            if cell.row < header_rows and _ends_with_value(cell.text, mark)
        ],
    )


def without_header(table: CleanTable) -> CleanTable:
    """The table with its header rows turned back into data."""
    depth = len(table.columns[0].header)
    page = next(cell.page for row in table.rows for cell in row if cell)
    rows: list[list[Cell | None]] = [
        [
            Cell(column.header[r], page, None) if column.header[r] else None
            for column in table.columns
        ]
        for r in range(depth)
    ]
    return replace(
        table,
        columns=[replace(column, header=()) for column in table.columns],
        rows=rows + table.rows,
        has_header=False,
        header_inferred=False,
    )


def _expand(grid: TableGrid) -> list[list[_Slot]]:
    slots = [[_Slot() for _ in range(grid.column_count)] for _ in range(grid.row_count)]
    for index, cell in enumerate(grid.cells):
        text = " ".join(cell.text.split())
        for r in range(cell.row, min(cell.row + cell.row_span, grid.row_count)):
            for c in range(cell.column, min(cell.column + cell.column_span, grid.column_count)):
                slots[r][c] = _Slot(index, text, cell.region)
    return slots


def _find_header(
    grid: TableGrid, slots: list[list[_Slot]], mark: DecimalMark | None
) -> tuple[int, bool]:
    marked = 0
    for row in range(grid.row_count):
        cells = [cell for cell in grid.cells if cell.row == row and cell.text.strip()]
        if cells and (sum(cell.is_column_header for cell in cells) * 2 <= len(cells)):
            break
        if _is_value_row(cells, mark):
            break
        if cells:
            marked = row + 1
    if marked:
        return marked, False
    inferred = _infer_header(slots, mark)
    return inferred, inferred > 0


def _is_value_row(cells: list[TableCell], mark: DecimalMark | None) -> bool:
    """Whether a row marked as a header holds amounts. Plain integers may be years or labels."""
    others = [cell.text for cell in cells if cell.column > 0]
    amounts = [
        text
        for text in others
        if read_cell(text, mark).reading in (Reading.NUMBER, Reading.AMBIGUOUS)
        and not text.strip().isdecimal()
    ]
    return len(amounts) * 2 > len(others)


def _infer_header(slots: list[list[_Slot]], mark: DecimalMark | None) -> int:
    """Leading rows are a header when they only hold words above columns of numbers."""
    first_amounts = {}
    for column in range(len(slots[0]) if slots else 0):
        texts = [row[column].text for row in slots]
        first = next((r for r, text in enumerate(texts) if _is_amount(text, mark)), None)
        if first is not None and _is_mostly_numeric(texts[first:], mark):
            first_amounts[column] = first
    if not first_amounts:
        return 0
    end = min(first_amounts.values())
    named = [
        r for r in range(end) if any(_is_heading(slots[r][c].text, mark) for c in first_amounts)
    ]
    # Rows after the last heading, such as "Weight:", introduce the values below them.
    return named[-1] + 1 if named and len(named) <= _MAX_INFERRED_HEADER_ROWS else 0


def _is_heading(text: str, mark: DecimalMark | None) -> bool:
    return not is_symbol(text) and _read_open(text, mark) is not Reading.EMPTY


def _is_amount(text: str, mark: DecimalMark | None) -> bool:
    is_year_like = text.isdecimal() and len(text) == 4
    # Letters after a number may be a unit, but also a name such as "4n" or "3D".
    ends_in_letter = text[-1:].isalpha()
    readings = (Reading.NUMBER, Reading.AMBIGUOUS)
    return _read_open(text, mark) in readings and not is_year_like and not ends_in_letter


def _is_mostly_numeric(texts: list[str], mark: DecimalMark | None) -> bool:
    readings = [_read_open(text, mark) for text in texts if not is_symbol(text)]
    filled = [reading for reading in readings if reading is not Reading.EMPTY]
    numbers = [r for r in filled if r in (Reading.NUMBER, Reading.AMBIGUOUS)]
    return len(numbers) * 2 > len(filled)


def _read_open(text: str, mark: DecimalMark | None) -> Reading:
    # A closing bracket often sits in a column of its own.
    return read_cell(text.strip("()"), mark).reading


def _merge_columns(header: list[list[_Slot]], body: list[list[_Slot]]) -> list[list[int]]:
    """Groups grid columns that together form one column of the table."""
    count = len((header or body)[0]) if header or body else 0
    filled = [c for c in range(count) if any(row[c].text for row in body)]
    named = [c for c in range(count) if any(row[c].text for row in header)]

    def only_shares_headings(column: int) -> bool:
        sources = [{row[c].source for c in filled} for row in header if row[column].text]
        cells = [row[column].source for row in header if row[column].text]
        return all(cell in shared for cell, shared in zip(cells, sources, strict=True))

    def symbols_only(column: int) -> bool:
        return all(is_symbol(row[column].text) for row in body)

    groups: list[list[int]] = []
    waiting: list[int] = []
    for column in range(count):
        if column not in filled and (column not in named or only_shares_headings(column)):
            continue
        if column in filled and symbols_only(column):
            texts = [row[column].text for row in body if row[column].text]
            if all(is_leading_symbol(text) for text in texts):
                waiting.append(column)
                continue
            if groups and not waiting:
                groups[-1].append(column)
                continue
        group = [*waiting, column]
        waiting = []
        if groups and _is_same_column(header, body, groups[-1], group):
            groups[-1] += group
        else:
            groups.append(group)
    if waiting:
        groups.append(waiting)
    return groups


def _is_same_column(
    header: list[list[_Slot]], body: list[list[_Slot]], first: list[int], second: list[int]
) -> bool:
    def filled(rows: list[list[_Slot]], group: list[int]) -> bool:
        return any(row[c].text and not is_symbol(row[c].text) for row in rows for c in group)

    if not header:
        return False
    # A heading can sit beside its values when the source uses separate columns for spacing.
    if filled(header, first) and not filled(body, first):
        return filled(body, second) and not filled(header, second)
    lowest = header[-1]
    shares_heading = lowest[first[-1]].source is not None and (
        lowest[first[-1]].source == lowest[second[0]].source
    )
    never_both = all(not (filled([row], first) and filled([row], second)) for row in body)
    return shares_heading and never_both


def _parts(row: list[_Slot], group: list[int]) -> list[_Slot]:
    return list({row[c].source: row[c] for c in group if row[c].text}.values())


def _joined_text(row: list[_Slot], group: list[int]) -> str:
    return " ".join(part.text for part in _parts(row, group))


def _joined_cell(row: list[_Slot], group: list[int], page: int) -> Cell | None:
    parts = [part for part in _parts(row, group) if part.source is not None]
    # A cell that spans several columns belongs to the first of them.
    if group[0] > 0:
        parts = [part for part in parts if part.source != row[group[0] - 1].source]
    if not parts:
        return None
    regions = [part.region for part in parts if part.region]
    sources = {part.source for part in parts}
    is_wide = any(slot.source in sources for c, slot in enumerate(row) if c not in group)
    return Cell(" ".join(part.text for part in parts), page, _union(regions), is_wide)


def _union(regions: list[Region]) -> Region | None:
    if not regions:
        return None
    return Region(
        left=min(region.left for region in regions),
        top=min(region.top for region in regions),
        right=max(region.right for region in regions),
        bottom=max(region.bottom for region in regions),
    )


def _edge(
    slots: list[list[_Slot]],
    group: list[int],
    side: Callable[[Region], float],
    choose: Callable[[list[float]], float],
) -> float | None:
    """The column's outer edge, ignoring cells that reach into other columns."""
    edges = []
    for row in slots:
        for column in group:
            slot = row[column]
            spans = [c for c, other in enumerate(row) if other.source == slot.source]
            if slot.text and slot.region and set(spans) <= set(group):
                edges.append(side(slot.region))
    return choose(edges) if edges else None


def _ends_with_value(text: str, mark: DecimalMark | None) -> bool:
    words = text.split()
    if len(words) < 2:
        return False
    last = words[-1]
    has_separator = any(character in last for character in ".,")
    return has_separator and read_cell(last, mark).reading in (Reading.NUMBER, Reading.AMBIGUOUS)
