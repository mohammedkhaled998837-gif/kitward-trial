"""Property tests: invariants over many seeded random cases.

Each test drives a fixed-seed ``random.Random`` through hundreds or
thousands of inputs and asserts a law that must hold for every one of
them, rather than a handful of hand-picked examples. The seeds are
pinned so a failure reproduces exactly; the case counts are large
enough to cross rounding, grace and weekday boundaries many times.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets

from __future__ import annotations

import random
import re
from datetime import datetime, timedelta, timezone

import pytest

from kitward import bookings, customers, pricing, registry
from kitward.errors import ConflictError
from kitward.money import format_money, parse_money, percent_of, split_evenly
from kitward.store import Store
from kitward.timeparse import billable_days, late_days, overlaps, parse_instant

UTC = timezone.utc
BASE = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)  # a Monday
MONEY_SHAPE = re.compile(r"^-?\d+\.\d{2}$")


# ---------------------------------------------------------------------------
# Money
# ---------------------------------------------------------------------------


def test_money_format_parse_round_trip() -> None:
    rng = random.Random(20260105)
    cases = [0, 1, -1, 99, -99, 100, -100, 10**15, -(10**15)]
    cases += [rng.randint(-(10**12), 10**12) for _ in range(3000)]
    cases += [rng.randint(-1000, 1000) for _ in range(1000)]
    for cents in cases:
        text = format_money(cents)
        assert MONEY_SHAPE.match(text), (cents, text)
        assert parse_money(text) == cents
        # Formatting is a fixed point: no alternate spellings survive.
        assert format_money(parse_money(text)) == text


def test_percent_of_bounds_monotonicity_and_sign() -> None:
    rng = random.Random(4242)
    for _ in range(3000):
        cents = rng.randint(0, 10**9)
        percent = rng.randint(0, 200)
        result = percent_of(cents, percent)
        assert result >= 0
        # Within half a cent of the exact value: the rounding contract.
        assert abs(100 * result - cents * percent) <= 50
        if percent <= 100:
            assert result <= cents
        if percent == 0:
            assert result == 0
        if percent == 100:
            assert result == cents
        # Sign symmetry: a percent of a negative amount mirrors exactly.
        assert percent_of(-cents, percent) == -result
    # Monotonic in percent for a fixed amount, and in amount for a
    # fixed percent, across the whole legal percent range.
    for cents in (0, 1, 3, 99, 101, 12345, 10**7):
        ladder = [percent_of(cents, percent) for percent in range(0, 201)]
        assert ladder == sorted(ladder)
    for percent in (1, 7, 33, 50, 90, 100, 175, 200):
        amounts = sorted(rng.randint(0, 10**6) for _ in range(400))
        ladder = [percent_of(amount, percent) for amount in amounts]
        assert ladder == sorted(ladder)


def test_split_evenly_sums_back_and_is_fair() -> None:
    rng = random.Random(777)
    for _ in range(3000):
        cents = rng.randint(-(10**9), 10**9)
        parts = rng.randint(1, 64)
        shares = split_evenly(cents, parts)
        assert len(shares) == parts
        assert sum(shares) == cents
        # Fair: no share differs from another by more than one cent,
        # and the larger shares come first so the split is stable.
        assert max(shares) - min(shares) <= 1
        assert shares == sorted(shares, reverse=True)
        # Every share is the floor or the ceiling of the exact share.
        floor = cents // parts
        assert all(share in (floor, floor + 1) for share in shares)


# ---------------------------------------------------------------------------
# Time windows
# ---------------------------------------------------------------------------


def _random_window(rng: random.Random) -> tuple[datetime, datetime]:
    start = BASE + timedelta(seconds=rng.randint(0, 30 * 24 * 3600))
    end = start + timedelta(seconds=rng.randint(1, 10 * 24 * 3600))
    return start, end


def test_overlaps_is_symmetric_and_half_open() -> None:
    rng = random.Random(31337)
    for _ in range(4000):
        a_start, a_end = _random_window(rng)
        b_start, b_end = _random_window(rng)
        assert overlaps(a_start, a_end, b_start, b_end) == overlaps(b_start, b_end, a_start, a_end)
        # A window always overlaps itself; a window starting exactly
        # where another ends never does, however long either runs.
        assert overlaps(a_start, a_end, a_start, a_end)
        later_end = a_end + timedelta(seconds=rng.randint(1, 10**6))
        assert not overlaps(a_start, a_end, a_end, later_end)
        assert not overlaps(a_end, later_end, a_start, a_end)
        # Containment in either direction is an overlap.
        inside_start = a_start + (a_end - a_start) / 4
        inside_end = a_start + (a_end - a_start) / 2
        assert overlaps(a_start, a_end, inside_start, inside_end)


def test_billable_days_monotonic_and_grace_boundary() -> None:
    rng = random.Random(90210)
    for _ in range(300):
        grace = timedelta(seconds=rng.randint(0, 12 * 3600))
        start = BASE + timedelta(seconds=rng.randint(0, 7 * 24 * 3600))
        durations = sorted(rng.randint(1, 30 * 24 * 3600) for _ in range(60))
        days = [billable_days(start, start + timedelta(seconds=s), grace=grace) for s in durations]
        assert days == sorted(days)
        assert all(day >= 1 for day in days)
    # The grace boundary itself, for every whole-day count and grace:
    # exactly grace past a whole number of days bills that many days,
    # one second further bills one more.
    for whole_days in range(1, 40):
        for grace_seconds in (0, 1, 3600, 2 * 3600, 12 * 3600, 23 * 3600):
            grace = timedelta(seconds=grace_seconds)
            exact = BASE + timedelta(days=whole_days) + grace
            assert billable_days(BASE, exact, grace=grace) == whole_days
            past = exact + timedelta(seconds=1)
            assert billable_days(BASE, past, grace=grace) == whole_days + 1
    # One second of extra hire never adds more than one billable day.
    for _ in range(2000):
        grace = timedelta(seconds=rng.randint(0, 12 * 3600))
        seconds = rng.randint(1, 20 * 24 * 3600)
        before = billable_days(BASE, BASE + timedelta(seconds=seconds), grace=grace)
        after = billable_days(BASE, BASE + timedelta(seconds=seconds + 1), grace=grace)
        assert after - before in (0, 1)


def test_late_days_monotonic_and_grace_boundary() -> None:
    rng = random.Random(5150)
    grace = timedelta(hours=2)
    returns = sorted(rng.randint(-48 * 3600, 30 * 24 * 3600) for _ in range(2000))
    days = [late_days(BASE, BASE + timedelta(seconds=s), grace=grace) for s in returns]
    assert days == sorted(days)
    assert all(day >= 0 for day in days)
    # On time through the grace instant itself; one second past it is
    # the first late day, and each further whole day adds exactly one.
    assert late_days(BASE, BASE + grace, grace=grace) == 0
    for whole_days in range(0, 30):
        moment = BASE + grace + timedelta(days=whole_days, seconds=1)
        assert late_days(BASE, moment, grace=grace) == whole_days + 1


# ---------------------------------------------------------------------------
# Pricing
# ---------------------------------------------------------------------------


def _random_quote_inputs(
    rng: random.Random,
) -> tuple[datetime, datetime, list[int], list[int]]:
    starts = BASE + timedelta(days=rng.randint(0, 13), hours=rng.randint(0, 23))
    ends = starts + timedelta(hours=rng.randint(1, 24 * 21), seconds=rng.choice((0, 1, 3599)))
    assets = rng.randint(1, 5)
    rates = [rng.choice((0, 1, 333, rng.randint(0, 50000))) for _ in range(assets)]
    deposits = [rng.randint(0, 200000) for _ in range(assets)]
    return starts, ends, rates, deposits


def test_quote_window_invariants_under_random_rules() -> None:
    rng = random.Random(60606)
    for _ in range(2000):
        starts, ends, rates, deposits = _random_quote_inputs(rng)
        rule = pricing.PricingRule(
            weekend_uplift_percent=rng.randint(0, 200),
            long_rental_threshold_days=rng.choice((None, rng.randint(2, 14))),
            long_rental_discount_percent=rng.randint(0, 90),
            customer_discount_percent=rng.randint(0, 90),
        )
        quoted = pricing.quote_window(starts, ends, rates, deposits, rule)
        plain = pricing.quote_window(starts, ends, rates, deposits)
        assert quoted["days"] == plain["days"] >= 1
        assert quoted["base_cents"] == quoted["days"] * sum(rates) == plain["rental_cents"]
        assert quoted["weekend_uplift_cents"] >= 0
        assert quoted["discount_cents"] >= 0
        assert quoted["rental_cents"] >= 0
        # The breakdown reconciles to the cent, with no hidden floor.
        assert (
            quoted["rental_cents"]
            == quoted["base_cents"] + quoted["weekend_uplift_cents"] - quoted["discount_cents"]
        )
        # The deposit is custody money: no rule ever touches it.
        assert quoted["deposit_cents"] == sum(deposits) == plain["deposit_cents"]


def test_discounts_never_raise_and_uplift_never_lowers_a_quote() -> None:
    rng = random.Random(1123)
    for _ in range(1000):
        starts, ends, rates, deposits = _random_quote_inputs(rng)
        plain = pricing.quote_window(starts, ends, rates, deposits)["rental_cents"]
        discount_only = pricing.PricingRule(
            long_rental_threshold_days=rng.randint(2, 7),
            long_rental_discount_percent=rng.randint(0, 90),
            customer_discount_percent=rng.randint(0, 90),
        )
        discounted = pricing.quote_window(starts, ends, rates, deposits, discount_only)
        assert 0 <= discounted["rental_cents"] <= plain
        assert discounted["weekend_uplift_cents"] == 0
        uplift_only = pricing.PricingRule(weekend_uplift_percent=rng.randint(0, 200))
        uplifted = pricing.quote_window(starts, ends, rates, deposits, uplift_only)
        assert uplifted["rental_cents"] >= plain
        assert uplifted["discount_cents"] == 0
    # Each knob is monotonic on its own: more discount never costs
    # more, more uplift never costs less.
    for _ in range(200):
        starts, ends, rates, deposits = _random_quote_inputs(rng)
        by_discount = [
            pricing.quote_window(
                starts,
                ends,
                rates,
                deposits,
                pricing.PricingRule(customer_discount_percent=percent),
            )["rental_cents"]
            for percent in range(0, 91, 5)
        ]
        assert by_discount == sorted(by_discount, reverse=True)
        by_uplift = [
            pricing.quote_window(
                starts,
                ends,
                rates,
                deposits,
                pricing.PricingRule(weekend_uplift_percent=percent),
            )["rental_cents"]
            for percent in range(0, 201, 10)
        ]
        assert by_uplift == sorted(by_uplift)


# ---------------------------------------------------------------------------
# Booking availability under random demand
# ---------------------------------------------------------------------------


@pytest.fixture()
def fleet() -> Store:
    store = Store.open(":memory:")
    registry.add_depot(store, "tester", "MAIN", "Main depot")
    registry.add_category(store, "tester", "TOOLS", "Tools")
    customers.add_customer(store, "tester", "CUST-1", "Alpha Builders")
    customers.add_customer(store, "tester", "CUST-2", "Beta Sites")
    for index in range(3):
        registry.add_asset(
            store,
            "tester",
            f"ASSET-{index}",
            f"Asset {index}",
            "TOOLS",
            "MAIN",
            daily_rate_cents=10000,
            deposit_cents=50000,
            replacement_cents=900000,
        )
    return store


def test_confirmed_windows_never_overlap_under_random_attempts(fleet: Store) -> None:
    rng = random.Random(271828)
    confirmed: dict[str, list[tuple[datetime, datetime]]] = {
        f"ASSET-{index}": [] for index in range(3)
    }
    successes = 0
    refusals = 0
    for _ in range(240):
        code = f"ASSET-{rng.randint(0, 2)}"
        customer = rng.choice(("CUST-1", "CUST-2"))
        starts = BASE + timedelta(hours=rng.randint(0, 24 * 14))
        ends = starts + timedelta(hours=rng.randint(1, 96))
        draft = bookings.create_reservation(
            fleet, "tester", customer, starts, ends, asset_codes=[code]
        )
        try:
            bookings.confirm_reservation(fleet, "tester", int(draft["id"]))
        except ConflictError:
            refusals += 1
            # A refused confirmation must be a genuine clash with an
            # already-confirmed window, never a spurious refusal.
            assert any(
                overlaps(starts, ends, held_start, held_end)
                for held_start, held_end in confirmed[code]
            ), (code, starts, ends)
            continue
        successes += 1
        # The new window must clear every window confirmed before it.
        for held_start, held_end in confirmed[code]:
            assert not overlaps(starts, ends, held_start, held_end), (code, starts, ends)
        confirmed[code].append((starts, ends))
    # The random demand really exercised both outcomes; a run that
    # confirmed or refused everything would prove nothing.
    assert successes >= 20
    assert refusals >= 20
    # The database agrees with the tracked windows: every confirmed
    # reservation in the store is pairwise clear per asset.
    rows = fleet.fetch_all(
        "SELECT a.code AS asset_code, r.starts_at, r.ends_at "
        "FROM reservations AS r "
        "JOIN reservation_lines AS rl ON rl.reservation_id = r.id "
        "JOIN assets AS a ON a.id = rl.asset_id "
        "WHERE r.status IN ('confirmed', 'fulfilled') ORDER BY a.code, r.starts_at"
    )
    assert len(rows) == successes
    by_asset: dict[str, list[tuple[datetime, datetime]]] = {}
    for row in rows:
        window = (parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"])))
        for held_start, held_end in by_asset.get(str(row["asset_code"]), []):
            assert not overlaps(window[0], window[1], held_start, held_end)
        by_asset.setdefault(str(row["asset_code"]), []).append(window)
