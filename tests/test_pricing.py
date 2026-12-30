from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from kitward import pricing
from kitward.errors import ValidationError
from kitward.pricing import PricingRule

UTC = timezone.utc

# February 2026: the 6th is a Friday, the 7th a Saturday, the 8th a
# Sunday and the 9th a Monday.
FRIDAY = datetime(2026, 2, 6, 9, 0, tzinfo=UTC)
SATURDAY = datetime(2026, 2, 7, 9, 0, tzinfo=UTC)
SUNDAY = datetime(2026, 2, 8, 9, 0, tzinfo=UTC)
MONDAY = datetime(2026, 2, 9, 9, 0, tzinfo=UTC)


def after(start: datetime, days: float = 0, hours: float = 0, seconds: float = 0) -> datetime:
    return start + timedelta(days=days, hours=hours, seconds=seconds)


# -- the rule itself ---------------------------------------------------------


def test_rule_defaults_change_nothing() -> None:
    rule = PricingRule()
    assert rule.weekend_uplift_percent == 0
    assert rule.long_rental_threshold_days is None
    assert rule.long_rental_discount_percent == 0
    assert rule.customer_discount_percent == 0


def test_rule_is_frozen() -> None:
    rule = PricingRule(weekend_uplift_percent=25)
    with pytest.raises(FrozenInstanceError):
        rule.weekend_uplift_percent = 10  # type: ignore[misc]


def test_rule_accepts_the_edges_of_each_range() -> None:
    rule = PricingRule(
        weekend_uplift_percent=200,
        long_rental_threshold_days=2,
        long_rental_discount_percent=90,
        customer_discount_percent=90,
    )
    assert rule.weekend_uplift_percent == 200
    assert rule.long_rental_threshold_days == 2


@pytest.mark.parametrize(
    "kwargs",
    [
        {"weekend_uplift_percent": -1},
        {"weekend_uplift_percent": 201},
        {"weekend_uplift_percent": True},
        {"weekend_uplift_percent": 12.5},
        {"long_rental_threshold_days": 0},
        {"long_rental_threshold_days": 1},
        {"long_rental_threshold_days": -7},
        {"long_rental_threshold_days": True},
        {"long_rental_threshold_days": 7.0},
        {"long_rental_discount_percent": -1},
        {"long_rental_discount_percent": 91},
        {"customer_discount_percent": -5},
        {"customer_discount_percent": 91},
        {"customer_discount_percent": False},
    ],
)
def test_rule_refuses_out_of_range_values(kwargs: dict) -> None:
    with pytest.raises(ValidationError) as raised:
        PricingRule(**kwargs)
    assert raised.value.code == "bad_int"


def test_absurd_digit_counts_are_typed_refusals_not_crashes() -> None:
    # Rendering 10**5000 in an error message trips Python's int-to-text
    # limit; every refusal must stay a typed ValidationError.
    with pytest.raises(ValidationError) as rule:
        PricingRule(weekend_uplift_percent=10**5000)
    assert rule.value.code == "bad_int"
    with pytest.raises(ValidationError) as rate:
        pricing.quote_window(MONDAY, after(MONDAY, days=1), [-(10**5000)], [0])
    assert rate.value.code == "bad_money"
    with pytest.raises(ValidationError) as days:
        pricing.quote(-(10**5000), [10000], [0])
    assert days.value.code == "bad_int"
    with pytest.raises(ValidationError) as late:
        pricing.late_charge_cents(-(10**5000), [10000])
    assert late.value.code == "bad_int"


def test_quote_window_refuses_naive_and_fractional_instants() -> None:
    with pytest.raises(ValidationError) as naive:
        pricing.quote_window(datetime(2026, 2, 9, 9, 0), datetime(2026, 2, 10, 9, 0), [10000], [0])
    assert naive.value.code == "bad_time"
    with pytest.raises(ValidationError) as fractional:
        pricing.quote_window(MONDAY, after(MONDAY, days=1, seconds=0.5), [10000], [0])
    assert fractional.value.code == "bad_time"


def test_checked_pricing_rule_passes_none_and_rules_through() -> None:
    rule = PricingRule(customer_discount_percent=10)
    assert pricing.checked_pricing_rule(None) is None
    assert pricing.checked_pricing_rule(rule) is rule
    with pytest.raises(ValidationError) as raised:
        pricing.checked_pricing_rule("weekend")
    assert raised.value.code == "bad_pricing_rule"


# -- default behaviour is untouched ------------------------------------------


def test_quote_window_without_a_rule_keeps_the_plain_shape_on_weekends() -> None:
    # Saturday to Monday bills two days; with no rule there is no uplift
    # and no breakdown keys, exactly as before rules existed.
    result = pricing.quote_window(SATURDAY, after(SATURDAY, days=2), [10000], [50000])
    assert result == {"days": 2, "rental_cents": 20000, "deposit_cents": 50000}


def test_quote_window_with_a_default_rule_reports_a_zero_breakdown() -> None:
    result = pricing.quote_window(
        SATURDAY, after(SATURDAY, days=2), [10000], [50000], rule=PricingRule()
    )
    assert result == {
        "days": 2,
        "base_cents": 20000,
        "weekend_uplift_cents": 0,
        "discount_cents": 0,
        "rental_cents": 20000,
        "deposit_cents": 50000,
    }


# -- weekend uplift ------------------------------------------------------------


def test_weekend_uplift_charges_each_weekend_block_in_the_span() -> None:
    # Friday to Monday is three billable days whose blocks start Friday,
    # Saturday and Sunday, so two of them attract 25% of 100.00.
    result = pricing.quote_window(
        FRIDAY,
        after(FRIDAY, days=3),
        [10000],
        [50000],
        rule=PricingRule(weekend_uplift_percent=25),
    )
    assert result == {
        "days": 3,
        "base_cents": 30000,
        "weekend_uplift_cents": 5000,
        "discount_cents": 0,
        "rental_cents": 35000,
        "deposit_cents": 50000,
        # No weekend was named, so the limit is named at the read point.
        "weekend_definition": (
            "Saturday and Sunday in UTC (named limit: name your shop "
            "weekend days and timezone, or the wrong days may be priced)"
        ),
    }


def test_shop_named_weekend_days_and_timezone_price_those_days() -> None:
    # A Friday/Saturday weekend in the shop timezone: Friday and
    # Saturday blocks uplift, Sunday does not.
    rule = PricingRule(
        weekend_uplift_percent=25,
        weekend_days=(4, 5),
        weekend_timezone="Africa/Cairo",
    )
    result = pricing.quote_window(FRIDAY, after(FRIDAY, days=3), [10000], [0], rule=rule)
    assert result["weekend_uplift_cents"] == 5000
    assert result["weekend_definition"] == "Friday and Saturday in Africa/Cairo (shop-entered)"
    sunday = pricing.quote_window(SUNDAY, after(SUNDAY, days=1), [10000], [0], rule=rule)
    assert sunday["weekend_uplift_cents"] == 0
    # The timezone decides the local day: Friday 23:30 UTC is already
    # Saturday in Cairo, so that block uplifts under a Saturday weekend.
    late_friday = datetime(2026, 2, 6, 23, 30, tzinfo=UTC)
    cairo_saturday = PricingRule(
        weekend_uplift_percent=25, weekend_days=(5,), weekend_timezone="Africa/Cairo"
    )
    shifted = pricing.quote_window(
        late_friday, after(late_friday, days=1), [10000], [0], rule=cairo_saturday
    )
    assert shifted["weekend_uplift_cents"] == 2500
    with pytest.raises(ValidationError):
        PricingRule(weekend_uplift_percent=25, weekend_days=(4, 5))
    with pytest.raises(ValidationError):
        PricingRule(
            weekend_uplift_percent=25, weekend_days=(4, 5), weekend_timezone="Nowhere/Place"
        )


@pytest.mark.parametrize(
    ("start", "expected_uplift"),
    [(FRIDAY, 0), (SATURDAY, 2500), (SUNDAY, 2500), (MONDAY, 0)],
)
def test_weekend_uplift_depends_on_the_block_start_weekday(
    start: datetime, expected_uplift: int
) -> None:
    result = pricing.quote_window(
        start,
        after(start, days=1),
        [10000],
        [0],
        rule=PricingRule(weekend_uplift_percent=25),
    )
    assert result["weekend_uplift_cents"] == expected_uplift
    assert result["rental_cents"] == 10000 + expected_uplift


def test_weekend_uplift_follows_block_starts_not_the_span_touched() -> None:
    rule = PricingRule(weekend_uplift_percent=25)
    # 26 hours from Friday 09:00 bills one day within the grace; that
    # day's block starts Friday, so running into Saturday costs no uplift.
    grace = pricing.quote_window(FRIDAY, after(FRIDAY, days=1, hours=2), [10000], [0], rule=rule)
    assert grace["days"] == 1
    assert grace["weekend_uplift_cents"] == 0
    # One second past the grace bills a second day whose block starts
    # Saturday 09:00, and that day is uplifted.
    past = pricing.quote_window(
        FRIDAY, after(FRIDAY, days=1, hours=2, seconds=1), [10000], [0], rule=rule
    )
    assert past["days"] == 2
    assert past["weekend_uplift_cents"] == 2500
    assert past["rental_cents"] == 22500
    # A two-hour hire late on Saturday bills the one-day minimum, and
    # that day's block starts Saturday.
    late_saturday = datetime(2026, 2, 7, 23, 0, tzinfo=UTC)
    short = pricing.quote_window(
        late_saturday, after(late_saturday, hours=2), [10000], [0], rule=rule
    )
    assert short["days"] == 1
    assert short["weekend_uplift_cents"] == 2500


def test_weekend_uplift_is_judged_in_utc_not_the_input_offset() -> None:
    rule = PricingRule(weekend_uplift_percent=25)
    # Saturday 01:00 at +02:00 is Friday 23:00 UTC: no uplift.
    ahead = datetime(2026, 2, 7, 1, 0, tzinfo=timezone(timedelta(hours=2)))
    result = pricing.quote_window(ahead, after(ahead, days=1), [10000], [0], rule=rule)
    assert result["weekend_uplift_cents"] == 0
    # Friday 20:00 at -05:00 is Saturday 01:00 UTC: uplift applies.
    behind = datetime(2026, 2, 6, 20, 0, tzinfo=timezone(timedelta(hours=-5)))
    result = pricing.quote_window(behind, after(behind, days=1), [10000], [0], rule=rule)
    assert result["weekend_uplift_cents"] == 2500


def test_weekend_uplift_applies_to_the_summed_daily_rates() -> None:
    result = pricing.quote_window(
        SATURDAY,
        after(SATURDAY, days=1),
        [10000, 4000],
        [50000, 20000],
        rule=PricingRule(weekend_uplift_percent=10),
    )
    assert result["base_cents"] == 14000
    assert result["weekend_uplift_cents"] == 1400
    assert result["rental_cents"] == 15400
    assert result["deposit_cents"] == 70000


def test_weekend_uplift_rounds_half_away_from_zero_per_weekend_day() -> None:
    # 10% of 3.33 is 33.3 cents, rounded to 33 for each of Saturday and
    # Sunday: 66 in total, not 67 from rounding the two days together.
    result = pricing.quote_window(
        SATURDAY,
        after(SATURDAY, days=2),
        [333],
        [0],
        rule=PricingRule(weekend_uplift_percent=10),
    )
    assert result["base_cents"] == 666
    assert result["weekend_uplift_cents"] == 66
    assert result["rental_cents"] == 732
    # Exactly half a cent rounds away from zero: 5% of 10.50 is 52.5.
    half = pricing.quote_window(
        SATURDAY,
        after(SATURDAY, days=1),
        [1050],
        [0],
        rule=PricingRule(weekend_uplift_percent=5),
    )
    assert half["weekend_uplift_cents"] == 53
    assert half["rental_cents"] == 1103


def test_weekend_uplift_at_the_maximum_triples_a_weekend_day() -> None:
    result = pricing.quote_window(
        SATURDAY,
        after(SATURDAY, days=1),
        [10000],
        [50000],
        rule=PricingRule(weekend_uplift_percent=200),
    )
    assert result["weekend_uplift_cents"] == 20000
    assert result["rental_cents"] == 30000
    assert result["deposit_cents"] == 50000


# -- discounts -----------------------------------------------------------------


def test_long_rental_discount_starts_exactly_at_the_threshold() -> None:
    rule = PricingRule(long_rental_threshold_days=7, long_rental_discount_percent=10)
    six_days = pricing.quote_window(MONDAY, after(MONDAY, days=6), [10000], [0], rule=rule)
    assert six_days["base_cents"] == 60000
    assert six_days["discount_cents"] == 0
    assert six_days["rental_cents"] == 60000
    seven_days = pricing.quote_window(MONDAY, after(MONDAY, days=7), [10000], [0], rule=rule)
    assert seven_days["base_cents"] == 70000
    assert seven_days["discount_cents"] == 7000
    assert seven_days["rental_cents"] == 63000


def test_long_rental_discount_without_a_threshold_never_applies() -> None:
    result = pricing.quote_window(
        MONDAY,
        after(MONDAY, days=30),
        [10000],
        [0],
        rule=PricingRule(long_rental_discount_percent=50),
    )
    assert result["discount_cents"] == 0
    assert result["rental_cents"] == 300000


def test_long_rental_discount_comes_off_the_uplifted_subtotal() -> None:
    # Base 300.00 plus 50.00 weekend uplift is 350.00; 10% of that is
    # 35.00, not 10% of the base alone.
    result = pricing.quote_window(
        FRIDAY,
        after(FRIDAY, days=3),
        [10000],
        [50000],
        rule=PricingRule(
            weekend_uplift_percent=25,
            long_rental_threshold_days=3,
            long_rental_discount_percent=10,
        ),
    )
    assert result["base_cents"] == 30000
    assert result["weekend_uplift_cents"] == 5000
    assert result["discount_cents"] == 3500
    assert result["rental_cents"] == 31500
    assert result["deposit_cents"] == 50000


def test_customer_discount_alone_and_its_rounding() -> None:
    result = pricing.quote_window(
        MONDAY,
        after(MONDAY, days=2),
        [10000],
        [50000],
        rule=PricingRule(customer_discount_percent=10),
    )
    assert result["discount_cents"] == 2000
    assert result["rental_cents"] == 18000
    assert result["deposit_cents"] == 50000
    # 5% of 10.50 is 52.5 cents, rounded half away from zero to 53.
    half = pricing.quote_window(
        MONDAY,
        after(MONDAY, days=1),
        [1050],
        [0],
        rule=PricingRule(customer_discount_percent=5),
    )
    assert half["discount_cents"] == 53
    assert half["rental_cents"] == 997


def test_discounts_stack_sequentially_not_additively() -> None:
    # Seven days at 100.00 is 700.00. The long-rental 10% leaves 630.00
    # and the customer 10% of that is 63.00: 133.00 off in total, not
    # the 140.00 that adding the percents would give.
    result = pricing.quote_window(
        MONDAY,
        after(MONDAY, days=7),
        [10000],
        [0],
        rule=PricingRule(
            long_rental_threshold_days=7,
            long_rental_discount_percent=10,
            customer_discount_percent=10,
        ),
    )
    assert result["discount_cents"] == 13300
    assert result["rental_cents"] == 56700


def test_full_rule_exact_cents_with_rounding_at_each_step() -> None:
    # Friday for seven days at 33.33: base 233.31. Saturday and Sunday
    # each add 15% of 33.33, which is 499.95 cents rounded to 500, so
    # the subtotal is 243.31. The long-rental 10% is 24.331 rounded to
    # 24.33, leaving 218.98; the customer 5% of that is 10.949 rounded
    # to 10.95, leaving 208.03. The deposit is untouched throughout.
    result = pricing.quote_window(
        FRIDAY,
        after(FRIDAY, days=7),
        [3333],
        [12345],
        rule=PricingRule(
            weekend_uplift_percent=15,
            long_rental_threshold_days=7,
            long_rental_discount_percent=10,
            customer_discount_percent=5,
        ),
    )
    assert result == {
        "days": 7,
        "base_cents": 23331,
        "weekend_uplift_cents": 1000,
        "discount_cents": 3528,
        "rental_cents": 20803,
        "deposit_cents": 12345,
        # An uplift names which days it priced (pricing.py): no shop
        # weekend was entered, so the named limit is stated, not hidden.
        "weekend_definition": (
            "Saturday and Sunday in UTC (named limit: name your shop "
            "weekend days and timezone, or the wrong days may be priced)"
        ),
    }


def test_maximum_discounts_still_leave_a_positive_rental() -> None:
    # 200.00 less 90% is 20.00, less another 90% is 2.00: stacked
    # discounts approach zero but never cross it.
    result = pricing.quote_window(
        MONDAY,
        after(MONDAY, days=2),
        [10000],
        [50000],
        rule=PricingRule(
            long_rental_threshold_days=2,
            long_rental_discount_percent=90,
            customer_discount_percent=90,
        ),
    )
    assert result["discount_cents"] == 19800
    assert result["rental_cents"] == 200
    assert result["deposit_cents"] == 50000


def test_rule_on_a_free_asset_quotes_zero_rental_and_keeps_the_deposit() -> None:
    result = pricing.quote_window(
        SATURDAY,
        after(SATURDAY, days=2),
        [0],
        [5000],
        rule=PricingRule(
            weekend_uplift_percent=25,
            long_rental_threshold_days=2,
            long_rental_discount_percent=10,
            customer_discount_percent=10,
        ),
    )
    assert result == {
        "days": 2,
        "base_cents": 0,
        "weekend_uplift_cents": 0,
        "discount_cents": 0,
        "rental_cents": 0,
        "deposit_cents": 5000,
        # Even at zero the uplift names its weekend (pricing.py), so
        # the reader can see which days would have been priced.
        "weekend_definition": (
            "Saturday and Sunday in UTC (named limit: name your shop "
            "weekend days and timezone, or the wrong days may be priced)"
        ),
    }


# -- bad inputs with a rule ----------------------------------------------------


@pytest.mark.parametrize(
    ("call", "code"),
    [
        (
            lambda: pricing.quote_window(
                MONDAY, after(MONDAY, days=1), [-100], [0], rule=PricingRule()
            ),
            "bad_money",
        ),
        (
            lambda: pricing.quote_window(
                MONDAY, after(MONDAY, days=1), [10000, 4000], [0], rule=PricingRule()
            ),
            "bad_quote",
        ),
        (
            lambda: pricing.quote_window(MONDAY, MONDAY, [10000], [0], rule=PricingRule()),
            "bad_window",
        ),
        (
            lambda: pricing.quote_window(
                MONDAY,
                after(MONDAY, days=1),
                [10000],
                [0],
                rule="weekend",  # type: ignore[arg-type]
            ),
            "bad_pricing_rule",
        ),
    ],
)
def test_quote_window_with_a_rule_refuses_bad_inputs(call, code: str) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ValidationError) as raised:
        call()
    assert raised.value.code == code


class _Offsetless(tzinfo):
    def utcoffset(self, dt: datetime | None) -> None:
        return None

    def dst(self, dt: datetime | None) -> None:
        return None


def test_offsetless_tzinfo_is_refused_typed() -> None:
    start = datetime(2026, 2, 6, 9, 0, tzinfo=_Offsetless())
    with pytest.raises(ValidationError) as raised:
        pricing.quote_window(start, after(SATURDAY), [10_000], [0], rule=PricingRule())
    assert raised.value.code == "bad_time"


def test_weekend_count_at_last_day_does_not_overflow() -> None:
    # 9999-12-31 is a Friday; a two-day hire bills a Saturday block that
    # starts past the last representable date.
    start = datetime(9999, 12, 31, 9, 0, tzinfo=UTC)
    end = datetime(9999, 12, 31, 23, 0, tzinfo=UTC)
    result = pricing.quote_window(
        start, end, [10_000], [0], rule=PricingRule(weekend_uplift_percent=10)
    )
    assert result["days"] == 1
    assert result["weekend_uplift_cents"] == 0


def test_absurd_rule_object_is_refused_without_rendering() -> None:
    with pytest.raises(ValidationError) as raised:
        pricing.checked_pricing_rule(10**5000)  # type: ignore[arg-type]
    assert raised.value.code == "bad_pricing_rule"
