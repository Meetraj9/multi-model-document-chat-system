import pytest
from docchat_ai.numbers import KnownNumber, find_numbers, is_supported, numbers_in, scales_in

MILLIONS = frozenset({1e6})


@pytest.mark.parametrize(
    ("claim", "value", "scales"),
    [
        ("391,035 million", 391_035, MILLIONS),
        ("$391.0 billion", 391_035, MILLIONS),
        ("0.39 trillion", 391_035, MILLIONS),
        ("a fall of 27%", -27, MILLIONS),
        ("24.6%", 0.24594, MILLIONS),
        ("7.4 percentage points", 7.363, MILLIONS),
        ("1.234,5", 1234.5, MILLIONS),
        ("1.234", 1234, MILLIONS),
        ("16,325,819 thousand", 16_325_819, frozenset({1e6, 1e3})),
        ("260,174 million", 260_174, None),
    ],
)
def test_a_number_is_supported_however_it_is_written(
    claim: str, value: float, scales: frozenset[float] | None
) -> None:
    (number,) = find_numbers(claim)
    assert is_supported(number, [KnownNumber(value, scales)])


@pytest.mark.parametrize(
    ("claim", "value", "scales"),
    [
        ("391,053 million", 391_035, MILLIONS),
        ("391 million", 391_035, MILLIONS),
        ("$392 billion", 391_035, MILLIONS),
        ("28%", -27, MILLIONS),
        ("15", 1.5, MILLIONS),
        ("260,174 million", 260_147, None),
    ],
)
def test_a_changed_number_or_scale_is_not_supported(
    claim: str, value: float, scales: frozenset[float] | None
) -> None:
    (number,) = find_numbers(claim)
    assert not is_supported(number, [KnownNumber(value, scales)])


def test_numbers_and_scales_are_read_from_text() -> None:
    assert {number.value for number in numbers_in("On May 3, 2024 it was 12.5 kg.")} == {
        3,
        2024,
        12.5,
    }
    assert scales_in("In millions, except shares, which are in thousands") == {1e6, 1e3}
