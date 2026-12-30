"""Property tests for booking invariants under seeded random cases.

Four laws are exercised exactly, never approximately:

- the quote law: a window bills whole days with a two-hour grace on
  the last day, the rental is days times the summed daily rates, and
  the deposit is the summed deposits however long the hire runs;
- the half-open law: two confirmed bookings for one asset clash
  exactly when their windows overlap, touching windows never clash,
  and the availability search agrees with confirmation either way;
- the state law: a fixed-seed random sequence of create, confirm,
  cancel, expire and availability operations is checked after every
  single operation against an in-test model, so statuses, the audit
  count and the no-overlap invariant must match to the row;
- the snapshot law: a reservation keeps the rates and deposits it
  was quoted at, in code order, whatever order they were named in
  and whatever the register says afterwards.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets

from __future__ import annotations

import random
from datetime import datetime, timedelta
from itertools import pairwise

import pytest

from conftest import START, audit_count, insert_asset, raises_code, seed_fleet
from kitward import bookings, pricing
from kitward.errors import ConflictError, StateError, ValidationError
from kitward.store import Store

DAY_SECONDS = 24 * 60 * 60
GRACE_SECONDS = 2 * 60 * 60

# The seeded fleet's register figures, restated so the snapshot law
# can predict every line without reading the register back.
FLEET_RATES = {"GEN-1": 10000, "GEN-2": 15000, "DRILL-1": 4000, "SAW-1": 2500}
FLEET_DEPOSITS = {"GEN-1": 50000, "GEN-2": 75000, "DRILL-1": 20000, "SAW-1": 10000}


def expected_days(elapsed_seconds: int) -> int:
    """Billable days from first principles: grace, then whole days."""
    past_grace = elapsed_seconds - GRACE_SECONDS
    days = -(-past_grace // DAY_SECONDS)
    return max(days, 1)


def overlaps(
    first_start: datetime, first_end: datetime, second_start: datetime, second_end: datetime
) -> bool:
    """Half-open overlap: touching at an endpoint is not an overlap."""
    return first_start < second_end and second_start < first_end


# ---------------------------------------------------------------------------
# The quote law
# ---------------------------------------------------------------------------


def test_quote_window_matches_the_day_and_grace_law() -> None:
    rng = random.Random(20260202)
    for _ in range(3000):
        elapsed = rng.randint(1, 40 * DAY_SECONDS)
        rates = [rng.randint(0, 200_000) for _ in range(rng.randint(1, 5))]
        deposits = [rng.randint(0, 500_000) for _ in rates]
        result = pricing.quote_window(START, START + timedelta(seconds=elapsed), rates, deposits)
        days = expected_days(elapsed)
        assert result == {
            "days": days,
            "rental_cents": days * sum(rates),
            "deposit_cents": sum(deposits),
        }, (elapsed, rates, deposits)


def test_grace_boundary_is_exact_for_every_day_count() -> None:
    for days in range(1, 31):
        at_grace = days * DAY_SECONDS + GRACE_SECONDS
        for elapsed, billed in (
            (at_grace - 1, days),
            (at_grace, days),
            (at_grace + 1, days + 1),
        ):
            result = pricing.quote_window(START, START + timedelta(seconds=elapsed), [12345], [999])
            assert result["days"] == billed, (days, elapsed)
            assert result["rental_cents"] == billed * 12345
            assert result["deposit_cents"] == 999
    # The shortest possible window still bills one whole day.
    shortest = pricing.quote_window(START, START + timedelta(seconds=1), [12345], [999])
    assert shortest == {"days": 1, "rental_cents": 12345, "deposit_cents": 999}


def test_extending_a_window_never_lowers_the_quote() -> None:
    rng = random.Random(1357)
    for _ in range(1000):
        elapsed = rng.randint(1, 20 * DAY_SECONDS)
        extension = rng.randint(0, 5 * DAY_SECONDS)
        rates = [rng.randint(1, 100_000) for _ in range(rng.randint(1, 4))]
        deposits = [rng.randint(0, 100_000) for _ in rates]
        before = pricing.quote_window(START, START + timedelta(seconds=elapsed), rates, deposits)
        after = pricing.quote_window(
            START, START + timedelta(seconds=elapsed + extension), rates, deposits
        )
        assert after["days"] >= before["days"]
        # The rental moves in whole summed-rate steps, never part-days,
        # and the deposit is untouched by the longer hire.
        assert after["rental_cents"] - before["rental_cents"] == (
            after["days"] - before["days"]
        ) * sum(rates)
        assert after["deposit_cents"] == before["deposit_cents"] == sum(deposits)


# ---------------------------------------------------------------------------
# The half-open law
# ---------------------------------------------------------------------------


def test_confirmation_and_availability_agree_on_overlap(store: Store, actor: str) -> None:
    seed_fleet(store)
    rng = random.Random(2468)
    expected_audit = 0
    for case in range(80):
        code = f"PROP-{case:03d}"
        insert_asset(
            store,
            code,
            1,
            1,
            daily_rate_cents=rng.randint(1, 50_000),
            deposit_cents=rng.randint(0, 50_000),
        )
        first_start = START + timedelta(hours=rng.randint(-72, 72))
        first_hours = rng.randint(1, 96)
        first_end = first_start + timedelta(hours=first_hours)
        # Bias the second start onto the exact touching boundaries,
        # where a closed-interval bug would show up first.
        delta = rng.choice(
            [
                -first_hours - 1,
                -first_hours,
                -1,
                0,
                1,
                first_hours - 1,
                first_hours,
                first_hours + 1,
                rng.randint(-120, 120),
            ]
        )
        second_start = first_start + timedelta(hours=delta)
        second_end = second_start + timedelta(hours=rng.randint(1, 96))
        clash = overlaps(first_start, first_end, second_start, second_end)

        first = bookings.create_reservation(
            store, actor, "CUST-1", first_start, first_end, asset_codes=[code]
        )
        second = bookings.create_reservation(
            store, actor, "CUST-2", second_start, second_end, asset_codes=[code]
        )
        expected_audit += 2
        bookings.confirm_reservation(store, actor, int(first["id"]))
        expected_audit += 1

        # A draft blocks nothing; the confirmed first booking hides
        # the asset from the second window exactly when they overlap.
        available = {
            str(asset["code"])
            for asset in bookings.find_available_assets(store, second_start, second_end)
        }
        assert (code in available) is not clash, (case, delta, first_hours)

        if clash:
            with raises_code(ConflictError, "booking_conflict"):
                bookings.confirm_reservation(store, actor, int(second["id"]))
            assert bookings.get_reservation(store, int(second["id"]))["status"] == "draft"
        else:
            confirmed = bookings.confirm_reservation(store, actor, int(second["id"]))
            assert confirmed["status"] == "confirmed"
            expected_audit += 1

        # Cancelling the first booking releases the asset completely:
        # a refused second draft then confirms over the same window.
        bookings.cancel_reservation(store, actor, int(first["id"]))
        expected_audit += 1
        if clash:
            confirmed = bookings.confirm_reservation(store, actor, int(second["id"]))
            assert confirmed["status"] == "confirmed"
            expected_audit += 1
        assert audit_count(store) == expected_audit, case


# ---------------------------------------------------------------------------
# The state law under random operations
# ---------------------------------------------------------------------------


class BookingModel:
    """Reservation statuses and windows the store must reproduce."""

    def __init__(self) -> None:
        self.records: dict[int, dict[str, object]] = {}
        self.audit = 0

    def confirmed_clash(self, asset: str, starts: datetime, ends: datetime) -> bool:
        return any(
            record["status"] == "confirmed"
            and record["asset"] == asset
            and overlaps(
                record["starts"],  # type: ignore[arg-type]
                record["ends"],  # type: ignore[arg-type]
                starts,
                ends,
            )
            for record in self.records.values()
        )

    def check(self, store: Store) -> None:
        listed = {
            int(reservation["id"]): str(reservation["status"])
            for reservation in bookings.list_reservations(store)
        }
        modelled = {
            reservation_id: str(record["status"]) for reservation_id, record in self.records.items()
        }
        assert listed == modelled
        assert audit_count(store) == self.audit
        # No asset ever carries two overlapping confirmed bookings.
        by_asset: dict[str, list[tuple[datetime, datetime]]] = {}
        for record in self.records.values():
            if record["status"] == "confirmed":
                by_asset.setdefault(str(record["asset"]), []).append(
                    (record["starts"], record["ends"])  # type: ignore[arg-type]
                )
        for windows in by_asset.values():
            windows.sort()
            for (_, earlier_end), (later_start, _) in pairwise(windows):
                assert earlier_end <= later_start


def test_random_booking_operations_match_the_model(store: Store, actor: str) -> None:
    seed_fleet(store)
    rng = random.Random(97531)
    model = BookingModel()
    assets = sorted(FLEET_RATES)

    for step in range(240):
        roll = rng.random()
        if roll < 0.55 or not model.records:
            asset = rng.choice(assets)
            starts = START + timedelta(hours=rng.randint(-48, 240))
            ends = starts + timedelta(hours=rng.randint(1, 96))
            draft = bookings.create_reservation(
                store,
                actor,
                rng.choice(["CUST-1", "CUST-2"]),
                starts,
                ends,
                asset_codes=[asset],
            )
            reservation_id = int(draft["id"])
            model.records[reservation_id] = {
                "asset": asset,
                "starts": starts,
                "ends": ends,
                "status": "draft",
            }
            model.audit += 1
            # The quote is exact for the named asset and window.
            days = expected_days(int((ends - starts).total_seconds()))
            assert draft["quoted_cents"] == days * FLEET_RATES[asset], step
            assert draft["deposit_cents"] == FLEET_DEPOSITS[asset], step
            if model.confirmed_clash(asset, starts, ends):
                with raises_code(ConflictError, "booking_conflict"):
                    bookings.confirm_reservation(store, actor, reservation_id)
            else:
                bookings.confirm_reservation(store, actor, reservation_id)
                model.records[reservation_id]["status"] = "confirmed"
                model.audit += 1
        elif roll < 0.75:
            reservation_id = rng.choice(sorted(model.records))
            status = str(model.records[reservation_id]["status"])
            if status in ("draft", "confirmed"):
                cancelled = bookings.cancel_reservation(store, actor, reservation_id)
                assert cancelled["status"] == "cancelled", step
                model.records[reservation_id]["status"] = "cancelled"
                model.audit += 1
            else:
                with raises_code(StateError, "bad_transition"):
                    bookings.cancel_reservation(store, actor, reservation_id)
        elif roll < 0.85:
            now = START + timedelta(hours=rng.randint(-24, 336))
            stale = [
                reservation_id
                for reservation_id, record in model.records.items()
                if record["status"] in ("draft", "confirmed") and record["ends"] <= now  # type: ignore[operator]
            ]
            assert bookings.expire_reservations(store, actor, now) == len(stale), step
            for reservation_id in stale:
                model.records[reservation_id]["status"] = "expired"
            model.audit += len(stale)
        else:
            starts = START + timedelta(hours=rng.randint(-48, 240))
            ends = starts + timedelta(hours=rng.randint(1, 96))
            expected = [asset for asset in assets if not model.confirmed_clash(asset, starts, ends)]
            found = [
                str(asset["code"]) for asset in bookings.find_available_assets(store, starts, ends)
            ]
            assert found == expected, step
        model.check(store)


# ---------------------------------------------------------------------------
# The snapshot law
# ---------------------------------------------------------------------------


def test_reservation_snapshots_survive_register_changes(store: Store, actor: str) -> None:
    seed_fleet(store)
    rng = random.Random(8642)
    codes = sorted(FLEET_RATES)
    for case in range(40):
        named = rng.sample(codes, rng.randint(1, len(codes)))
        shuffled = named[:]
        rng.shuffle(shuffled)
        starts = START + timedelta(hours=rng.randint(0, 240))
        elapsed = rng.randint(1, 10 * DAY_SECONDS)
        ends = starts + timedelta(seconds=elapsed)
        draft = bookings.create_reservation(
            store, actor, "CUST-1", starts, ends, asset_codes=shuffled
        )
        days = expected_days(elapsed)
        assert draft["quoted_cents"] == days * sum(FLEET_RATES[code] for code in named)
        assert draft["deposit_cents"] == sum(FLEET_DEPOSITS[code] for code in named)
        # Lines come back in code order with the register figures of
        # the moment, whatever order the assets were named in.
        assert draft["lines"] == [
            {
                "asset_code": code,
                "daily_rate_cents": FLEET_RATES[code],
                "deposit_cents": FLEET_DEPOSITS[code],
            }
            for code in sorted(named)
        ], case

        # Repricing the whole register afterwards rewrites nothing
        # already quoted; only a fresh draft sees the new figures.
        with store.transaction() as conn:
            conn.execute(
                "UPDATE assets SET daily_rate_cents = daily_rate_cents + 777, "
                "deposit_cents = deposit_cents + 333"
            )
        reread = bookings.get_reservation(store, int(draft["id"]))
        assert reread["quoted_cents"] == draft["quoted_cents"]
        assert reread["deposit_cents"] == draft["deposit_cents"]
        assert reread["lines"] == draft["lines"]
        with store.transaction() as conn:
            conn.execute(
                "UPDATE assets SET daily_rate_cents = daily_rate_cents - 777, "
                "deposit_cents = deposit_cents - 333"
            )


def test_duplicate_selection_is_refused_without_a_trace(store: Store, actor: str) -> None:
    seed_fleet(store)
    rng = random.Random(1123)
    codes = sorted(FLEET_RATES)
    for _ in range(40):
        named = rng.sample(codes, rng.randint(1, len(codes)))
        duplicated = [*named, rng.choice(named)]
        rng.shuffle(duplicated)
        before_audit = audit_count(store)
        before_count = len(bookings.list_reservations(store))
        with raises_code(ValidationError, "duplicate_asset"):
            bookings.create_reservation(
                store,
                actor,
                "CUST-1",
                START,
                START + timedelta(days=1),
                asset_codes=duplicated,
            )
        assert audit_count(store) == before_audit
        assert len(bookings.list_reservations(store)) == before_count


@pytest.mark.parametrize("elapsed", [1, GRACE_SECONDS, DAY_SECONDS, DAY_SECONDS + 1])
def test_short_windows_always_bill_one_day(elapsed: int) -> None:
    result = pricing.quote_window(
        START, START + timedelta(seconds=elapsed), [2500, 4000], [10000, 20000]
    )
    assert result == {"days": 1, "rental_cents": 6500, "deposit_cents": 30000}
