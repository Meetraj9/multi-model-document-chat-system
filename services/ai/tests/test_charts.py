import pytest
from docchat_ai.charts import ChartRules, build_chart
from docchat_ai.evidence import CitationError, Evidence, QuerySource
from docchat_ai.schemas import ProposedChart
from docchat_core.sql import QueryLimits, read_parts, run_query

RULES = ChartRules("https://example.org/vega-lite.json", min_points=2, max_points=3)
SQL = "SELECT * FROM (VALUES (2023, 'a.b', 420.0), (2024, 'a.b', 525.0)) AS t(year, metal, tonnes)"


def query(evidence: Evidence, sql: str = SQL) -> str:
    result = run_query(sql, {}, QueryLimits("64MB", 5, 10))
    return evidence.add_query(QuerySource(result, read_parts(sql), []))


def chart(source: str, **changes: object) -> ProposedChart:
    fields: dict[str, object] = {
        "source": source,
        "mark": "line",
        "x": "year",
        "y": "tonnes",
        "color": "metal",
        "title": "Output",
    }
    return ProposedChart.model_validate(fields | changes)


def test_a_cited_query_result_is_drawn_with_exactly_its_values() -> None:
    evidence = Evidence()
    source = query(evidence)
    drawn = build_chart(chart(source), evidence, {source}, RULES)
    spec = drawn.spec
    assert spec["$schema"] == RULES.schema_url
    assert spec["data"]["values"] == [
        {"year": 2023, "metal": "a.b", "tonnes": 420.0},
        {"year": 2024, "metal": "a.b", "tonnes": 525.0},
    ]
    assert spec["encoding"]["x"] == {"field": "year", "type": "ordinal", "title": "year"}
    assert spec["encoding"]["y"]["type"] == "quantitative"


def test_a_field_name_with_a_dot_is_not_read_as_a_path() -> None:
    evidence = Evidence()
    sql = "SELECT * FROM (VALUES ('Steel', 1.0), ('Iron', 2.0)) AS t(\"metal.name\", tonnes)"
    source = query(evidence, sql)
    drawn = build_chart(
        chart(source, x="metal.name", color=None, mark="bar"), evidence, {source}, RULES
    )
    assert drawn.spec["encoding"]["x"]["field"] == "metal\\.name"


@pytest.mark.parametrize(
    ("changes", "cited", "reason"),
    [
        ({}, False, "no verified claim cites"),
        ({"y": "metal"}, True, "does not hold numbers"),
        ({"x": "month"}, True, "no column month"),
    ],
)
def test_a_chart_that_could_show_unverified_data_is_refused(
    changes: dict[str, object], cited: bool, reason: str
) -> None:
    evidence = Evidence()
    source = query(evidence)
    with pytest.raises(CitationError, match=reason):
        build_chart(chart(source, **changes), evidence, {source} if cited else set(), RULES)


def test_only_a_query_result_can_be_drawn() -> None:
    with pytest.raises(CitationError, match="not a query result"):
        build_chart(chart("S1"), Evidence(), {"S1"}, RULES)


def test_a_donut_draws_each_item_as_a_slice() -> None:
    evidence = Evidence()
    source = query(evidence)
    drawn = build_chart(chart(source, mark="donut", x="year"), evidence, {source}, RULES)
    assert drawn.spec["mark"]["type"] == "arc"
    assert drawn.spec["encoding"]["theta"]["field"] == "tonnes"
    assert drawn.spec["encoding"]["color"]["field"] == "year"


def test_a_grouped_bar_places_series_side_by_side() -> None:
    evidence = Evidence()
    source = query(evidence)
    drawn = build_chart(chart(source, mark="grouped_bar"), evidence, {source}, RULES)
    assert drawn.spec["mark"]["type"] == "bar"
    assert drawn.spec["encoding"]["xOffset"]["field"] == "metal"


def test_a_single_row_is_not_charted() -> None:
    evidence = Evidence()
    source = query(evidence, "SELECT 2025 AS year, 1.0 AS tonnes")
    with pytest.raises(CitationError, match="too few rows"):
        build_chart(chart(source, color=None), evidence, {source}, RULES)


def test_too_many_rows_are_refused() -> None:
    evidence = Evidence()
    source = query(evidence, "SELECT range AS year, range * 1.0 AS tonnes FROM range(4)")
    with pytest.raises(CitationError, match="more rows"):
        build_chart(chart(source, color=None), evidence, {source}, RULES)
