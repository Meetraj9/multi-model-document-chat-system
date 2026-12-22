from collections.abc import Sequence
from dataclasses import dataclass

from docchat_core.conversations import Chart, Citation, Claim

from docchat_ai.charts import ChartRules, build_chart
from docchat_ai.evidence import CitationError, Evidence, QuerySource, Source
from docchat_ai.numbers import KnownNumber, find_numbers, is_supported
from docchat_ai.schemas import Coverage, ProposedAnswer, ProposedClaim

# Constants of a formula, such as "* 100" or "/ 4", need no source.
_LARGEST_CONSTANT = 100
_POWERS_OF_TEN = frozenset(10.0**power for power in range(3, 13))


@dataclass(frozen=True)
class Problem:
    claim: str
    reason: str


@dataclass(frozen=True)
class CheckedAnswer:
    claims: list[Claim]
    problems: list[Problem]
    missing: str | None
    coverage: Coverage
    chart: Chart | None


def check_answer(
    answer: ProposedAnswer, evidence: Evidence, question: str, charts: ChartRules
) -> CheckedAnswer:
    claims: list[Claim] = []
    problems: list[Problem] = []
    cited: set[str] = set()
    for proposed in answer.claims:
        try:
            claims.append(_check_claim(proposed, evidence, question))
        except CitationError as error:
            problems.append(Problem(proposed.text, str(error)))
        else:
            cited.update(citation.source for citation in proposed.citations)
    chart = None
    if answer.chart:
        try:
            chart = build_chart(answer.chart, evidence, cited, charts)
        except CitationError as error:
            problems.append(Problem(f"The chart {answer.chart.title}", str(error)))
    missing = (answer.missing or "").strip() or None
    if missing and _unsupported(missing, list(evidence.sources.values()), question):
        # A figure that no tool returned must not reach the user in this way either.
        problems.append(Problem(missing, 'a number in "missing" is in none of the sources'))
        missing = None
    return CheckedAnswer(claims, problems, missing, answer.coverage, chart)


def _check_claim(proposed: ProposedClaim, evidence: Evidence, question: str) -> Claim:
    if not proposed.citations:
        raise CitationError("it cites no source")
    stated = list(find_numbers(proposed.text))
    sources: list[Source] = []
    citations: list[Citation] = []
    for item in proposed.citations:
        source = evidence.sources.get(item.source)
        if source is None:
            raise CitationError(f"no tool returned the content of a source {item.source}")
        try:
            citations += source.cite(item.quote, stated)
        except CitationError as error:
            raise CitationError(f"{item.source}: {error}") from error
        sources.append(source)
    if numbers := _unsupported(proposed.text, sources, question):
        raise CitationError(f"these numbers are not in the cited sources: {', '.join(numbers)}")
    _check_query_inputs(sources)
    if not citations:
        raise CitationError("it cites only a calculation; cite the sources of its values too")
    typed = [s.result for s in sources if isinstance(s, QuerySource) and not s.tables]
    if typed:
        # Such a calculation has no cells of its own, so it is shown with the values it used.
        citations = [
            item if item.result else item.model_copy(update={"result": typed[-1]})
            for item in citations
        ]
    return Claim(text=proposed.text, citations=citations)


def _unsupported(text: str, sources: Sequence[Source], question: str) -> list[str]:
    known = [number for source in sources for number in source.numbers()]
    # A year or a count that only repeats the question needs no source; an amount does.
    repeated = {number.text for number in find_numbers(question) if number.is_plain_integer}
    return [
        number.text
        for number in find_numbers(text)
        if not (number.is_plain_integer and number.text in repeated)
        and not is_supported(number, known)
    ]


def _check_query_inputs(sources: Sequence[Source]) -> None:
    """Numbers typed into a query must come from a source too, or its result proves nothing."""
    for query in sources:
        if not isinstance(query, QuerySource):
            continue
        inputs = [table for table in query.tables] + [s for s in sources if s is not query]
        known = [number for source in inputs for number in source.numbers()]
        for value in query.parts.numbers:
            if abs(value) <= _LARGEST_CONSTANT and value == int(value):
                continue
            if abs(value) in _POWERS_OF_TEN or _is_known(value, known):
                continue
            raise CitationError(
                f"the query contains {value:g}, which is not in its tables; cite its source too"
            )


def _is_known(value: float, known: Sequence[KnownNumber]) -> bool:
    # A printed 21% is typed as 0.21.
    written = (f"{abs(size):.6f}".rstrip("0").rstrip(".") for size in (value, value * 100))
    return any(is_supported(number, known) for text in written for number in find_numbers(text))
