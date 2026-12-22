"""Checks that need no judgement: values, cited pages and refusals."""

from collections.abc import Iterable

from docchat_ai.numbers import find_numbers, scales_in
from pydantic import BaseModel, Field

ANSWERED = {"answered", "partly_answered"}


class ExpectedValue(BaseModel):
    name: str
    value: float
    # The unit as the documents give it. A scale word in it, such as "million", applies to value.
    unit: str
    tolerance: float = Field(ge=0)


class Question(BaseModel):
    question: str
    # Asked first in the same conversation; only the answer to the last question is checked.
    earlier: list[str] = []
    kind: str
    document_kind: str
    held_out: bool
    # False for a question that has nothing to do with the documents, which must be declined.
    related: bool = True
    answerable: bool
    # One entry per fact that is needed: every file that states it, with the pages.
    evidence: list[dict[str, list[int]]]
    values: list[ExpectedValue]
    facts: list[str]


class CitedPlace(BaseModel):
    filename: str
    page: int


class Checks(BaseModel):
    values: bool
    evidence: bool
    refusal: bool

    @property
    def passed(self) -> bool:
        return self.values and self.evidence and self.refusal


def states(text: str, expected: ExpectedValue) -> bool:
    """Whether the text gives the value, in its own unit or written out with a scale word."""
    scale = max(scales_in(expected.unit), default=1.0)
    target = abs(expected.value)
    for number in find_numbers(text):
        for reading, decimals in number.readings:
            if number.factor == 1:
                if abs(reading - target) <= expected.tolerance + 1e-9:
                    return True
                continue
            # "$10.2 billion" may shorten 10,246 million: the printed digits set the precision.
            allowed = max(expected.tolerance * scale, 0.5 * 10**-decimals * number.factor)
            if abs(reading * number.factor - target * scale) <= allowed + 1e-6:
                return True
    return False


def check(question: Question, status: str, text: str, cited: Iterable[CitedPlace]) -> Checks:
    places = {(place.filename, place.page) for place in cited}
    answered = status in ANSWERED
    return Checks(
        values=all(states(text, expected) for expected in question.values),
        evidence=not question.answerable
        or all(
            any((file, page) in places for file, pages in group.items() for page in pages)
            for group in question.evidence
        ),
        refusal=status == "declined"
        if not question.related
        else answered
        if question.answerable
        else status == "refused",
    )
