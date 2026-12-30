from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import START, at, charges_for, cli_ok, confirm_ok, raises_code, seed_cli, seed_fleet
from kitward import bookings, pricing, quotes, registry, rentals
from kitward.errors import ValidationError
from kitward.pricing import PricingRule, RateBands
from kitward.store import Store

BANDS = RateBands(hourly_rate_cents=1500, half_day_rate_cents=6000, minimum_hours=2)


def banded(hours: float = 0, seconds: int = 0, bands: RateBands | None = BANDS) -> dict:
    return pricing.quote_window(
        START,
        START + timedelta(hours=hours, seconds=seconds),
        [10000],
        [20000],
        bands=[bands],
    )


@pytest.mark.parametrize(
    ("hours", "seconds", "expected"),
    [
        (1, 0, 3000),  # minimum 2 hours
        (3, 0, 4500),
        (3, 1, 6000),  # started hour bills whole: 4 x 15.00
        (5, 0, 6000),  # half-day beats 5 x 15.00
        (12, 0, 6000),
        (13, 0, 7500),  # half-day + 1 hour
        (20, 0, 10000),  # capped at the daily rate
        (24, 0, 10000),
        (26, 0, 10000),  # two-hour grace, as daily billing
        (27, 0, 11500),  # one day + 1 hour past grace
        (30, 0, 16000),  # one day + 4 hours
        (49, 0, 20000),  # two days, remainder inside grace
    ],
)
def test_banded_window_prices_cheapest_band_capped_at_daily(
    hours: float, seconds: int, expected: int
) -> None:
    result = banded(hours, seconds)
    assert result["rental_cents"] == expected
    assert result["deposit_cents"] == 20000


def test_no_bands_is_exactly_the_old_daily_quote() -> None:
    assert banded(3, bands=None) == {"days": 1, "rental_cents": 10000, "deposit_cents": 20000}
    assert banded(3, bands=RateBands())["rental_cents"] == 10000


def test_half_day_only_and_hourly_only() -> None:
    assert banded(3, bands=RateBands(half_day_rate_cents=6000))["rental_cents"] == 6000
    assert banded(13, bands=RateBands(half_day_rate_cents=6000))["rental_cents"] == 10000
    assert banded(3, bands=RateBands(hourly_rate_cents=1500))["rental_cents"] == 4500


def test_bands_never_price_above_plain_daily() -> None:
    dear = RateBands(hourly_rate_cents=9000, half_day_rate_cents=9900, minimum_hours=24)
    for hours in (1, 5, 12, 23, 30, 50):
        plain = pricing.quote_window(START, at(hours=hours), [10000], [0])["rental_cents"]
        assert banded(hours, bands=dear)["rental_cents"] <= plain


@pytest.mark.parametrize(
    "kwargs",
    [
        {"hourly_rate_cents": 0},
        {"hourly_rate_cents": -100},
        {"half_day_rate_cents": True},
        {"minimum_hours": 2},
        {"hourly_rate_cents": 100, "minimum_hours": 0},
        {"hourly_rate_cents": 100, "minimum_hours": 25},
    ],
)
def test_rate_bands_refuse_bad_values(kwargs: dict) -> None:
    with raises_code(ValidationError, "bad_rate_band"):
        RateBands(**kwargs)


def test_pricing_rule_cannot_combine_with_bands() -> None:
    with raises_code(ValidationError, "bad_quote"):
        pricing.quote_window(
            START,
            at(hours=3),
            [10000],
            [0],
            rule=PricingRule(customer_discount_percent=10),
            bands=[BANDS],
        )


def _banded_asset(store: Store, actor: str) -> None:
    seed_fleet(store)
    registry.add_asset(
        store,
        actor,
        "HOURLY-1",
        "Hourly drill",
        "POWER",
        "NORTH",
        10000,
        20000,
        50000,
        hourly_rate_cents=1500,
        half_day_rate_cents=6000,
        minimum_hours=2,
    )


def test_quote_reservation_and_checkout_agree_on_banded_price(store: Store, actor: str) -> None:
    _banded_asset(store, actor)
    quote = quotes.quote_reservation(store, "CUST-1", START, at(hours=3), asset_codes=["HOURLY-1"])
    assert quote["quoted_cents"] == 4500
    assert quote["lines"][0]["hourly_rate_cents"] == 1500
    reservation = bookings.create_reservation(
        store, actor, "CUST-1", START, at(hours=3), asset_codes=["HOURLY-1"]
    )
    assert reservation["quoted_cents"] == 4500
    assert reservation["lines"][0]["hourly_rate_cents"] == 1500
    assert reservation["lines"][0]["half_day_rate_cents"] == 6000
    confirm_ok(store, actor, int(reservation["id"]))
    rental = rentals.checkout(store, actor, int(reservation["id"]), START, 20000)
    assert charges_for(store, int(rental["id"]))[0]["amount_cents"] == 4500


def test_unbanded_asset_in_same_reservation_stays_daily(store: Store, actor: str) -> None:
    _banded_asset(store, actor)
    plain = registry.get_asset(store, "GEN-1")
    reservation = bookings.create_reservation(
        store, actor, "CUST-1", START, at(hours=3), asset_codes=["HOURLY-1", "GEN-1"]
    )
    assert reservation["quoted_cents"] == 4500 + int(plain["daily_rate_cents"])


def test_add_asset_refuses_band_above_daily_rate(store: Store, actor: str) -> None:
    seed_fleet(store)
    with raises_code(ValidationError, "bad_rate_band"):
        registry.add_asset(
            store,
            actor,
            "X-1",
            "X",
            "POWER",
            "NORTH",
            10000,
            0,
            0,
            hourly_rate_cents=10001,
        )


def test_cli_asset_add_with_bands_shows_money(tmp_path, capsys: pytest.CaptureFixture[str]) -> None:  # type: ignore[no-untyped-def]
    db = str(tmp_path / "cli.db")
    seed_cli(db, capsys)
    asset = cli_ok(
        db,
        capsys,
        "asset",
        "add",
        "--code",
        "HOURLY-9",
        "--name",
        "Hourly saw",
        "--category",
        "TOOLS",
        "--depot",
        "MAIN",
        "--daily-rate",
        "100.00",
        "--deposit",
        "200.00",
        "--replacement",
        "500.00",
        "--hourly-rate",
        "15.00",
        "--half-day-rate",
        "60.00",
        "--minimum-hours",
        "2",
    )
    assert asset["hourly_rate_cents"] == 1500
    assert asset["half_day_rate_cents"] == 6000
    assert asset["minimum_hours"] == 2
