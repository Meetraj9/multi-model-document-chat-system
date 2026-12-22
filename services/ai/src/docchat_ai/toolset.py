"""The tools as the model sees them: short ids in place of long ones, and compact text."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from docchat_core.chunks import ChunkKind
from docchat_core.documents import DocumentStatus
from docchat_core.embedding import EmbeddingError
from docchat_core.events import AnswerStage, StatusEvent
from docchat_core.index import SearchIndexError
from docchat_core.storage import StorageError
from docchat_core.tables import ColumnKind
from langchain_core.tools import BaseTool, StructuredTool, ToolException

from docchat_ai.evidence import Evidence, QuerySource, TableSource, element_text
from docchat_ai.library import READY, Library, NotFoundError, TableSummary
from docchat_ai.settings import AiSettings
from docchat_ai.sql import QueryError, QueryLimits, quoted, read_parts, run_query

type Notify = Callable[[StatusEvent], Awaitable[None]]


@dataclass
class Toolset:
    """The tools of one question. The user id is fixed here and is not an argument of any tool."""

    user_id: str
    library: Library
    settings: AiSettings
    notify: Notify
    query_slots: asyncio.Semaphore
    evidence: Evidence = field(default_factory=Evidence)

    def tools(self) -> list[BaseTool]:
        functions = (
            self.list_documents,
            self.search_documents,
            self.get_page,
            self.describe_table,
            self.query_tables,
        )
        return [
            StructuredTool.from_function(
                coroutine=function,
                name=function.__name__,
                handle_tool_error=True,
                handle_validation_error=True,
            )
            for function in functions
        ]

    async def list_documents(self) -> str:
        """List the user's documents: id, file name, number of pages, details such as title and
        dates with the page that prints them, and first words."""
        await self._report(AnswerStage.SEARCHING)
        lines = []
        for document in await self.library.list_documents(user_id=self.user_id):
            if document.status in READY:
                source_id = self.evidence.add_document(document)
                details = "; ".join(
                    f"{detail.name}: {detail.value} (page {detail.page})"
                    for detail in document.details
                )
                lines.append(
                    f"[{source_id}] {document.filename}, {document.page_count} pages. "
                    + (f"Details: {details}. " if details else "")
                    + f"Begins: {document.opening}"
                )
            elif document.status is DocumentStatus.FAILED:
                lines.append(f"{document.filename} cannot be used: it could not be read.")
            else:
                lines.append(f"{document.filename} cannot be used yet: it is being processed.")
        return "\n".join(lines) or "The user has no documents."

    async def search_documents(
        self,
        query: str,
        documents: list[str] | None = None,
        kinds: list[ChunkKind] | None = None,
    ) -> str:
        """Find passages by meaning and by exact words. Results are ordered by relevance.

        Args:
            query: One fact to look for, in a few specific words.
            documents: Ids of the documents to search, such as D2. Leave out to search all.
            kinds: Leave out for everything. "table" finds tables by title, headers and row labels;
                their numbers are not shown here, so read them with describe_table or query_tables.
        """
        await self._report(AnswerStage.SEARCHING, query)
        document_ids = None
        if documents is not None:
            document_ids = []
            for source_id in documents:
                document_id = self.evidence.document_id(source_id)
                if document_id is None:
                    raise ToolException(_unknown(source_id, "list_documents"))
                document_ids.append(document_id)
        try:
            found = await self.library.search(
                user_id=self.user_id,
                query=query,
                document_ids=document_ids,
                kinds=kinds,
                limit=self.settings.search_result_limit,
            )
        except (EmbeddingError, SearchIndexError) as error:
            raise SourceUnavailableError from error
        results = []
        for located in found:
            passage = located.passage
            source_id = self.evidence.add_passage(located)
            document = self.evidence.name_document(passage.document_id)
            table = (
                f", table {self.evidence.name_table(passage.table_id)}"
                if (passage.table_id)
                else ""
            )
            path = " > ".join(passage.heading_path)
            results.append(
                f"[{source_id}] {passage.filename} ({document}), page {passage.page}, "
                f"{passage.kind}{table}\n{path}\n{passage.text}"
            )
        return "\n\n".join(results) or "Nothing was found."

    async def get_page(self, document: str, page: int) -> str:
        """Read everything on one page, with its tables as printed.

        Args:
            document: Id of the document, such as D2.
            page: Page number, starting at 1.
        """
        document_id = self.evidence.document_id(document)
        if document_id is None:
            raise ToolException(_unknown(document, "list_documents"))
        await self._report(AnswerStage.READING, f"page {page}")
        try:
            content = await self.library.get_page(
                user_id=self.user_id, document_id=document_id, page=page
            )
        except NotFoundError as error:
            raise ToolException(str(error)) from error
        source_id = self.evidence.add_page(content)
        text = "\n".join(element_text(element) for element in content.elements)
        tables = "\n".join(self._introduce(table) for table in content.tables)
        return f"[{source_id}] {content.filename}, page {page}\n{text}\n\nTables:\n{tables or '-'}"

    async def describe_table(self, table: str) -> str:
        """Show a table's columns as named in SQL, its units and scale, and its first rows.

        Args:
            table: Id of the table, such as T4.
        """
        await self._report(AnswerStage.READING, "table")
        source = await self._table(table)
        content = source.table
        columns = "\n".join(
            f"- {quoted(name)} {'number' if column.kind is ColumnKind.NUMBER else 'text'}"
            f"{f', unit {column.unit}' if column.unit else ''}"
            for name, column in zip(source.column_names, content.columns, strict=True)
        )
        limit = self.settings.sample_rows
        rows: dict[int, list[str]] = {}
        for value in content.values:
            row = rows.setdefault(value.row, [value.section or ""])
            row.append(f"{source.column_names[value.column]}: {value.text}")
        sample = "\n".join(
            f"{number}: " + " | ".join(item for item in row if item)
            for number, row in list(rows.items())[:limit]
        )
        return (
            f"{self._introduce(content)}\nFile: {content.filename}\nColumns:\n"
            f'- "row" number\n- "section" text, the heading above a group of rows\n{columns}\n'
            f"First {min(limit, len(rows))} of {len(rows)} rows, as printed:\n{sample}"
        )

    async def query_tables(self, tables: list[str], sql: str) -> str:
        """Run one read-only SELECT statement (DuckDB) on tables, to read or calculate values.

        Values that are only in text can be typed into the statement, with no table if none is
        needed; the claim must then also cite the sources of those values.

        Each table is available under its id, such as T4, with the columns that describe_table
        lists; put column names in double quotes. T4_cells holds the same table with one row for
        each cell: "row", "section", "column", "text", "value", "unit", "page". Return the inputs
        of a calculation beside its result.

        Args:
            tables: Ids of the tables that the query uses, which can be none.
            sql: The SELECT statement.
        """
        if len(tables) > self.settings.query_max_tables:
            raise ToolException(f"Use at most {self.settings.query_max_tables} tables.")
        await self._report(AnswerStage.CALCULATING)
        sources = {source_id: await self._table(source_id) for source_id in dict.fromkeys(tables)}
        data = {}
        for source_id, source in sources.items():
            data[source_id] = source.as_rows()
            data[f"{source_id}_cells"] = source.as_cells()
        limits = QueryLimits(
            memory=self.settings.query_memory_limit,
            seconds=self.settings.query_timeout_seconds,
            rows=self.settings.query_max_rows,
        )
        try:
            async with self.query_slots:
                result = await asyncio.to_thread(run_query, sql, data, limits)
            parts = await asyncio.to_thread(read_parts, sql)
        except QueryError as error:
            raise ToolException(str(error)) from error
        source_id = self.evidence.add_query(QuerySource(result, parts, list(sources.values())))
        rows = "\n".join(" | ".join(str(value) for value in row) for row in result.rows)
        more = "\nThere are more rows than these." if result.truncated else ""
        return f"[{source_id}]\n{' | '.join(result.columns)}\n{rows or '(no rows)'}{more}"

    def _introduce(self, table: TableSummary) -> str:
        scale = f" Numbers are in units of {table.scale:,}." if table.scale else ""
        warnings = f" Check the values: {', '.join(table.flags)}." if table.flags else ""
        pages = ", ".join(str(page) for page in dict.fromkeys(p.page for p in table.places))
        return (
            f"[{self.evidence.name_table(table.id)}] {table.title or 'Table'}, page {pages}. "
            f"{table.context or ''}{scale}{warnings}"
        )

    async def _table(self, source_id: str) -> TableSource:
        known = self.evidence.sources.get(source_id)
        if isinstance(known, TableSource):
            return known
        table_id = self.evidence.table_id(source_id)
        if table_id is None:
            raise ToolException(_unknown(source_id, "search_documents or get_page"))
        try:
            table = await self.library.get_table(user_id=self.user_id, table_id=table_id)
        except NotFoundError as error:
            raise ToolException(str(error)) from error
        except StorageError as error:
            raise SourceUnavailableError from error
        return self.evidence.add_table(table)

    async def _report(self, stage: AnswerStage, detail: str | None = None) -> None:
        await self.notify(StatusEvent(stage=stage, detail=detail))


class SourceUnavailableError(Exception):
    """A service that the tools need is down, which the model cannot work around."""


def _unknown(source_id: str, tool: str) -> str:
    return f"There is no {source_id} yet. Ids come from {tool}."
