import math
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

_NUMBER = re.compile(r"\d(?:[\d.,'’]*\d)?")  # noqa: RUF001
_MAGNITUDE = re.compile(r"\s*-?\s*(thousand|million|billion|trillion|bn|mn|m|k)\b", re.IGNORECASE)
_FACTORS = {
    "thousand": 1e3,
    "k": 1e3,
    "million": 1e6,
    "mn": 1e6,
    "m": 1e6,
    "billion": 1e9,
    "bn": 1e9,
    "trillion": 1e12,
}
_PERCENT = re.compile(r"\s*-?\s*(%|per\s?cent|percentage points?)", re.IGNORECASE)


_SINGLE = frozenset({1.0})
_SCALE_WORD = re.compile(r"\b(thousand|million|billion|trillion)s?\b", re.IGNORECASE)


@dataclass(frozen=True)
class PrintedNumber:
    """A number as it is written. The sign is left out: "fell by 3" states the value -3."""

    text: str
    # A separator can mark thousands or decimals, so there may be two readings.
    readings: tuple[tuple[float, int], ...]
    factor: float
    is_percent: bool

    @property
    def is_plain_integer(self) -> bool:
        return self.text.isdigit() and self.factor == 1 and not self.is_percent


@dataclass(frozen=True)
class KnownNumber:
    value: float
    # What the source may count in, such as 1,000,000 for a table in millions. A source that gives
    # its numbers without saying so has None, and then only the digits can be compared.
    scales: frozenset[float] | None = _SINGLE


def find_numbers(text: str) -> Iterator[PrintedNumber]:
    for match in _NUMBER.finditer(text):
        rest = text[match.end() :]
        magnitude = _MAGNITUDE.match(rest)
        percent = _PERCENT.match(rest)
        yield PrintedNumber(
            text=match.group(),
            readings=tuple(_readings(match.group())),
            factor=_FACTORS[magnitude.group(1).lower()] if magnitude else 1,
            is_percent=percent is not None,
        )


def numbers_in(text: str) -> Iterator[KnownNumber]:
    for number in find_numbers(text):
        for value, _ in number.readings:
            yield KnownNumber(value, frozenset({number.factor}))


def scales_in(text: str) -> frozenset[float]:
    return frozenset(_FACTORS[match.group(1).lower()] for match in _SCALE_WORD.finditer(text))


def is_supported(number: PrintedNumber, known: Iterable[KnownNumber]) -> bool:
    """True if a known number, rounded to the digits that are written, gives this number."""
    return any(_matches(number, candidate) for candidate in known)


def _matches(number: PrintedNumber, candidate: KnownNumber) -> bool:
    size = abs(candidate.value)
    scales = {number.factor} if candidate.scales is None else {1, *candidate.scales}
    sizes = {size * scale for scale in scales}
    if number.is_percent:
        # A ratio of 0.25 is written as 25%.
        sizes.add(size * 100)
    return any(
        abs(stated - size / number.factor) <= 0.5 * 10**-decimals + 1e-9 * max(1, stated)
        for stated, decimals in number.readings
        for size in sizes
        if math.isfinite(size)
    )


def _readings(text: str) -> Iterator[tuple[float, int]]:
    plain = text.replace("'", "").replace("’", "")  # noqa: RUF001
    marks = [mark for mark in plain if mark in ".,"]
    if not marks:
        yield float(plain), 0
        return
    last = max(plain.rfind("."), plain.rfind(","))
    whole, fraction = re.sub(r"[.,]", "", plain[:last]), plain[last + 1 :]
    if marks.count(plain[last]) == 1:
        yield float(f"{whole or 0}.{fraction}"), len(fraction)
    if len(set(marks)) == 1 and re.fullmatch(r"\d{1,3}(?:[.,]\d{2,3})*[.,]\d{3}", plain):
        yield float(whole + fraction), 0
