import contextlib
import json
import threading
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import duckdb
import pyarrow as pa

from docchat_core.conversations import QueryResult


class QueryError(Exception):
    """The query cannot run. The message is written for the model, which can correct it."""


@dataclass(frozen=True)
class QueryLimits:
    memory: str
    seconds: float
    rows: int


@dataclass(frozen=True)
class QueryParts:
    columns: frozenset[str]
    texts: tuple[str, ...]
    numbers: tuple[float, ...]


def run_query(sql: str, tables: Mapping[str, pa.Table], limits: QueryLimits) -> QueryResult:
    """Runs one SELECT on the given tables only, without access to files or the network."""
    connection = duckdb.connect(":memory:", config={"memory_limit": limits.memory, "threads": 1})
    try:
        for name, table in tables.items():
            connection.register("loading", table)
            connection.execute(f"CREATE TABLE {quoted(name)} AS SELECT * FROM loading")  # noqa: S608
            connection.unregister("loading")
        # The order matters: nothing can be opened or changed once the user's query runs.
        connection.execute("SET enable_external_access = false")
        connection.execute("SET lock_configuration = true")
        statements = duckdb.extract_statements(sql)
        if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
            raise QueryError("Send exactly one SELECT statement.")
        timer = threading.Timer(limits.seconds, connection.interrupt)
        timer.start()
        try:
            cursor = connection.execute(statements[0])
            rows = cursor.fetchmany(limits.rows + 1)
        finally:
            timer.cancel()
        return QueryResult(
            sql=sql,
            columns=[column[0] for column in cursor.description or []],
            rows=[[_plain(value) for value in row] for row in rows[: limits.rows]],
            truncated=len(rows) > limits.rows,
        )
    except duckdb.InterruptException as error:
        raise QueryError(f"The query took longer than {limits.seconds:g} seconds.") from error
    except duckdb.Error as error:
        raise QueryError(str(error)) from error
    finally:
        connection.close()


def read_parts(sql: str) -> QueryParts:
    """The columns, texts and numbers that a query names."""
    with duckdb.connect(":memory:") as connection:
        row = connection.execute("SELECT json_serialize_sql(?::VARCHAR)", [sql]).fetchone()
    nodes = list(_nodes(json.loads(row[0]))) if row else []
    literals = [node["literal"] for node in nodes if isinstance(node.get("literal"), dict)]
    return QueryParts(
        columns=frozenset(
            node["column_names"][-1] for node in nodes if node.get("type") == "COLUMN_REF"
        ),
        texts=tuple(item["text"] for item in literals if item.get("kind") == "STRING"),
        numbers=tuple(number for item in literals for number in _typed_number(item)),
    )


def _typed_number(literal: dict[str, str]) -> Iterator[float]:
    kind, text = literal.get("kind"), literal["text"]
    if kind == "HEX":
        yield float(int(text, 16))
    elif kind in ("INTEGER", "NUMERIC", "STRING"):
        # A text can be cast to a number, so it counts as one if it reads like one.
        with contextlib.suppress(ValueError):
            yield float(text)


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _nodes(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _nodes(item)
    elif isinstance(value, Sequence) and not isinstance(value, str):
        for item in value:
            yield from _nodes(item)


def _plain(value: Any) -> str | float | int | bool | None:
    if isinstance(value, Decimal):
        return float(value)
    return value if isinstance(value, str | float | int | bool | None) else str(value)
