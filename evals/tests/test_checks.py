import pytest

from evals.answers.checks import CitedPlace, ExpectedValue, Question, check, states

SALES = ExpectedValue(name="sales", value=10_246, unit="USD million", tolerance=0)
SHARE = ExpectedValue(name="share", value=15.8, unit="percent", tolerance=0.05)


@pytest.mark.parametrize(
    ("text", "value", "stated"),
    [
        ("Sales were $10,246 million.", SALES, True),
        ("Sales were $10.246 billion.", SALES, True),
        ("Sales were about $10.2 billion.", SALES, True),
        ("Sales were $10.3 billion.", SALES, False),
        ("Sales were $10,264 million.", SALES, False),
        ("The rate was 15.8%.", SHARE, True),
        ("The rate was 15.84%.", SHARE, True),
        ("The rate was 16%.", SHARE, False),
    ],
)
def test_a_value_counts_in_its_unit_or_written_out(
    text: str, value: ExpectedValue, stated: bool
) -> None:
    assert states(text, value) is stated


def question(answerable: bool) -> Question:
    return Question(
        question="What were sales?",
        kind="lookup",
        document_kind="report",
        held_out=False,
        answerable=answerable,
        evidence=[{"a.pdf": [3], "b.pdf": [7]}, {"a.pdf": [9]}] if answerable else [],
        values=[SALES] if answerable else [],
        facts=[],
    )


def test_every_fact_needs_one_of_its_pages_cited() -> None:
    text = "Sales were $10,246 million."
    both = [CitedPlace(filename="b.pdf", page=7), CitedPlace(filename="a.pdf", page=9)]
    assert check(question(True), "answered", text, both).passed
    one = check(question(True), "partly_answered", text, both[:1])
    assert (one.values, one.evidence, one.refusal) == (True, False, True)


def test_a_refusal_must_match_what_the_documents_hold() -> None:
    assert check(question(False), "refused", "", []).passed
    assert not check(question(False), "partly_answered", "Sales rose.", []).refusal
    assert not check(question(True), "refused", "", []).refusal
    assert not check(question(True), "failed", "", []).refusal


def test_only_unrelated_questions_may_be_declined() -> None:
    unrelated = question(False).model_copy(update={"related": False})
    assert check(unrelated, "declined", "", []).passed
    assert not check(unrelated, "refused", "", []).passed
    assert not check(question(False), "declined", "", []).passed
    assert not check(question(True), "declined", "", []).passed
