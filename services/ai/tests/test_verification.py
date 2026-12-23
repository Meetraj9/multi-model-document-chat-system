from uuid import UUID, uuid4

import pytest
from docchat_ai.charts import ChartRules
from docchat_ai.evidence import Evidence, QuerySource, TableSource
from docchat_ai.schemas import ProposedAnswer, ProposedCitation, ProposedClaim
from docchat_ai.verification import CheckedAnswer, check_answer
from docchat_core.chunks import ChunkKind
from docchat_core.content import ElementContent, ElementKind, Region, TableCell, TableGrid
from docchat_core.conversations import SourceKind
from docchat_core.documents import DocumentStatus
from docchat_core.library import (
    DetailSummary,
    DocumentSummary,
    LocatedPassage,
    PageContent,
    TableContent,
    table_rows,
)
from docchat_core.search import FoundPassage
from docchat_core.sql import QueryLimits, read_parts, run_query
from docchat_core.tables import ColumnKind, TableColumn, TablePlace, TableValue

DOCUMENT = uuid4()
QUESTION = "How did output change between 2023 and 2024?"
RULES = ChartRules("https://example.org/vega-lite.json", min_points=2, max_points=50)


def region(top: float) -> Region:
    return Region(left=0, top=top, right=1, bottom=top + 0.1)


def passage(*texts: str) -> LocatedPassage:
    elements = [
        ElementContent(kind=ElementKind.TEXT, text=text, region=region(0.1 + number / 10))
        for number, text in enumerate(texts)
    ]
    found = FoundPassage(
        chunk_id=uuid4(),
        document_id=DOCUMENT,
        filename="report.pdf",
        page=4,
        kind=ChunkKind.TEXT,
        heading_path=["Output"],
        text="\n".join(texts),
        regions=[element.region for element in elements],
        table_id=None,
        score=1,
    )
    return LocatedPassage(passage=found, elements=elements)


def table(scale: int | None = 1000, table_id: UUID | None = None) -> TableContent:
    rows = [("Steel", 420.0, 525.0), ("Copper", 80.0, 60.0)]
    return TableContent(
        id=table_id or uuid4(),
        document_id=DOCUMENT,
        filename="report.pdf",
        title="Output in tonnes",
        context=None,
        columns=[
            TableColumn(name="Metal", kind=ColumnKind.TEXT),
            TableColumn(name="2023", kind=ColumnKind.NUMBER),
            TableColumn(name="2024", kind=ColumnKind.NUMBER),
        ],
        places=[TablePlace(page=5, region=region(0.5))],
        row_count=2,
        scale=scale,
        flags=[],
        values=[
            TableValue(
                row=row,
                column=column,
                section=None,
                text=str(value),
                value=value if isinstance(value, float) else None,
                unit=None,
                page=5,
                region=region(0.5 + row / 10),
            )
            for row, cells in enumerate(rows)
            for column, value in enumerate(cells)
        ],
    )


def check(evidence: Evidence, text: str, *cited: tuple[str, str | None]) -> CheckedAnswer:
    citations = [ProposedCitation(source=source, quote=quote) for source, quote in cited]
    claims = [ProposedClaim(text=text, citations=citations)]
    return check_answer(
        ProposedAnswer(claims=claims, missing=None, coverage="all", chart=None),
        evidence,
        QUESTION,
        RULES,
    )


def query(evidence: Evidence, sql: str) -> str:
    source = TableSource(table())
    result = run_query(sql, {"T1": table_rows(source.table)}, QueryLimits("64MB", 5, 10))
    return evidence.add_query(QuerySource(result, read_parts(sql), [source]))


def test_a_quoted_passage_proves_a_claim() -> None:
    evidence = Evidence()
    source = evidence.add_passage(passage("Output rose by 19 percent,\nmainly because of steel."))
    checked = check(evidence, "Output rose 19% in 2024.", (source, "rose by 19 percent, mainly"))
    assert not checked.problems
    (citation,) = checked.claims[0].citations
    assert (citation.filename, citation.places[0].page) == ("report.pdf", 4)


def test_only_the_quoted_part_of_a_passage_is_cited() -> None:
    evidence = Evidence()
    source = evidence.add_passage(passage("Output rose.", "Prices fell.", "Costs were flat."))
    for quote, tops in (("Prices fell", [0.2]), ("Output rose. Prices fell.", [0.1, 0.2])):
        (claim,) = check(evidence, "Prices fell.", (source, quote)).claims
        assert [place.region.top for place in claim.citations[0].places] == pytest.approx(tops)


@pytest.mark.parametrize(
    ("text", "source", "quote", "reason"),
    [
        ("Output rose 91%.", "S1", "Output rose by 19 percent", "91"),
        ("Output rose 19%.", "S1", "Output fell by 19 percent", "not in this source"),
        ("Output rose 19%.", "S1", None, "needs an exact quote"),
        ("Output rose 19%.", "S7", "Output rose by 19 percent", "S7"),
    ],
)
def test_an_altered_number_quote_or_source_is_caught(
    text: str, source: str, quote: str | None, reason: str
) -> None:
    evidence = Evidence()
    evidence.add_passage(passage("Output rose by 19 percent."))
    checked = check(evidence, text, (source, quote))
    assert checked.claims == []
    assert reason in checked.problems[0].reason


def test_a_claim_without_a_source_is_caught() -> None:
    assert check(Evidence(), "Output rose.").problems[0].reason == "it cites no source"


def test_a_table_is_cited_at_the_cells_that_hold_the_numbers() -> None:
    evidence = Evidence()
    evidence.add_table(table())
    checked = check(evidence, "Steel output was 525 thousand tonnes in 2024.", ("T1", None))
    (citation,) = checked.claims[0].citations
    assert [place.region.top for place in citation.places] == [pytest.approx(0.5)]
    assert check(evidence, "Steel output was 525 million tonnes.", ("T1", None)).problems


def test_a_table_that_was_only_mentioned_cannot_be_cited() -> None:
    evidence = Evidence()
    source = evidence.name_table(uuid4())
    assert check(evidence, "Output rose.", (source, None)).problems


def test_a_calculation_is_cited_at_the_cells_it_used() -> None:
    evidence = Evidence()
    source = query(
        evidence,
        """SELECT ("2024" / "2023" - 1) * 100 AS change FROM T1 WHERE "Metal" ILIKE '%copper%'""",
    )
    checked = check(evidence, "Copper output fell by 25%.", (source, None))
    (citation,) = checked.claims[0].citations
    assert citation.result is not None
    assert citation.result.rows == [[-25.0]]
    assert [place.region.top for place in citation.places] == [pytest.approx(0.6)] * 3


def test_a_number_typed_into_a_query_needs_a_source() -> None:
    evidence = Evidence()
    source = query(evidence, """SELECT sum("2024") - 137 AS rest FROM T1""")
    checked = check(evidence, "Without exports, 448 thousand tonnes remain.", (source, None))
    assert "137" in checked.problems[0].reason
    exports = evidence.add_passage(passage("Exports were 137 thousand tonnes."))
    checked = check(
        evidence,
        "Without exports, 448 thousand tonnes remain.",
        (source, None),
        (exports, "Exports were 137 thousand tonnes"),
    )
    assert not checked.problems


def test_values_from_text_can_be_calculated_with_if_they_are_cited() -> None:
    evidence = Evidence()
    sql = "SELECT 5200 - 4100"
    limits = QueryLimits("64MB", 5, 10)
    source = evidence.add_query(QuerySource(run_query(sql, {}, limits), read_parts(sql), []))
    old, new = (evidence.add_passage(passage(f"{n} people work here.")) for n in ("4,100", "5,200"))
    claim = "There are 1,100 more people."

    checked = check(evidence, claim, (source, None), (old, "4,100"), (new, "5,200"))
    (proven,) = checked.claims
    assert [item.result and item.result.rows for item in proven.citations] == [[[1100]], [[1100]]]
    for sources in ([(source, None)], [(source, None), (new, "5,200")]):
        assert not check(evidence, claim, *sources).claims


def test_the_pages_that_tools_returned_are_known() -> None:
    evidence = Evidence()
    evidence.add_passage(passage("Output rose."))
    evidence.add_table(table())
    assert evidence.pages_seen() == [("report.pdf", 4), ("report.pdf", 5)]


def test_a_page_is_cited_at_the_element_that_holds_the_quote() -> None:
    elements = [
        ElementContent(kind=ElementKind.TEXT, text=text, region=region(top))
        for text, top in (("The plant opened in 1998.", 0.1), ("It employs 240 people.", 0.3))
    ]
    evidence = Evidence()
    source = evidence.add_page(
        PageContent(
            document_id=DOCUMENT, filename="report.pdf", page=2, elements=elements, tables=[]
        )
    )
    checked = check(evidence, "The plant employs 240 people.", (source, "employs 240 people"))
    assert [place.region.top for place in checked.claims[0].citations[0].places] == [0.3]


def test_an_amount_from_the_question_still_needs_a_source() -> None:
    evidence = Evidence()
    source = evidence.add_passage(passage("Output rose."))
    answer = ProposedAnswer(
        claims=[
            ProposedClaim(
                text="Output rose 40%.",
                citations=[ProposedCitation(source=source, quote="Output rose")],
            )
        ],
        missing=None,
        coverage="all",
        chart=None,
    )
    assert check_answer(answer, evidence, "Did output rise 40%?", RULES).problems


def test_a_number_that_nobody_returned_is_not_shown_as_missing() -> None:
    answer = ProposedAnswer(
        claims=[],
        missing="Output in 2024, which was probably 900 tonnes.",
        coverage="none",
        chart=None,
    )
    checked = check_answer(answer, Evidence(), QUESTION, RULES)
    assert checked.missing is None
    assert checked.problems


def test_repeated_column_names_stay_usable() -> None:
    content = table()
    content.columns[2].name = "2023"
    assert TableSource(content).column_names == ["Metal", "2023", "2023 (2)"]


def grid_page(table_id: UUID) -> PageContent:
    rows = [
        ("", "Smokers %", "Others %"),
        ("Want excitement", "70", "64"),
        ("Want calm", "64", "70"),
    ]
    cells = [
        TableCell(
            row=row,
            column=column,
            row_span=1,
            column_span=1,
            text=text,
            is_column_header=row == 0,
            is_row_header=column == 0 and row > 0,
            region=Region(left=column / 3, top=row / 10, right=(column + 1) / 3, bottom=0.1),
        )
        for row, texts in enumerate(rows)
        for column, text in enumerate(texts)
    ]
    element = ElementContent(
        kind=ElementKind.TABLE,
        text="",
        region=region(0.5),
        table=TableGrid(row_count=3, column_count=3, cells=cells),
    )
    summary = table(table_id=table_id)
    return PageContent(
        document_id=DOCUMENT,
        filename="report.pdf",
        page=5,
        elements=[element],
        tables=[summary],
    )


def test_a_quote_from_a_table_is_cited_as_the_cells_of_its_numbers() -> None:
    evidence, table_id = Evidence(), uuid4()
    source = evidence.add_page(grid_page(table_id))
    checked = check(
        evidence, "64% of others want excitement.", (source, "Want excitement | 70 | 64")
    )
    (citation,) = checked.claims[0].citations
    assert citation.kind is SourceKind.TABLE
    assert citation.table_id == table_id
    # Only the cell in the quoted row, so the reader sees that 64 is in the column of others.
    assert [place.region.left for place in citation.places] == [2 / 3]


def test_a_number_from_the_opening_or_details_of_a_document_needs_its_page() -> None:
    evidence = Evidence()
    source = evidence.add_document(
        DocumentSummary(
            id=DOCUMENT,
            filename="report.pdf",
            status=DocumentStatus.COMPLETED,
            page_count=12,
            opening="Demand was 323 units.",
            details=[DetailSummary(name="period", value="2025", page=1)],
        )
    )
    assert check(evidence, "Demand was 323 units.", (source, None)).problems
    assert check(evidence, "The report covers 2025.", (source, None)).problems
    assert not check(evidence, "The report has 12 pages.", (source, None)).problems


def test_parts_of_a_quote_joined_by_an_ellipsis_must_each_be_in_the_source() -> None:
    evidence = Evidence()
    source = evidence.add_passage(passage("Output rose by 19 percent.", "Steel led the rise."))
    joined = "Output rose by 19 percent … Steel led"
    checked = check(evidence, "Output rose 19%, led by steel.", (source, joined))
    assert not checked.problems
    assert len(checked.claims[0].citations[0].places) == 2
    assert check(evidence, "Output rose 19%.", (source, "Output rose ... copper led")).problems
