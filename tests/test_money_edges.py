"""Money parsing, formatting, rounding and overflow edges, exact to the cent."""

from __future__ import annotations

import pytest

from kitward.errors import ValidationError
from kitward.ledger import MAX_AMOUNT_CENTS, require_storable_cents
from kitward.money import format_money, parse_money, percent_of, require_cents, split_evenly


def test_parse_format_roundtrip_over_wide_range() -> None:
    samples = [0, 1, -1, 9, 10, 99, 100, 101, -101, 999_999, -999_999, MAX_AMOUNT_CENTS]
    samples += [((index * 999_999_937) % (2 * 10**12)) - 10**12 for index in range(500)]
    for cents in samples:
        assert parse_money(format_money(cents)) == cents


@pytest.mark.parametrize(
    ("text", "cents"),
    [
        ("0", 0),
        ("0.00", 0),
        ("-0.01", -1),
        ("12.5", 1250),
        (" 12.50 ", 1250),
        ("0007.05", 705),
        ("1000000000000.00", MAX_AMOUNT_CENTS),
    ],
)
def test_parse_money_accepts_plain_decimals(text: str, cents: int) -> None:
    assert parse_money(text) == cents


@pytest.mark.parametrize(
    "text",
    [
        "",
        " ",
        "abc",
        "1.234",
        "1,000.00",
        "1e3",
        ".5",
        "5.",
        "+5.00",
        "--5",
        "5.00.00",
        "£5.00",
        "5 .00",
    ],
)
def test_parse_money_refuses_non_plain_amounts(text: str) -> None:
    with pytest.raises(ValidationError) as caught:
        parse_money(text)
    assert caught.value.code == "bad_money"
    assert caught.value.exit_status == 2


@pytest.mark.parametrize(
    ("text", "named", "corrected"),
    [
        # Indian (lakh/crore) grouping: last group of three, then twos.
        ("6,00,000.85", "Indian", "600000.85"),
        ("6,00,000", "Indian", "600000"),
        ("12,34,567.89", "Indian", "1234567.89"),
        ("-1,23,45,678.90", "Indian", "-12345678.90"),
        # A dot grouping thousands, with or without a decimal part.
        ("6.000.000", "thousands", "6000000"),
        ("6.000.85", "thousands", "6000.85"),
        ("1.250.75", "thousands", "1250.75"),
        # More than two decimal places is named, never rounded.
        ("6000.850", "3 decimal places", "6000.85"),
        ("1200.005", "fractional cents", "1200.005"),
        ("6000,850", "3 decimal places", "6000.85"),
        # Grouped integers with no decimal part are named too.
        ("6,000,000", "thousands comma", "6000000"),
        ("6 000", "thousands separator", "6000"),
    ],
    ids=[
        "indian-grouping-decimal",
        "indian-grouping-integer",
        "indian-grouping-lakh",
        "indian-grouping-crore-negative",
        "dot-thousands-repeated",
        "dot-thousands-then-decimal",
        "dot-thousands-then-decimal-small",
        "three-places-trailing-zero",
        "three-places-fractional-cents",
        "three-places-decimal-comma",
        "us-grouped-integer",
        "space-grouped-integer",
    ],
)
def test_grouped_amounts_are_named_with_the_correction(
    text: str, named: str, corrected: str
) -> None:
    with pytest.raises(ValidationError) as caught:
        parse_money(text)
    assert caught.value.code == "bad_money"
    message = str(caught.value)
    assert named in message
    assert corrected in message
    assert "must be a plain decimal amount" not in message


@pytest.mark.parametrize(
    ("text", "grouped", "decimal"),
    [
        # One separator before exactly three digits could group
        # thousands or carry three decimal places; both readings are
        # named and neither is guessed.
        ("6.000", "6000", "6.00"),
        ("6,000", "6000", "6.00"),
        ("1.234", "1234", "fractional cents"),
    ],
    ids=["ambiguous-dot", "ambiguous-comma", "ambiguous-dot-fractional"],
)
def test_single_separator_before_three_digits_names_both_readings(
    text: str, grouped: str, decimal: str
) -> None:
    with pytest.raises(ValidationError) as caught:
        parse_money(text)
    assert caught.value.code == "bad_money"
    message = str(caught.value)
    assert "thousands" in message
    assert grouped in message
    assert decimal in message
    assert "must be a plain decimal amount" not in message


@pytest.mark.parametrize(
    ("text", "named", "corrected"),
    [
        ("\u09ec\u09e6\u09e6\u09e6.\u09ee\u09eb", "bengali digit", "6000.85"),
        ("\u09ec\u09e6\u09e6\u09e6,\u09ee\u09eb", "bengali digit", "6000.85"),
        (
            "\U0001d7d4\U0001d7ce\U0001d7ce\U0001d7ce.\U0001d7d6\U0001d7d3",
            "mathematical bold digit",
            "6000.85",
        ),
        (
            "\u2465\u24ea\u24ea\u24ea.\u2467\u2464",
            "circled digit",
            "6000.85",
        ),
        ("\u2460\u2461", "circled digit", "12"),
        ("\u096c\u0966\u0966\u0966.\u096e\u096b", "devanagari digit", "6000.85"),
        # Other-script digits over Indian grouping name both causes.
        (
            "\u09ec,\u09e6\u09e6,\u09e6\u09e6\u09e6.\u09ee\u09eb",
            "Indian",
            "600000.85",
        ),
    ],
    ids=[
        "bengali-digits",
        "bengali-digits-decimal-comma",
        "mathematical-bold-digits",
        "circled-digits",
        "circled-digits-integer",
        "devanagari-digits",
        "bengali-digits-indian-grouping",
    ],
)
def test_other_script_digits_are_named_with_the_correction(
    text: str, named: str, corrected: str
) -> None:
    with pytest.raises(ValidationError) as caught:
        parse_money(text)
    assert caught.value.code == "bad_money"
    message = str(caught.value)
    assert named in message
    assert corrected in message
    assert "must be a plain decimal amount" not in message


def test_bengali_point_thousands_names_digits_and_both_readings() -> None:
    with pytest.raises(ValidationError) as caught:
        parse_money("\u09ec.\u09e6\u09e6\u09e6")
    message = str(caught.value)
    assert "bengali digit" in message
    assert "thousands" in message
    assert "6000" in message
    assert "6.00" in message


def test_format_money_exact_shapes() -> None:
    assert format_money(0) == "0.00"
    assert format_money(5) == "0.05"
    assert format_money(-5) == "-0.05"
    assert format_money(100) == "1.00"
    assert format_money(-123456) == "-1234.56"


@pytest.mark.parametrize(
    ("cents", "percent", "expected"),
    [
        (1050, 5, 53),  # 52.5 rounds half away from zero
        (-1050, 5, -53),
        (1049, 5, 52),
        (1051, 5, 53),
        (1, 50, 1),  # half a cent rounds up
        (-1, 50, -1),
        (1, 49, 0),
        (0, 90, 0),
        (10000, 100, 10000),
        (10000, 200, 20000),
        (333, 33, 110),
    ],
)
def test_percent_of_rounds_half_away_from_zero(cents: int, percent: int, expected: int) -> None:
    assert percent_of(cents, percent) == expected


def test_percent_of_refuses_negative_percent() -> None:
    with pytest.raises(ValidationError) as caught:
        percent_of(1000, -1)
    assert caught.value.code == "bad_percent"


def test_split_evenly_always_sums_back() -> None:
    for index in range(300):
        cents = ((index * 65_537) % 200_001) - 100_000
        parts = (index % 24) + 1
        shares = split_evenly(cents, parts)
        assert len(shares) == parts
        assert sum(shares) == cents
        assert max(shares) - min(shares) <= 1


def test_split_evenly_remainder_goes_to_earliest_shares() -> None:
    assert split_evenly(100, 3) == [34, 33, 33]
    assert split_evenly(101, 4) == [26, 25, 25, 25]
    assert split_evenly(5, 5) == [1, 1, 1, 1, 1]
    assert split_evenly(0, 3) == [0, 0, 0]


@pytest.mark.parametrize("parts", [0, -1, -100])
def test_split_evenly_refuses_non_positive_parts(parts: int) -> None:
    with pytest.raises(ValidationError) as caught:
        split_evenly(100, parts)
    assert caught.value.code == "bad_split"


def test_storable_cap_boundary_is_inclusive() -> None:
    assert require_storable_cents(MAX_AMOUNT_CENTS) == MAX_AMOUNT_CENTS
    assert require_storable_cents(-MAX_AMOUNT_CENTS) == -MAX_AMOUNT_CENTS
    for amount in (MAX_AMOUNT_CENTS + 1, -MAX_AMOUNT_CENTS - 1, 10**30):
        with pytest.raises(ValidationError) as caught:
            require_storable_cents(amount)
        assert caught.value.code == "bad_money"
        assert caught.value.exit_status == 2


def test_require_cents_refuses_bools_floats_and_below_minimum() -> None:
    assert require_cents(250, field="amount", minimum=0) == 250
    for value in (True, 2.5, "250", None):
        with pytest.raises(ValidationError) as caught:
            require_cents(value, field="amount")  # type: ignore[arg-type]
        assert caught.value.code == "bad_money"
    with pytest.raises(ValidationError):
        require_cents(-1, field="amount", minimum=0)
