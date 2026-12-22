from pathlib import Path

import pyarrow as pa
import pytest
from docchat_core.sql import QueryError, QueryLimits, read_parts, run_query

LIMITS = QueryLimits(memory="128MB", seconds=1, rows=3)
TABLES = {"T1": pa.table({"row": [1, 2], "label": ["Bolts", "Nuts"], "2024": [40.0, 60.0]})}


def test_a_calculation_returns_its_values() -> None:
    result = run_query(
        'SELECT label, "2024" / sum("2024") OVER () AS share FROM T1', TABLES, LIMITS
    )
    assert result.columns == ["label", "share"]
    assert result.rows == [["Bolts", 0.4], ["Nuts", 0.6]]
    assert not result.truncated


def test_long_results_are_cut_and_marked() -> None:
    result = run_query("SELECT * FROM range(10)", TABLES, LIMITS)
    assert len(result.rows) == 3
    assert result.truncated


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM read_csv('/etc/passwd')",
        "SELECT * FROM read_text('/etc/hosts')",
        "SELECT * FROM '/etc/passwd'",
        "COPY T1 TO 'stolen.csv'",
        "ATTACH 'other.db'",
        "INSTALL httpfs",
        "SET enable_external_access = true",
        "DROP TABLE T1",
        "UPDATE T1 SET label = 'x'",
        "SELECT 1; SELECT 2",
        "PRAGMA database_list",
        "SELECT * FROM T9",
        "SELEC",
        "",
    ],
)
def test_anything_but_one_select_on_the_tables_is_refused(
    sql: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(QueryError):
        run_query(sql, TABLES, LIMITS)
    assert list(tmp_path.iterdir()) == []


def test_a_query_that_never_ends_is_stopped() -> None:
    with pytest.raises(QueryError, match="longer than 1 seconds"):
        run_query("SELECT count(*) FROM range(1000000000000)", TABLES, LIMITS)


def test_a_query_cannot_take_more_memory_than_allowed() -> None:
    with pytest.raises(QueryError, match="Memory"):
        run_query("SELECT list(range) FROM range(100000000)", TABLES, LIMITS)


def test_the_names_and_numbers_of_a_query_are_read() -> None:
    parts = read_parts(
        """SELECT "2024" * 1.5 + 137 - '8'::INT FROM T1 WHERE label ILIKE '%bolt%'"""
    )
    assert parts.columns == {"2024", "label"}
    assert "%bolt%" in parts.texts
    assert set(parts.numbers) == {1.5, 137, 8}
