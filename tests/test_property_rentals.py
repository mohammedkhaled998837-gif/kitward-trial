"""Property tests for rental lifecycle invariants under seeded cases.

Distinct from the booking laws (quote, overlap, snapshot) and the
ledger laws (settlement arithmetic), these pin the life of a rental
itself, exactly and never approximately:

- the late law: billable late days past the two-hour grace, at the
  summed snapshotted line rates, with the boundary exact to the
  second for every day count;
- the lifecycle law: a fixed-seed random sequence of book, confirm,
  check out, extend, return, pay and deposit-refund operations is
  checked after every single operation against an in-test model, so
  statuses, due instants, charge lists, balances, custody and the
  audit count must match to the row;
- the extension law: extra days are cumulative from the reservation
  start, so splitting one extension into many small ones (free grace
  steps included) charges exactly what the single jump charges, and
  a hire that already spent its grace bills on the first second.

The refusal, credit, return, custody and listing laws live in the
companion test_property_rentals2, which imports the shared seed
helpers and snapshot proof defined here.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from typing import Any

from conftest import (
    START,
    audit_count,
    balance_cents,
    charge_pairs,
    ensure_depot_category,
    insert_asset,
    insert_customer,
    insert_reservation,
    raises_code,
    stamp,
)
from kitward import bookings, extensions, ledger, rentals, turnaround
from kitward.errors import ConflictError, StateError, ValidationError
from kitward.store import Store

UTC = timezone.utc
DAY = timedelta(days=1)
GRACE = timedelta(hours=2)
DAY_SECONDS = 24 * 60 * 60
GRACE_SECONDS = 2 * 60 * 60


def expected_late_days(due: datetime, returned: datetime) -> int:
    """Late days from first principles: grace first, then whole days."""
    elapsed = int((returned - due).total_seconds())
    if elapsed <= GRACE_SECONDS:
        return 0
    return -(-(elapsed - GRACE_SECONDS) // DAY_SECONDS)


def expected_billable_days(starts: datetime, ends: datetime) -> int:
    """Billable days from first principles: grace, then whole days."""
    elapsed = int((ends - starts).total_seconds())
    return max(-(-(elapsed - GRACE_SECONDS) // DAY_SECONDS), 1)


def make_asset(store: Store, code: str, rate: int, **kwargs: Any) -> int:
    depot_id, category_id = ensure_depot_category(store)
    return insert_asset(
        store, code, depot_id, category_id, daily_rate_cents=rate, deposit_cents=0, **kwargs
    )


def make_rental(
    store: Store,
    actor: str,
    *,
    customer_code: str = "CUST-1",
    lines: list[tuple[int, int]],
    starts: datetime = START,
    ends: datetime = START + 2 * DAY,
    quoted_cents: int = 40_000,
    deposit_held_cents: int = 0,
    checked_out_at: datetime | None = None,
) -> dict[str, Any]:
    """One confirmed reservation checked out, via raw seed rows."""
    customer = store.fetch_one("SELECT id FROM customers WHERE code = ?", (customer_code,))
    customer_id = insert_customer(store, customer_code) if customer is None else int(customer["id"])
    reservation_id = insert_reservation(
        store,
        customer_id,
        lines,
        starts_at=stamp(starts),
        ends_at=stamp(ends),
        quoted_cents=quoted_cents,
    )
    return rentals.checkout(
        store, actor, reservation_id, checked_out_at or starts, deposit_held_cents
    )


def snapshot(store: Store) -> tuple[Any, ...]:
    """Every table a rental mutation may touch, for refusal proofs."""
    return (
        audit_count(store),
        store.fetch_all("SELECT * FROM rentals ORDER BY id"),
        store.fetch_all("SELECT * FROM reservations ORDER BY id"),
        store.fetch_all("SELECT * FROM charges ORDER BY id"),
        store.fetch_all("SELECT * FROM payments ORDER BY id"),
        store.fetch_all("SELECT id, status, meter_hours FROM assets ORDER BY id"),
    )


# ---------------------------------------------------------------------------
# The late law
# ---------------------------------------------------------------------------


def test_late_boundary_is_exact_for_every_day_count(store: Store, actor: str) -> None:
    insert_customer(store, "CUST-1")
    due = START + 2 * DAY
    case = 0
    for days in range(0, 21):
        for offset, billed in (
            (GRACE + days * DAY - timedelta(seconds=1), days),
            (GRACE + days * DAY, days),
            (GRACE + days * DAY + timedelta(seconds=1), days + 1),
        ):
            case += 1
            rate = 1_000 + 37 * case  # a distinct rate proves the multiplier
            asset = make_asset(store, f"LATE-{case:03d}", rate)
            rental = make_rental(
                store, actor, lines=[(asset, rate)], ends=due, quoted_cents=2 * rate
            )
            returned = rentals.return_rental(store, actor, int(rental["id"]), due + offset)
            assert returned["late_days"] == billed, (days, offset)
            assert returned["late_days"] == expected_late_days(due, due + offset)
            expected = [("rental", 2 * rate)]
            if billed:
                expected.append(("late", billed * rate))
            statement = ledger.rental_statement(store, int(rental["id"]))
            assert charge_pairs(statement["charges"]) == expected, (days, offset)
    # Returning early, exactly at due, or inside grace never bills,
    # however far before due the equipment comes back.
    for offset in (-DAY, -timedelta(seconds=1), timedelta(0), GRACE):
        case += 1
        asset = make_asset(store, f"LATE-{case:03d}", 5_000)
        rental = make_rental(store, actor, lines=[(asset, 5_000)], ends=due, quoted_cents=10_000)
        returned = rentals.return_rental(store, actor, int(rental["id"]), due + offset)
        assert returned["late_days"] == 0
        assert charge_pairs(ledger.rental_statement(store, int(rental["id"]))["charges"]) == [
            ("rental", 10_000)
        ]


def test_late_charge_uses_summed_snapshot_rates(store: Store, actor: str) -> None:
    rng = random.Random(20260203)
    insert_customer(store, "CUST-1")
    for case in range(30):
        rates = [rng.randint(1, 90_000) for _ in range(rng.randint(1, 4))]
        lines = [
            (make_asset(store, f"SUM-{case:02d}-{index}", rate), rate)
            for index, rate in enumerate(rates)
        ]
        due = START + rng.randint(1, 9) * DAY
        quoted = rng.randint(0, 500_000)
        rental = make_rental(store, actor, lines=lines, ends=due, quoted_cents=quoted)
        # Repricing the register after checkout rewrites nothing: the
        # late day is priced from the lines as snapshotted.
        with store.transaction() as conn:
            conn.execute("UPDATE assets SET daily_rate_cents = daily_rate_cents + 111")
        returned_at = due + timedelta(seconds=rng.randint(-DAY_SECONDS, 12 * DAY_SECONDS))
        returned = rentals.return_rental(store, actor, int(rental["id"]), returned_at)
        days = expected_late_days(due, returned_at)
        assert returned["late_days"] == days, case
        expected = [("rental", quoted)]
        if days:
            expected.append(("late", days * sum(rates)))
        assert charge_pairs(ledger.rental_statement(store, int(rental["id"]))["charges"]) == (
            expected
        ), case
        with store.transaction() as conn:
            conn.execute("UPDATE assets SET daily_rate_cents = daily_rate_cents - 111")


# ---------------------------------------------------------------------------
# The lifecycle law under random operations
# ---------------------------------------------------------------------------

FLEET = {"GEN-1": 10_000, "GEN-2": 15_000, "DRILL-1": 4_000, "SAW-1": 2_500}
CUSTOMERS = ("CUST-1", "CUST-2")


class RentalModel:
    """Rental lifecycle state the store must reproduce after each op."""

    def __init__(self) -> None:
        self.rentals: dict[int, dict[str, Any]] = {}
        self.balances: dict[str, int] = dict.fromkeys(CUSTOMERS, 0)
        self.audit = 0
        # Next free booking start per asset, so confirmations in the
        # walk are never refused for overlap the model did not plan.
        self.cursor: dict[str, datetime] = dict.fromkeys(FLEET, START)
        # Every confirmed booking window, for extension clash checks.
        self.bookings: list[dict[str, Any]] = []

    def check(self, store: Store, step: int) -> None:
        listed = rentals.list_rentals(store)
        assert [int(row["id"]) for row in listed] == [
            rental_id
            for rental_id, _ in sorted(
                self.rentals.items(), key=lambda item: (item[1]["due"], item[0])
            )
        ], step
        for row in listed:
            model = self.rentals[int(row["id"])]
            assert row["status"] == model["status"], step
            assert row["due_at"] == stamp(model["due"]), step
            assert row["customer_code"] == model["customer"], step
            assert int(row["deposit_held_cents"]) == model["deposit"], step
            if model["status"] == "returned":
                assert row["returned_at"] == stamp(model["returned"]), step
                assert model["returned"] >= model["checked_out"], step
            else:
                assert row["returned_at"] is None, step
            # The reservation window and the rental due instant are
            # one fact stated twice; they never drift apart.
            reservation = store.fetch_one(
                "SELECT status, ends_at FROM reservations WHERE id = ?",
                (row["reservation_id"],),
            )
            assert reservation is not None
            assert reservation["status"] == "fulfilled", step
            assert reservation["ends_at"] == stamp(model["due"]), step
            statement = ledger.rental_statement(store, int(row["id"]))
            assert charge_pairs(statement["charges"]) == model["charges"], step
            assert statement["charges_cents"] == sum(amount for _, amount in model["charges"])
            assert statement["payments_cents"] == model["settled"], step
            assert statement["balance_cents"] == (statement["charges_cents"] - model["settled"]), (
                step
            )
            assert statement["deposit_refunded_cents"] == model["refunded"], step
            assert 0 <= model["refunded"] <= model["deposit"], step
        for code in CUSTOMERS:
            assert balance_cents(store, code) == self.balances[code], (step, code)
        assert audit_count(store) == self.audit, step
        # No asset is ever out on two rentals at once.
        out_assets = [
            asset
            for model in self.rentals.values()
            if model["status"] == "out"
            for asset in model["assets"]
        ]
        assert len(out_assets) == len(set(out_assets)), step
        # The overdue listing at a probe instant is exact and strict.
        probe = START + timedelta(days=step % 45)
        overdue = [int(row["id"]) for row in rentals.list_rentals(store, overdue_as_of=probe)]
        assert overdue == [
            rental_id
            for rental_id, model in sorted(
                self.rentals.items(), key=lambda item: (item[1]["due"], item[0])
            )
            if model["status"] == "out" and model["due"] < probe
        ], step


def test_random_rental_lifecycle_matches_the_model(store: Store, actor: str) -> None:
    depot_id, category_id = ensure_depot_category(store)
    for code, rate in FLEET.items():
        insert_asset(store, code, depot_id, category_id, daily_rate_cents=rate, deposit_cents=0)
    for code in CUSTOMERS:
        insert_customer(store, code)
    rng = random.Random(481516)
    model = RentalModel()
    counters = dict.fromkeys(("booked", "extended", "returned", "paid", "refunded", "refused"), 0)

    def book_and_check_out(step: int) -> None:
        # Only assets physically on the shelf can be checked out; an
        # asset still out would refuse at the counter.
        busy = {
            asset
            for entry in model.rentals.values()
            if entry["status"] == "out"
            for asset in entry["assets"]
        }
        free = [asset for asset in sorted(FLEET) if asset not in busy]
        assets = rng.sample(free, rng.randint(1, min(3, len(free))))
        starts = max(model.cursor[asset] for asset in assets)
        starts += timedelta(hours=rng.randint(0, 48))
        ends = starts + timedelta(hours=rng.randint(5, 120))
        customer = rng.choice(CUSTOMERS)
        draft = bookings.create_reservation(
            store, actor, customer, starts, ends, asset_codes=assets
        )
        bookings.confirm_reservation(store, actor, int(draft["id"]))
        model.audit += 2
        model.bookings.append(
            {"id": int(draft["id"]), "assets": assets, "starts": starts, "ends": ends}
        )
        for asset in assets:
            model.cursor[asset] = ends + timedelta(hours=1)
        deposit = rng.choice([0, 1, 5_000, 25_000, 70_000])
        checked_out = starts + timedelta(hours=rng.randint(0, 2))
        if checked_out >= ends:
            checked_out = starts
        rental = rentals.checkout(store, actor, int(draft["id"]), checked_out, deposit)
        model.audit += 1
        quoted = int(draft["quoted_cents"])
        assert quoted == expected_billable_days(starts, ends) * sum(FLEET[a] for a in assets)
        model.rentals[int(rental["id"])] = {
            "reservation_id": int(draft["id"]),
            "customer": customer,
            "assets": assets,
            "daily": sum(FLEET[a] for a in assets),
            "starts": starts,
            "due": ends,
            "checked_out": checked_out,
            "returned": None,
            "status": "out",
            "deposit": deposit,
            "refunded": 0,
            "settled": 0,
            "charges": [("rental", quoted)],
        }
        model.balances[customer] += quoted
        counters["booked"] += 1

    for step in range(320):
        out_ids = [rid for rid, m in model.rentals.items() if m["status"] == "out"]
        returned_ids = [rid for rid, m in model.rentals.items() if m["status"] == "returned"]
        roll = rng.random()
        busy = {
            asset
            for entry in model.rentals.values()
            if entry["status"] == "out"
            for asset in entry["assets"]
        }
        if (roll < 0.34 or not model.rentals) and len(busy) < len(FLEET):
            book_and_check_out(step)
        elif roll < 0.52 and out_ids:
            rental_id = rng.choice(out_ids)
            entry = model.rentals[rental_id]
            new_due = entry["due"] + timedelta(
                seconds=rng.choice([1, 3600, GRACE_SECONDS, GRACE_SECONDS + 1, DAY_SECONDS])
                + rng.randint(0, 3) * DAY_SECONDS
            )
            # Any other booking on a line asset overlapping the
            # extension window [due, new_due) refuses the move.
            clash = any(
                booking["id"] != entry["reservation_id"]
                and set(booking["assets"]) & set(entry["assets"])
                and booking["starts"] < new_due
                and entry["due"] < booking["ends"]
                for booking in model.bookings
            )
            quote = extensions.quote_extension(store, rental_id, new_due)
            extra = expected_billable_days(entry["starts"], new_due) - expected_billable_days(
                entry["starts"], entry["due"]
            )
            assert quote["extra_days"] == extra, step
            assert quote["charge_cents"] == extra * entry["daily"], step
            assert quote["available"] is not clash, step
            if clash:
                before = snapshot(store)
                with raises_code(ConflictError, "booking_conflict"):
                    extensions.extend_rental(store, actor, rental_id, new_due)
                assert snapshot(store) == before, step
                counters["refused"] += 1
            else:
                extended = extensions.extend_rental(store, actor, rental_id, new_due)
                assert extended["extension"]["charge_cents"] == extra * entry["daily"], step
                model.audit += 1
                if extra:
                    entry["charges"].append(("rental", extra * entry["daily"]))
                    model.balances[entry["customer"]] += extra * entry["daily"]
                entry["due"] = new_due
                for booking in model.bookings:
                    if booking["id"] == entry["reservation_id"]:
                        booking["ends"] = new_due
                for asset in entry["assets"]:
                    model.cursor[asset] = max(model.cursor[asset], new_due + timedelta(hours=1))
                counters["extended"] += 1
        elif roll < 0.74 and out_ids:
            rental_id = rng.choice(out_ids)
            entry = model.rentals[rental_id]
            returned_at = entry["due"] + timedelta(
                seconds=rng.randint(-2 * DAY_SECONDS, 6 * DAY_SECONDS)
            )
            if returned_at < entry["checked_out"]:
                returned_at = entry["checked_out"]
            damage = rng.choice([0, 0, 1, 7_500, 60_000])
            cleaning = rng.choice([0, 0, 2_500])
            result = rentals.return_rental(store, actor, rental_id, returned_at, damage, cleaning)
            # The return itself plus one turnaround.queue audit row per
            # returned asset (turnaround is part of the return now),
            # and the operator marks each ready before it can rehire.
            model.audit += 1 + len(entry["assets"])
            for asset in entry["assets"]:
                turnaround.mark_ready(store, actor, asset, at=returned_at)
                model.audit += 1
            days = expected_late_days(entry["due"], returned_at)
            assert result["late_days"] == days, step
            added: list[tuple[str, int]] = []
            if days:
                added.append(("late", days * entry["daily"]))
            if damage:
                added.append(("damage", damage))
            if cleaning:
                added.append(("cleaning", cleaning))
            assert charge_pairs(result["charges_added"]) == added, step
            entry["charges"].extend(added)
            model.balances[entry["customer"]] += sum(amount for _, amount in added)
            entry["status"] = "returned"
            entry["returned"] = returned_at
            counters["returned"] += 1
        elif roll < 0.86 and model.rentals:
            rental_id = rng.choice(sorted(model.rentals))
            entry = model.rentals[rental_id]
            amount = rng.randint(1, 80_000)
            ledger.record_payment(store, actor, entry["customer"], amount, rental_id=rental_id)
            model.audit += 1
            entry["settled"] += amount
            model.balances[entry["customer"]] -= amount
            counters["paid"] += 1
        elif roll < 0.95 and returned_ids:
            rental_id = rng.choice(returned_ids)
            entry = model.rentals[rental_id]
            remaining = entry["deposit"] - entry["refunded"]
            if remaining == 0:
                before = snapshot(store)
                with raises_code(ConflictError, "deposit_exceeded"):
                    ledger.refund_deposit(store, actor, rental_id, 1)
                assert snapshot(store) == before, step
                counters["refused"] += 1
            else:
                amount = rng.randint(1, remaining)
                refund = ledger.refund_deposit(store, actor, rental_id, amount)
                model.audit += 1
                entry["refunded"] += amount
                assert refund["deposit_refunded_cents"] == entry["refunded"], step
                assert refund["deposit_remaining_cents"] == remaining - amount, step
                counters["refunded"] += 1
        else:
            # A second return, a second checkout and an extension of
            # a returned rental are all refused without a trace.
            before = snapshot(store)
            if returned_ids:
                rental_id = rng.choice(returned_ids)
                with raises_code(StateError, "not_out"):
                    rentals.return_rental(store, actor, rental_id, START + 90 * DAY)
                with raises_code(StateError, "not_out"):
                    extensions.extend_rental(store, actor, rental_id, START + 91 * DAY)
            if model.rentals:
                rental_id = rng.choice(sorted(model.rentals))
                row = store.fetch_one(
                    "SELECT reservation_id FROM rentals WHERE id = ?", (rental_id,)
                )
                assert row is not None
                reservation_id = int(row["reservation_id"])
                with raises_code(StateError, "not_confirmed"):
                    rentals.checkout(store, actor, reservation_id, START)
            assert snapshot(store) == before, step
            counters["refused"] += 1
        model.check(store, step)

    # Every path of the walk was really exercised, not just sampled.
    assert counters["booked"] >= 50, counters
    assert counters["extended"] >= 50, counters
    assert counters["returned"] >= 50, counters
    assert counters["paid"] >= 50, counters
    assert counters["refunded"] >= 3, counters
    assert counters["refused"] >= 5, counters


# ---------------------------------------------------------------------------
# The extension law
# ---------------------------------------------------------------------------


def test_extension_split_charges_exactly_the_single_jump(store: Store, actor: str) -> None:
    rng = random.Random(777)
    insert_customer(store, "CUST-1")
    for case in range(25):
        rate = rng.randint(1, 60_000)
        starts = START + case * 40 * DAY
        hire_hours = rng.choice([5, 24, 26, 48, 50, 72, 100])
        due = starts + timedelta(hours=hire_hours)
        quoted = expected_billable_days(starts, due) * rate
        jump_asset = make_asset(store, f"JUMP-{case:02d}", rate)
        step_asset = make_asset(store, f"STEP-{case:02d}", rate)
        jump = make_rental(
            store,
            actor,
            lines=[(jump_asset, rate)],
            starts=starts,
            ends=due,
            quoted_cents=quoted,
        )
        stepped = make_rental(
            store,
            actor,
            lines=[(step_asset, rate)],
            starts=starts,
            ends=due,
            quoted_cents=quoted,
        )
        final_due = due + timedelta(seconds=rng.randint(1, 6 * DAY_SECONDS))
        extra = expected_billable_days(starts, final_due) - expected_billable_days(starts, due)
        # The quote prices the jump exactly and writes nothing.
        before = snapshot(store)
        quote = extensions.quote_extension(store, int(jump["id"]), final_due)
        assert quote["extra_days"] == extra, case
        assert quote["charge_cents"] == extra * rate, case
        assert quote["available"] is True, case
        assert snapshot(store) == before, case
        jumped = extensions.extend_rental(store, actor, int(jump["id"]), final_due)
        assert jumped["extension"]["charge_cents"] == extra * rate, case
        # The same move in small steps, free grace steps included,
        # charges the same total: grace cannot be re-spent.
        steps = rng.randint(2, 6)
        total_seconds = int((final_due - due).total_seconds())
        cuts = sorted(rng.randint(1, total_seconds - 1) for _ in range(steps - 1))
        paid = 0
        for cut in [*cuts, total_seconds]:
            moved = extensions.extend_rental(
                store, actor, int(stepped["id"]), due + timedelta(seconds=cut)
            )
            paid += int(moved["extension"]["charge_cents"])
        assert paid == extra * rate, case
        for rental in (jump, stepped):
            statement = ledger.rental_statement(store, int(rental["id"]))
            assert statement["due_at"] == stamp(final_due), case
            assert statement["charges_cents"] == quoted + extra * rate, case


def test_extension_grace_spent_and_unspent_boundaries(store: Store, actor: str) -> None:
    insert_customer(store, "CUST-1")
    # A whole-day hire has its grace unspent: extending to due+grace
    # is free, one second past bills a whole day.
    asset = make_asset(store, "GRACE-1", 10_000)
    rental = make_rental(
        store, actor, lines=[(asset, 10_000)], ends=START + DAY, quoted_cents=10_000
    )
    free = extensions.extend_rental(store, actor, int(rental["id"]), START + DAY + GRACE)
    assert free["extension"]["extra_days"] == 0
    assert free["extension"]["charge"] is None
    billed = extensions.extend_rental(
        store, actor, int(rental["id"]), START + DAY + GRACE + timedelta(seconds=1)
    )
    assert billed["extension"]["extra_days"] == 1
    assert billed["extension"]["charge_cents"] == 10_000
    # A 26-hour hire already spent the grace on its one billed day:
    # the first second of extension bills the next day.
    asset = make_asset(store, "GRACE-2", 10_000)
    rental = make_rental(
        store,
        actor,
        lines=[(asset, 10_000)],
        ends=START + timedelta(hours=26),
        quoted_cents=10_000,
    )
    billed = extensions.extend_rental(
        store, actor, int(rental["id"]), START + timedelta(hours=26, seconds=1)
    )
    assert billed["extension"]["extra_days"] == 1
    assert billed["extension"]["charge_cents"] == 10_000
    # A due instant that does not move forward is refused typed,
    # by quote and extend alike, without a trace.
    before = snapshot(store)
    for target in (START + timedelta(hours=26, seconds=1), START):
        with raises_code(ValidationError, "bad_window"):
            extensions.quote_extension(store, int(rental["id"]), target)
        with raises_code(ValidationError, "bad_window"):
            extensions.extend_rental(store, actor, int(rental["id"]), target)
    assert snapshot(store) == before
