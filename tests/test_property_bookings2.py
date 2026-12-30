"""Deeper property tests for booking invariants, exact throughout.

The first property suite pins the plain quote, half-open overlap, the
random state machine and rate snapshots. This suite pins the laws
around them:

- the selection law: naming a kit, naming its members, and naming a
  kit beside extra assets are the same selection whenever they expand
  to the same assets, in any order; a selection that names one asset
  twice, an empty kit, or an unknown code is refused with no trace;
- the pricing-rule law: weekend uplift counts billable blocks that
  start on a UTC weekend day, discounts stack sequentially with
  half-up rounding at each step, the deposit is never adjusted, and
  the stored quote is the breakdown total;
- the blocker law: confirmation and availability agree for every
  blocker kind and status -- confirmed/fulfilled reservations,
  scheduled/in-progress maintenance, planned/in-transit transfers and
  unbookable asset statuses block exactly on overlap, touching never
  blocks, and every other status blocks nothing;
- the atomicity law: one blocked asset in a multi-asset draft refuses
  the whole confirmation, leaving status and audit untouched, and
  depot-filtered availability is the exact depot slice.

The listing, expiry, instant and blocked-customer laws live in the
companion suite test_property_bookings3, which imports the shared
fleet figures and snapshot helper defined here.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

from conftest import (
    START,
    audit_count,
    insert_asset,
    insert_maintenance,
    insert_reservation,
    insert_transfer,
    raises_code,
    seed_fleet,
    set_asset_status,
    stamp,
)
from kitward import bookings, pricing
from kitward.errors import ConflictError, NotFoundError, ValidationError
from kitward.store import Store

DAY_SECONDS = 24 * 60 * 60
GRACE_SECONDS = 2 * 60 * 60

FLEET_RATES = {"GEN-1": 10000, "GEN-2": 15000, "DRILL-1": 4000, "SAW-1": 2500}
FLEET_DEPOSITS = {"GEN-1": 50000, "GEN-2": 75000, "DRILL-1": 20000, "SAW-1": 10000}
FLEET_DEPOTS = {"GEN-1": "NORTH", "GEN-2": "NORTH", "DRILL-1": "SOUTH", "SAW-1": "SOUTH"}


def expected_days(elapsed_seconds: int) -> int:
    """Billable days from first principles: grace, then whole days."""
    return max(-(-(elapsed_seconds - GRACE_SECONDS) // DAY_SECONDS), 1)


def snapshot(store: Store) -> tuple[int, int, int]:
    """(reservations, lines, audit rows): the no-trace yardstick."""
    reservations = store.fetch_one("SELECT COUNT(*) AS n FROM reservations")
    lines = store.fetch_one("SELECT COUNT(*) AS n FROM reservation_lines")
    assert reservations is not None and lines is not None
    return int(reservations["n"]), int(lines["n"]), audit_count(store)


def percent_model(cents: int, percent: int) -> int:
    """Percent of a non-negative amount, rounded half up, exactly."""
    return (cents * percent + 50) // 100


# ---------------------------------------------------------------------------
# The selection law
# ---------------------------------------------------------------------------

# Each entry: two ways to name the same expanded selection.
EQUIVALENT_SELECTIONS = [
    (([], ["KIT-A"]), (["GEN-1", "DRILL-1"], [])),
    (([], ["KIT-B"]), (["DRILL-1", "GEN-2"], [])),
    ((["SAW-1"], ["KIT-A"]), (["GEN-1", "DRILL-1", "SAW-1"], [])),
    ((["GEN-2", "SAW-1"], ["KIT-A"]), (["GEN-1", "GEN-2", "DRILL-1", "SAW-1"], [])),
    ((["SAW-1"], []), (["SAW-1"], [])),
]


def test_equivalent_selections_quote_identically(store: Store, actor: str) -> None:
    seed_fleet(store, kits=True)
    rng = random.Random(20260203)
    for case in range(60):
        (assets_a, kits_a), (assets_b, kits_b) = rng.choice(EQUIVALENT_SELECTIONS)
        assets_a, assets_b = assets_a[:], assets_b[:]
        rng.shuffle(assets_a)
        rng.shuffle(assets_b)
        starts = START + timedelta(hours=rng.randint(-96, 480))
        elapsed = rng.randint(1, 12 * DAY_SECONDS)
        ends = starts + timedelta(seconds=elapsed)
        first = bookings.create_reservation(
            store, actor, "CUST-1", starts, ends, asset_codes=assets_a, kit_codes=kits_a
        )
        second = bookings.create_reservation(
            store, actor, "CUST-1", starts, ends, asset_codes=assets_b, kit_codes=kits_b
        )
        # Same expansion: same lines in code order, same money, and
        # the money is the day law over the expanded register figures.
        assert first["lines"] == second["lines"], case
        assert first["quoted_cents"] == second["quoted_cents"], case
        assert first["deposit_cents"] == second["deposit_cents"], case
        codes = [str(line["asset_code"]) for line in first["lines"]]
        assert codes == sorted(codes), case
        days = expected_days(elapsed)
        assert first["quoted_cents"] == days * sum(FLEET_RATES[code] for code in codes), case
        assert first["deposit_cents"] == sum(FLEET_DEPOSITS[code] for code in codes), case
        assert first["starts_at"] == second["starts_at"] == stamp(starts), case
        assert first["ends_at"] == second["ends_at"] == stamp(ends), case


def test_bad_selections_are_refused_without_a_trace(store: Store, actor: str) -> None:
    seed_fleet(store, kits=True)
    ends = START + timedelta(days=2)
    refusals = [
        # One asset twice: directly, through a kit, through two kits
        # sharing the drill, and a kit named twice.
        (["GEN-1"], ["KIT-A"], ValidationError, "duplicate_asset"),
        (["DRILL-1"], ["KIT-B"], ValidationError, "duplicate_asset"),
        ([], ["KIT-A", "KIT-B"], ValidationError, "duplicate_asset"),
        ([], ["KIT-A", "KIT-A"], ValidationError, "duplicate_asset"),
        (["SAW-1", "SAW-1"], [], ValidationError, "duplicate_asset"),
        # Nothing selected, an empty kit, and unknown codes.
        ([], [], ValidationError, "empty_selection"),
        (None, None, ValidationError, "empty_selection"),
        ([], ["KIT-EMPTY"], ValidationError, "empty_kit"),
        (["NOPE-1"], [], NotFoundError, "not_found"),
        ([], ["KIT-NOPE"], NotFoundError, "not_found"),
        (["GEN-1", "NOPE-1"], [], NotFoundError, "not_found"),
    ]
    for assets, kits, error, code in refusals:
        before = snapshot(store)
        with raises_code(error, code):
            bookings.create_reservation(
                store, actor, "CUST-1", START, ends, asset_codes=assets, kit_codes=kits
            )
        assert snapshot(store) == before, (assets, kits)
    before = snapshot(store)
    with raises_code(NotFoundError, "not_found"):
        bookings.create_reservation(store, actor, "CUST-NOPE", START, ends, asset_codes=["GEN-1"])
    assert snapshot(store) == before


# ---------------------------------------------------------------------------
# The pricing-rule law
# ---------------------------------------------------------------------------


def pricing_model(
    starts: datetime,
    elapsed_seconds: int,
    rates: list[int],
    deposits: list[int],
    rule: pricing.PricingRule,
) -> dict[str, object]:
    """The breakdown from first principles, step by step."""
    days = expected_days(elapsed_seconds)
    daily_total = sum(rates)
    base = days * daily_total
    weekend_days = sum(
        1
        for offset in range(days)
        if (starts.astimezone(timezone.utc) + timedelta(days=offset)).weekday() >= 5
    )
    uplift = weekend_days * percent_model(daily_total, rule.weekend_uplift_percent)
    subtotal = base + uplift
    threshold = rule.long_rental_threshold_days
    long_discount = (
        percent_model(subtotal, rule.long_rental_discount_percent)
        if threshold is not None and days >= threshold
        else 0
    )
    customer_discount = percent_model(subtotal - long_discount, rule.customer_discount_percent)
    breakdown: dict[str, object] = {
        "days": days,
        "base_cents": base,
        "weekend_uplift_cents": uplift,
        "discount_cents": long_discount + customer_discount,
        "rental_cents": max(0, subtotal - long_discount - customer_discount),
        "deposit_cents": sum(deposits),
    }
    if rule.weekend_uplift_percent:
        # An uplift names which days it priced (pricing.py): this
        # model enters no shop weekend, so the named limit is stated.
        breakdown["weekend_definition"] = (
            "Saturday and Sunday in UTC (named limit: name your shop "
            "weekend days and timezone, or the wrong days may be priced)"
        )
    return breakdown


def test_pricing_rule_matches_the_sequential_model() -> None:
    rng = random.Random(424242)
    for case in range(2000):
        # Starts scattered over weekdays and hours so weekend blocks
        # fall in every position relative to the hire.
        starts = START + timedelta(days=rng.randint(-30, 30), hours=rng.randint(0, 23))
        elapsed = rng.randint(1, 21 * DAY_SECONDS)
        rates = [rng.randint(0, 99_999) for _ in range(rng.randint(1, 4))]
        deposits = [rng.randint(0, 99_999) for _ in rates]
        rule = pricing.PricingRule(
            weekend_uplift_percent=rng.choice([0, 1, 7, 25, 50, 199, 200]),
            long_rental_threshold_days=rng.choice([None, 2, 3, 7, 14, 30]),
            long_rental_discount_percent=rng.choice([0, 1, 10, 33, 90]),
            customer_discount_percent=rng.choice([0, 1, 5, 17, 90]),
        )
        result = pricing.quote_window(
            starts, starts + timedelta(seconds=elapsed), rates, deposits, rule=rule
        )
        assert result == pricing_model(starts, elapsed, rates, deposits, rule), case


def test_pricing_rule_quote_is_stored_whole(store: Store, actor: str) -> None:
    seed_fleet(store, kits=True)
    rng = random.Random(777)
    for case in range(40):
        starts = START + timedelta(days=rng.randint(0, 13), hours=rng.randint(0, 23))
        elapsed = rng.randint(1, 10 * DAY_SECONDS)
        ends = starts + timedelta(seconds=elapsed)
        rule = pricing.PricingRule(
            weekend_uplift_percent=rng.choice([0, 20, 50]),
            long_rental_threshold_days=rng.choice([None, 3, 5]),
            long_rental_discount_percent=rng.choice([0, 10, 25]),
            customer_discount_percent=rng.choice([0, 5, 15]),
        )
        draft = bookings.create_reservation(
            store, actor, "CUST-1", starts, ends, kit_codes=["KIT-A"], pricing_rule=rule
        )
        expected = pricing_model(
            starts,
            elapsed,
            [FLEET_RATES["GEN-1"], FLEET_RATES["DRILL-1"]],
            [FLEET_DEPOSITS["GEN-1"], FLEET_DEPOSITS["DRILL-1"]],
            rule,
        )
        # Creation reports the breakdown; the stored quote is its
        # total and the deposit is the plain sum, never adjusted.
        for field in (
            "days",
            "base_cents",
            "weekend_uplift_cents",
            "discount_cents",
            "rental_cents",
        ):
            assert draft[field] == expected[field], (case, field)
        assert draft["quoted_cents"] == expected["rental_cents"], case
        assert draft["deposit_cents"] == expected["deposit_cents"], case
        # Lines still snapshot the plain register figures, and a
        # later read carries the authoritative total only.
        assert draft["lines"] == [
            {"asset_code": "DRILL-1", "daily_rate_cents": 4000, "deposit_cents": 20000},
            {"asset_code": "GEN-1", "daily_rate_cents": 10000, "deposit_cents": 50000},
        ], case
        reread = bookings.get_reservation(store, int(draft["id"]))
        assert reread["quoted_cents"] == expected["rental_cents"], case
        assert "base_cents" not in reread and "discount_cents" not in reread, case


# ---------------------------------------------------------------------------
# The blocker law
# ---------------------------------------------------------------------------

BLOCKING = {
    "reservation": {"confirmed", "fulfilled"},
    "maintenance": {"scheduled", "in_progress"},
    "transfer": {"planned", "in_transit"},
}
STATUSES = {
    "reservation": ["draft", "confirmed", "cancelled", "fulfilled", "expired"],
    "maintenance": ["scheduled", "in_progress", "done", "cancelled"],
    "transfer": ["planned", "in_transit", "received", "cancelled"],
}
# Blocker windows against a draft window of [START, START + 48h):
# touching before, overlapping the start, inside, overlapping the
# end, and touching after. Only the middle three overlap.
BLOCKER_WINDOWS = [(-48, 0), (-1, 1), (1, 2), (47, 49), (48, 96)]
OVERLAPPING = [False, True, True, True, False]


def test_every_blocker_kind_and_status_agrees(store: Store, actor: str) -> None:
    seed_fleet(store)
    case = 0
    for kind, statuses in STATUSES.items():
        for status in statuses:
            for (offset_start, offset_end), overlaps in zip(
                BLOCKER_WINDOWS, OVERLAPPING, strict=True
            ):
                case += 1
                code = f"BLK-{case:03d}"
                asset_id = insert_asset(store, code, 1, 1)
                draft = bookings.create_reservation(
                    store,
                    actor,
                    "CUST-1",
                    START,
                    START + timedelta(hours=48),
                    asset_codes=[code],
                )
                blocker_start = START + timedelta(hours=offset_start)
                blocker_end = START + timedelta(hours=offset_end)
                if kind == "reservation":
                    insert_reservation(
                        store,
                        2,
                        [(asset_id, 10000)],
                        starts_at=stamp(blocker_start),
                        ends_at=stamp(blocker_end),
                        status=status,
                        quoted_cents=10000,
                    )
                elif kind == "maintenance":
                    insert_maintenance(store, asset_id, blocker_start, blocker_end, status)
                else:
                    insert_transfer(store, asset_id, blocker_start, blocker_end, status)
                blocked = overlaps and status in BLOCKING[kind]
                available = {
                    str(asset["code"])
                    for asset in bookings.find_available_assets(
                        store, START, START + timedelta(hours=48)
                    )
                }
                assert (code in available) is not blocked, (kind, status, offset_start)
                before_audit = audit_count(store)
                if blocked:
                    with raises_code(ConflictError, "booking_conflict"):
                        bookings.confirm_reservation(store, actor, int(draft["id"]))
                    assert bookings.get_reservation(store, int(draft["id"]))["status"] == "draft"
                    assert audit_count(store) == before_audit, (kind, status, offset_start)
                else:
                    confirmed = bookings.confirm_reservation(store, actor, int(draft["id"]))
                    assert confirmed["status"] == "confirmed", (kind, status, offset_start)
                    assert audit_count(store) == before_audit + 1, (kind, status, offset_start)


def test_asset_status_blocks_confirmation_and_availability(store: Store, actor: str) -> None:
    seed_fleet(store)
    for index, status in enumerate(["available", "maintenance", "retired", "lost"]):
        code = f"AST-{index}"
        insert_asset(store, code, 1, 1)
        draft = bookings.create_reservation(
            store, actor, "CUST-1", START, START + timedelta(days=2), asset_codes=[code]
        )
        # The asset leaves service after drafting, as it can in life.
        set_asset_status(store, code, status)
        available = {
            str(asset["code"])
            for asset in bookings.find_available_assets(store, START, START + timedelta(days=2))
        }
        assert (code in available) is (status == "available"), status
        if status == "available":
            assert (
                bookings.confirm_reservation(store, actor, int(draft["id"]))["status"]
                == "confirmed"
            )
        else:
            before = snapshot(store)
            with raises_code(ConflictError, "booking_conflict"):
                bookings.confirm_reservation(store, actor, int(draft["id"]))
            assert snapshot(store) == before, status
            # Back in service, the same draft confirms untouched.
            set_asset_status(store, code, "available")
            assert (
                bookings.confirm_reservation(store, actor, int(draft["id"]))["status"]
                == "confirmed"
            )


# ---------------------------------------------------------------------------
# The atomicity law
# ---------------------------------------------------------------------------


def test_one_blocked_asset_refuses_the_whole_draft(store: Store, actor: str) -> None:
    seed_fleet(store, kits=True)
    rng = random.Random(31337)
    codes = sorted(FLEET_RATES)
    for case in range(30):
        named = rng.sample(codes, rng.randint(2, len(codes)))
        blocked_code = rng.choice(named)
        starts = START + timedelta(days=case * 10)
        ends = starts + timedelta(days=2)
        draft = bookings.create_reservation(store, actor, "CUST-1", starts, ends, asset_codes=named)
        holder_id: int | None = None
        maintenance_asset_id: int | None = None
        if case % 2 == 0:
            holder = bookings.create_reservation(
                store, actor, "CUST-2", starts, ends, asset_codes=[blocked_code]
            )
            bookings.confirm_reservation(store, actor, int(holder["id"]))
            holder_id = int(holder["id"])
        else:
            maintenance_asset_id = {"GEN-1": 1, "GEN-2": 2, "DRILL-1": 3, "SAW-1": 4}[blocked_code]
            insert_maintenance(store, maintenance_asset_id, starts, ends, "scheduled")

        # Availability hides exactly the blocked asset; the depot
        # slices are the same set cut by home depot.
        available = [
            str(asset["code"]) for asset in bookings.find_available_assets(store, starts, ends)
        ]
        assert available == [code for code in codes if code != blocked_code], case
        for depot in ("NORTH", "SOUTH"):
            sliced = [
                str(asset["code"])
                for asset in bookings.find_available_assets(store, starts, ends, depot_code=depot)
            ]
            assert sliced == [code for code in available if FLEET_DEPOTS[code] == depot], (
                case,
                depot,
            )
        before = snapshot(store)
        with raises_code(ConflictError, "booking_conflict"):
            bookings.confirm_reservation(store, actor, int(draft["id"]))
        # Nothing moved: still a draft, no audit row, lines intact.
        assert snapshot(store) == before, case
        assert bookings.get_reservation(store, int(draft["id"]))["status"] == "draft", case
        if holder_id is not None:
            bookings.cancel_reservation(store, actor, holder_id)
        else:
            with store.transaction() as conn:
                conn.execute(
                    "UPDATE maintenance_orders SET status = 'done' "
                    "WHERE asset_id = ? AND status = 'scheduled'",
                    (maintenance_asset_id,),
                )
        confirmed = bookings.confirm_reservation(store, actor, int(draft["id"]))
        assert confirmed["status"] == "confirmed", case
        # The confirmed draft now hides every asset it names.
        remaining = {
            str(asset["code"]) for asset in bookings.find_available_assets(store, starts, ends)
        }
        assert remaining == set(codes) - set(named), case
        bookings.cancel_reservation(store, actor, int(draft["id"]))
