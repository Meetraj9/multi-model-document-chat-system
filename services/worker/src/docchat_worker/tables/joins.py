import re
from dataclasses import dataclass, replace

from docchat_core.content import ElementContent, ElementKind, Region

from docchat_worker.tables.grids import CleanTable, Column, without_header

_FURNITURE = frozenset({ElementKind.PAGE_HEADER, ElementKind.PAGE_FOOTER})
_TOLERANCE = 0.01


@dataclass(frozen=True)
class PlacedTable:
    page: int
    region: Region
    table: CleanTable
    read_by_model: bool
    # The page's other elements, without running headers and footers.
    before: list[ElementContent]
    after: list[ElementContent]


@dataclass(frozen=True)
class JoinedTable:
    parts: list[PlacedTable]
    table: CleanTable


@dataclass(frozen=True)
class UncertainJoin:
    first: PlacedTable
    second: PlacedTable


def place_table(
    page: int, element: ElementContent, table: CleanTable, elements: list[ElementContent]
) -> PlacedTable:
    others = [other for other in elements if other is not element and other.kind not in _FURNITURE]
    region = element.region
    return PlacedTable(
        page=page,
        region=region,
        table=table,
        read_by_model=element.read_by_model,
        before=[other for other in others if other.region.bottom <= region.top + _TOLERANCE],
        after=[other for other in others if other.region.top >= region.bottom - _TOLERANCE],
    )


def join_tables(tables: list[PlacedTable]) -> tuple[list[JoinedTable], list[UncertainJoin]]:
    joined: list[JoinedTable] = []
    uncertain: list[UncertainJoin] = []
    for placed in tables:
        if joined:
            previous = joined[-1]
            match _compare(previous, placed):
                case CleanTable() as rest:
                    joined[-1] = JoinedTable(
                        parts=[*previous.parts, placed],
                        table=replace(previous.table, rows=previous.table.rows + rest.rows),
                    )
                    continue
                case UncertainJoin() as doubt:
                    uncertain.append(doubt)
        joined.append(JoinedTable(parts=[placed], table=placed.table))
    return joined, uncertain


def _compare(previous: JoinedTable, placed: PlacedTable) -> CleanTable | UncertainJoin | None:
    """Returns the rows that continue the previous table, a doubt, or None if unrelated."""
    last = previous.parts[-1]
    first, second = previous.table, placed.table
    if placed.page != last.page + 1 or last.after or len(first.columns) != len(second.columns):
        return None
    doubt = UncertainJoin(last, placed)
    continues = _is_repeated_title(previous.parts[0].before, placed.before)

    if first.has_header and _names(first) == _names(second):
        return second if continues else doubt
    if not _is_same_layout(last.table.columns, second.columns):
        return None
    if second.has_header and not second.header_inferred:
        return doubt if continues else None
    return without_header(second) if continues else doubt


def _names(table: CleanTable) -> list[str]:
    return [column.name.casefold() for column in table.columns]


def _is_same_layout(first: list[Column], second: list[Column]) -> bool:
    return all(
        a.left is None
        or a.right is None
        or b.left is None
        or b.right is None
        or (a.left < b.right and b.left < a.right)
        for a, b in zip(first, second, strict=True)
    )


def _is_repeated_title(before_first: list[ElementContent], between: list[ElementContent]) -> bool:
    """Only a repeat of the first table's title may stand above a continued part."""
    if not between:
        return True
    titles = {_simplified(element.text) for element in before_first}
    return all(_simplified(element.text) in titles for element in between)


def _simplified(text: str) -> str:
    # "Table 2 (continued)" repeats "Table 2".
    return re.sub(r"\W+", " ", re.sub(r"\([^()]*\)|\[[^\[\]]*\]", " ", text)).strip().casefold()
