"""Charts built in code from a cited query result, so that they show exactly the cited values."""

from dataclasses import dataclass
from typing import Any

from docchat_core.conversations import Chart, QueryResult

from docchat_ai.evidence import CitationError, Evidence, QuerySource
from docchat_ai.schemas import ProposedChart


@dataclass(frozen=True)
class ChartRules:
    schema_url: str
    min_points: int
    max_points: int


def build_chart(
    proposed: ProposedChart, evidence: Evidence, cited: set[str], rules: ChartRules
) -> Chart:
    source = evidence.sources.get(proposed.source)
    if not isinstance(source, QuerySource):
        raise CitationError(f"{proposed.source} is not a query result")
    if proposed.source not in cited:
        raise CitationError(f"no verified claim cites {proposed.source}, so it cannot be drawn")
    result = source.result
    if result.truncated:
        raise CitationError(f"{proposed.source} was cut off, so a chart would leave rows out")
    if len(result.rows) < rules.min_points:
        raise CitationError(f"{proposed.source} has too few rows to compare in a chart")
    if len(result.rows) > rules.max_points:
        raise CitationError(f"{proposed.source} has more rows than a chart can show")
    named = [proposed.x, proposed.y, *([proposed.color] if proposed.color else [])]
    if unknown := [name for name in named if name not in result.columns]:
        raise CitationError(f"{proposed.source} has no column {', '.join(unknown)}")
    if not _numeric(result, proposed.y):
        raise CitationError(f"column {proposed.y} of {proposed.source} does not hold numbers")
    return Chart(title=proposed.title, spec=_spec(proposed, result, rules.schema_url))


def _spec(proposed: ProposedChart, result: QueryResult, schema_url: str) -> dict[str, Any]:
    values = [dict(zip(result.columns, row, strict=True)) for row in result.rows]
    header = {"$schema": schema_url, "title": proposed.title, "data": {"values": values}}
    if proposed.mark == "donut":
        return header | {
            "mark": {"type": "arc", "innerRadius": 60, "tooltip": True},
            "encoding": {
                "theta": {"field": _field(proposed.y), "type": "quantitative", "title": proposed.y},
                "color": {"field": _field(proposed.x), "type": "nominal", "title": proposed.x},
            },
        }
    numeric_x = _numeric(result, proposed.x)
    x_type = (
        "quantitative"
        if numeric_x and proposed.mark == "point"
        else "ordinal"
        if numeric_x
        else "nominal"
    )
    encoding: dict[str, Any] = {
        "x": {"field": _field(proposed.x), "type": x_type, "title": proposed.x},
        "y": {"field": _field(proposed.y), "type": "quantitative", "title": proposed.y},
    }
    if proposed.color:
        encoding["color"] = {
            "field": _field(proposed.color),
            "type": "nominal",
            "title": proposed.color,
        }
        if proposed.mark == "grouped_bar":
            encoding["xOffset"] = {"field": _field(proposed.color), "type": "nominal"}
    mark = "bar" if proposed.mark == "grouped_bar" else proposed.mark
    return header | {"mark": {"type": mark, "tooltip": True}, "encoding": encoding}


def _numeric(result: QueryResult, column: str) -> bool:
    index = result.columns.index(column)
    values = [row[index] for row in result.rows if row[index] is not None]
    return bool(values) and all(
        isinstance(value, int | float) and not isinstance(value, bool) for value in values
    )


def _field(column: str) -> str:
    # Vega-Lite reads dots and brackets in a field name as a path into nested data.
    return "".join(f"\\{character}" if character in ".[]\\" else character for character in column)
