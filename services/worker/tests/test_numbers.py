import pytest
from docchat_worker.tables.numbers import (
    DecimalMark,
    Reading,
    find_decimal_mark,
    is_leading_symbol,
    is_symbol,
    read_cell,
)

POINT, COMMA = DecimalMark.POINT, DecimalMark.COMMA


@pytest.mark.parametrize(
    ("text", "value", "unit"),
    [
        ("316,199", 316199, None),
        ("$ 205,489", 205489, "$"),
        ("(8) %", -8, "%"),
        ("(8%)", -8, "%"),
        ("$ (334)", -334, "$"),
        ("($1,234.50)", -1234.5, "$"),
        ("(1)", -1, None),
        ("-0.49", -0.49, None),
        ("−0.49", -0.49, None),  # noqa: RUF001
        ("36.3%", 36.3, "%"),
        (".5", 0.5, None),
        ("1,234 (2)", 1234, None),
        ("2010 (2)", 2010, None),
        ("1,234*", 1234, None),
        ("1,234¹", 1234, None),
        ("12,34,567", 1234567, None),
        ("₹ 1,00,000", 100000, "₹"),
        ("US$12.5", 12.5, "US$"),
        ("EUR 12.5", 12.5, "EUR"),
        ("6.20 GB", 6.2, "GB"),
        ("1'234'567", 1234567, None),
        ("1\u202f234,5", 1234.5, None),
        ("1 234 567", 1234567, None),
        ("0,125", 0.125, None),
        ("-0-", 0, None),
        ("3.125E-02", 0.03125, None),
    ],
)
def test_numbers_are_read(text: str, value: float, unit: str | None) -> None:
    cell = read_cell(text, POINT)
    assert (cell.reading, cell.value, cell.unit) == (Reading.NUMBER, value, unit)


@pytest.mark.parametrize("text", ["", " ", "-", "—", "–", "N/A", "...", "$ -", "$ nil", "*"])  # noqa: RUF001
def test_placeholders_are_empty(text: str) -> None:
    assert read_cell(text, POINT).reading is Reading.EMPTY


@pytest.mark.parametrize(
    "text",
    [
        "Total",
        "2.1.5.2",
        "84-89",
        "2005-06",
        "Q1 2022",
        "02134",
        "10-K",
        "1.79 ± 0.98",
        "(12",
        "VF1",
    ],
)
def test_other_text_is_not_a_number(text: str) -> None:
    assert read_cell(text, POINT).reading is Reading.TEXT


@pytest.mark.parametrize("text", ["4 16", "177 s 167 s", "84.1 77.7", "$ 5 $ 6"])
def test_several_numbers_in_one_cell_are_recognised(text: str) -> None:
    assert read_cell(text, POINT).reading is Reading.SEVERAL


@pytest.mark.parametrize(
    ("text", "with_point", "with_comma"),
    [("1,234", 1234, 1.234), ("1.234", 1.234, 1234), ("1.234,56", 1234.56, 1234.56)],
)
def test_the_decimal_mark_decides_unclear_numbers(
    text: str, with_point: float, with_comma: float
) -> None:
    assert read_cell(text, POINT).value == with_point
    assert read_cell(text, COMMA).value == with_comma


@pytest.mark.parametrize("text", ["1,234", "1.234", "$ 1,234"])
def test_a_number_that_can_be_read_two_ways_is_not_guessed(text: str) -> None:
    assert read_cell(text, None).reading is Reading.AMBIGUOUS


@pytest.mark.parametrize(
    ("texts", "mark"),
    [
        (["1,234", "6.15"], POINT),
        (["1.234", "6,15"], COMMA),
        (["1,234,567"], POINT),
        (["1.234.567"], COMMA),
        (["costs 1.234,56 today"], COMMA),
        (["1,234", "5.678"], None),
        (["1,25", "1.25"], None),
        (["2.1.5.2", "2022"], None),
    ],
)
def test_the_decimal_mark_is_found_only_from_clear_evidence(
    texts: list[str], mark: DecimalMark | None
) -> None:
    assert find_decimal_mark(texts) is mark


def test_symbols_are_told_apart_from_values() -> None:
    assert all(is_symbol(text) for text in ["$", "%", ")", "%)", "(", "$ (", "€"])
    assert not any(is_symbol(text) for text in ["5", "x", "$5"])
    assert is_leading_symbol("$") and not is_leading_symbol("%")
