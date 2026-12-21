import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum


class DecimalMark(StrEnum):
    POINT = "."
    COMMA = ","


class Reading(StrEnum):
    EMPTY = "empty"
    NUMBER = "number"
    TEXT = "text"
    # A number whose separator could mark either thousands or decimals.
    AMBIGUOUS = "ambiguous"
    # Several numbers in one cell, which usually means that rows were merged.
    SEVERAL = "several"


@dataclass(frozen=True)
class CellValue:
    reading: Reading
    value: float | None = None
    unit: str | None = None


_EMPTY = CellValue(Reading.EMPTY)
_TEXT = CellValue(Reading.TEXT)

_PLACEHOLDERS = frozenset({"n/a", "na", "n.a.", "nil", "..", "...", "…"})
_CURRENCY_CODES = "USD|EUR|GBP|INR|JPY|CNY|CHF|CAD|AUD|Rs\\.?"
_CURRENCY = r"(?:[A-Z]{0,3}[\u0024\u00a2-\u00a5\u058f\u060b\u0e3f\u20a0-\u20cf]|" + (
    rf"(?:{_CURRENCY_CODES})(?![A-Za-z]))"
)
_DIGITS = r"\d(?:[\d.,'’\u00a0\u202f\u2009 ]*\d)?|[.,]\d+"  # noqa: RUF001
_FOOTNOTE = re.compile(r"(?<=[\d%)])\s*(?:\([A-Za-z\d]\)|\[[A-Za-z\d]{1,2}\]|[*†‡§¶#]+)$")
_SUPERSCRIPTS = re.compile(r"(?<=[\d%)])[\u00b9\u00b2\u00b3\u2070-\u2079]+$")
# "-0-" is how some accounts print zero.
_ZERO = re.compile(r"-\s*0\s*-")
_SCIENTIFIC = re.compile(r"[-+]?\d(?:\.\d+)?[eE][-+]?\d{1,3}")
_NUMBER = re.compile(
    rf"""
    (?P<sign>[-+])?\s*(?P<open>\()?\s*(?P<inner_sign>[-+])?\s*
    (?P<prefix>{_CURRENCY})?\s*(?P<open2>\()?\s*(?P<late_sign>[-+])?\s*
    (?P<digits>{_DIGITS})
    \s*(?P<percent>[%‰])?\s*(?P<close>\))?\s*(?P<percent2>[%‰])?
    \s*(?P<suffix>{_CURRENCY}|[^\W\d_][^\d\s()]{{0,9}}|°[A-Z]?|µ[a-z]+)?\s*(?P<close2>\))?
    """,
    re.VERBOSE,
)
_ONE_OF_SEVERAL = rf"[-(]?\s*(?:{_CURRENCY})?\s*[-(]?\d[\d.,]*\)?\s*%?(?:\s*[A-Za-z/]{{1,4}})?"
_SEVERAL = re.compile(rf"{_ONE_OF_SEVERAL}(?:\s+{_ONE_OF_SEVERAL})+")


def is_symbol(text: str) -> bool:
    """True for a cell that only decorates the number in the next or previous cell."""
    return bool(re.fullmatch(rf"{_CURRENCY}?\s*\(?|\)?\s*[%‰]?\s*\)?", text.strip()))


def is_leading_symbol(text: str) -> bool:
    return bool(re.fullmatch(rf"{_CURRENCY}?\s*\(?", text.strip()))


def read_cell(text: str, mark: DecimalMark | None) -> CellValue:
    text = _clean(text)
    amount = re.sub(rf"^{_CURRENCY}\s*", "", text)
    if amount.lower() in _PLACEHOLDERS or not re.search(r"[^\W_]", text):
        return _EMPTY
    if _ZERO.fullmatch(amount):
        return CellValue(Reading.NUMBER, 0)
    if _SCIENTIFIC.fullmatch(text):
        return CellValue(Reading.NUMBER, float(text))
    match = _NUMBER.fullmatch(text)
    if match is None:
        return CellValue(Reading.SEVERAL) if _SEVERAL.fullmatch(text) else _TEXT
    opened = match["open"] or match["open2"]
    if bool(opened) != bool(match["close"] or match["close2"]):
        return _TEXT

    number = _read_digits(match["digits"], mark)
    if isinstance(number, Reading):
        several = number is Reading.TEXT and _SEVERAL.fullmatch(text)
        return CellValue(Reading.SEVERAL if several else number)
    signs = (match["sign"], match["inner_sign"], match["late_sign"])
    unit = match["prefix"] or match["percent"] or match["percent2"] or match["suffix"]
    negative = "-" in signs or opened
    return CellValue(Reading.NUMBER, -number if negative else number, unit)


def find_decimal_mark(texts: Iterable[str]) -> DecimalMark | None:
    """The decimal mark that the numbers agree on, or None without evidence or with a conflict."""
    found = {
        mark
        for text in texts
        for digits in re.findall(r"(?<![\w.,])\d[\d.,]*\d(?![\w])", _clean(text))
        if (mark := _implied_mark(digits)) is not None
    }
    return found.pop() if len(found) == 1 else None


def _clean(text: str) -> str:
    text = _SUPERSCRIPTS.sub("", " ".join(re.split(r"[ \t\r\n]+", text)).strip())
    text = "".join("-" if unicodedata.category(c) == "Pd" or c == "−" else c for c in text)  # noqa: RUF001
    return _FOOTNOTE.sub("", text)


def _implied_mark(digits: str) -> DecimalMark | None:
    points, commas = digits.count("."), digits.count(",")
    if points and commas:
        mark = max(DecimalMark, key=lambda candidate: digits.rfind(candidate))
        return mark if _read_marked(digits, mark) is not None else None
    if points + commas == 0:
        return None
    used = DecimalMark.POINT if points else DecimalMark.COMMA
    other = DecimalMark.COMMA if points else DecimalMark.POINT
    if points + commas > 1:
        return other if _read_marked(digits, other) is not None else None
    whole, _, rest = digits.partition(used)
    could_be_thousands = len(rest) == 3 and 1 <= len(whole) <= 3 and whole != "0"
    return None if could_be_thousands else used


def _read_digits(digits: str, mark: DecimalMark | None) -> float | Reading:
    if digits.isdecimal():
        # Leading zeros mean a code, such as a postcode, whose value would lose them.
        return Reading.TEXT if len(digits) > 1 and digits[0] == "0" else float(digits)
    spaced = re.fullmatch(r"\d{1,3}(?: \d{3})+(?:[.,]\d+)?", digits)
    if " " in digits:
        if spaced is None:
            return Reading.TEXT
        # One plain space may equally separate two numbers.
        if digits.count(" ") == 1 and mark is not DecimalMark.COMMA:
            return Reading.AMBIGUOUS
    digits = re.sub(r"(?<=\d)[ '’\u00a0\u202f\u2009](?=\d{3})", "", digits)  # noqa: RUF001
    implied = _implied_mark(digits) or mark
    if implied is None and not digits.isdecimal():
        return Reading.AMBIGUOUS
    number = _read_marked(digits, implied or DecimalMark.POINT)
    return Reading.TEXT if number is None else number


def _read_marked(digits: str, mark: DecimalMark) -> float | None:
    group = "," if mark is DecimalMark.POINT else "."
    whole, _, fraction = digits.partition(mark)
    if fraction and not fraction.isdecimal():
        return None
    # Groups of three, or the South Asian form with groups of two before the last three.
    grouped = rf"\d*|\d{{1,3}}(?:\{group}\d{{3}})+|\d{{1,2}}(?:\{group}\d{{2}})+\{group}\d{{3}}"
    if re.fullmatch(grouped, whole) is None:
        return None
    return float(f"{whole.replace(group, '') or '0'}.{fraction or '0'}")
