import math
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import groupby
from uuid import UUID

from docchat_core.chunks import ChunkKind, embedded_text
from docchat_core.content import ElementContent, ElementKind, Region
from docchat_core.tables import ColumnKind, TableColumn, TablePlace, TableValue

_FURNITURE = frozenset({ElementKind.PAGE_HEADER, ElementKind.PAGE_FOOTER})
_SENTENCE = re.compile(r".+?(?:[.!?]+\s+|[\u3002\uff01\uff1f]+|\n+|$)", re.DOTALL)


@dataclass(frozen=True)
class PageContent:
    number: int
    elements: list[ElementContent]


@dataclass(frozen=True)
class TableContent:
    id: UUID
    title: str | None
    context: str | None
    columns: list[TableColumn]
    places: list[TablePlace]
    values: list[TableValue]


@dataclass(frozen=True)
class Group:
    """Passages that may share a chunk. A chunk never crosses a page."""

    kind: ChunkKind
    page: int
    table_id: UUID | None = None
    # Repeated at the start of every chunk of the group.
    header: str = ""


@dataclass(frozen=True)
class Passage:
    """The smallest unit of text that is kept whole when it fits."""

    group: Group
    text: str
    region: Region
    heading_path: tuple[str, ...] = ()
    is_heading: bool = False


@dataclass
class Draft:
    group: Group
    heading_path: tuple[str, ...]
    header: str
    tokens: int
    texts: list[str] = field(default_factory=list)
    regions: list[Region] = field(default_factory=list)

    @property
    def text(self) -> str:
        return (self.header + "".join(self.texts)).strip()


def split_document(
    pages: Sequence[PageContent], tables: Sequence[TableContent], *, tables_pending: bool = False
) -> list[Passage]:
    """With tables pending, a table's place only ends the text around it, as its passages will."""
    passages: list[Passage] = []
    headings: dict[int, str] = {}
    parts = {
        (place.page, place.region.model_dump_json()): (table, place)
        for table in tables
        for place in table.places
    }
    for page in pages:
        body = Group(ChunkKind.TEXT, page.number)
        elements = [element for element in page.elements if element.kind not in _FURNITURE]
        captions = _figure_captions(elements)
        for index, element in enumerate(elements):
            path = tuple(headings[level] for level in sorted(headings))
            text = (element.note + element.text).strip()
            part = parts.get((page.number, element.region.model_dump_json()))
            if element.kind is ElementKind.TABLE and part:
                passages += _table_passages(*part, path)
            elif element.kind is ElementKind.TABLE and tables_pending and element.table:
                passages.append(Passage(Group(ChunkKind.TABLE, page.number), "", element.region))
            elif element.kind is ElementKind.TABLE and element.table:
                cells = " ".join(cell.text.strip() for cell in element.table.cells)
                passages += _sentences(body, cells, element.region, path)
            elif element.kind is ElementKind.FIGURE:
                caption = elements[captions[index]].text.strip() if index in captions else ""
                figure = Group(ChunkKind.FIGURE, page.number, header=f"{caption}\n")
                if caption or text:
                    passages.append(Passage(figure, text, element.region, path))
            elif index in captions.values() or not text:
                continue
            elif element.kind is ElementKind.HEADING:
                level = element.heading_level or 1
                headings = {key: value for key, value in headings.items() if key < level}
                headings[level] = text
                path = tuple(headings[key] for key in sorted(headings))
                passages.append(Passage(body, f"{text}\n", element.region, path[:-1], True))
            else:
                passages += _sentences(body, text, element.region, path)
    return passages


def texts_to_count(passages: Sequence[Passage]) -> list[str]:
    """Every distinct text whose length `pack` needs to know."""
    texts = {
        text: None
        for passage in passages
        for text in (passage.text, passage.group.header, embedded_text(passage.heading_path, ""))
        if text
    }
    return list(texts)


def pack(
    passages: Sequence[Passage], tokens: Mapping[str, int], *, max_tokens: int, min_tokens: int
) -> list[Draft]:
    """Fills chunks up to the limit, starting a new one at a heading once it is large enough."""
    drafts: list[Draft] = []
    for original in passages:
        header, header_tokens = _shortened(original.group.header, tokens, max_tokens // 2)
        path_tokens = tokens.get(embedded_text(original.heading_path, ""), 0)
        overhead = min(header_tokens + path_tokens, max_tokens // 2)
        for passage, size in _pieces(original, tokens.get(original.text, 0), max_tokens - overhead):
            draft = drafts[-1] if drafts else None
            if (
                draft is None
                or draft.group != passage.group
                or draft.tokens + size > max_tokens
                or (passage.is_heading and draft.tokens >= min_tokens)
            ):
                draft = Draft(passage.group, passage.heading_path, header, overhead)
                drafts.append(draft)
            draft.texts.append(passage.text)
            draft.tokens += size
            if passage.region not in draft.regions:
                draft.regions.append(passage.region)
    return [draft for draft in drafts if draft.text]


def _pieces(passage: Passage, size: int, limit: int) -> Iterator[tuple[Passage, int]]:
    parts = max(1, math.ceil(size / limit))
    # A single sentence or row above the limit is unusual, so an even cut is good enough.
    length = max(1, math.ceil(len(passage.text) / parts))
    for start in range(0, max(1, len(passage.text)), length):
        text = passage.text[start : start + length]
        yield replace(passage, text=text), math.ceil(size / parts)


def _shortened(text: str, tokens: Mapping[str, int], limit: int) -> tuple[str, int]:
    size = tokens.get(text, 0)
    if size <= limit:
        return text, size
    return f"{text[: len(text) * limit // size]}…\n", limit


def _figure_captions(elements: Sequence[ElementContent]) -> dict[int, int]:
    """The caption next to each figure, below it if there is one on both sides."""
    captions: dict[int, int] = {}
    for index, element in enumerate(elements):
        if element.kind is not ElementKind.FIGURE:
            continue
        for near in (index + 1, index - 1):
            if (
                0 <= near < len(elements)
                and elements[near].kind is ElementKind.CAPTION
                and near not in captions.values()
            ):
                captions[index] = near
                break
    return captions


def _sentences(group: Group, text: str, region: Region, path: tuple[str, ...]) -> Iterator[Passage]:
    sentences = _SENTENCE.findall(text.strip())
    for number, sentence in enumerate(sentences, start=1):
        end = "\n" if number == len(sentences) else ""
        yield Passage(group, sentence + end, region, path)


def _table_passages(
    table: TableContent, place: TablePlace, path: tuple[str, ...]
) -> Iterator[Passage]:
    """Describes a table by what its rows and columns are called, so that it can be found.

    Numbers are left out: they are queried from the stored table, not searched for.
    """
    columns = "; ".join(
        f"{column.name} ({column.unit})" if column.unit else column.name for column in table.columns
    )
    lines = [table.title, table.context, columns]
    header = "\n".join(line for line in lines if line) + "\n"
    group = Group(ChunkKind.TABLE, place.page, table.id, header)
    worded = {
        index
        for index, column in enumerate(table.columns)
        if index == 0 or column.kind is ColumnKind.TEXT
    }
    if not any(value.page == place.page and value.column in worded for value in table.values):
        yield Passage(group, "", place.region, path)
    section = None
    values = [value for value in table.values if value.page == place.page]
    for _, row in groupby(values, key=lambda value: value.row):
        cells = [value for value in row if value.column in worded]
        if not cells:
            continue
        if cells[0].section != section:
            section = cells[0].section
            if section:
                yield Passage(group, f"{section}\n", place.region, path)
        line = " | ".join(" ".join(cell.text.split()) for cell in cells)
        yield Passage(group, f"{line}\n", place.region, path)
