"""Property tests for rental refusals, custody and listing laws.

Companion to test_property_rentals (late, lifecycle and extension
laws), split at the refusal seam; the shared seed helpers and the
snapshot proof live there and are imported, never restated:

- the refusal law: every checkout/return refusal is typed and
  leaves rentals, charges, payments, reservations and audit
  byte-for-byte as they were, while the credit limit admits its
  exact boundary and refuses one cent past it;
- the return law: charges land in late, damage, cleaning order,
  zero amounts add no row, and the meter may stay level or advance
  but never retreat;
- the custody law: deposit held and refunded never move the
  settlement balance, partial refunds sum exactly to the held
  amount, and one cent past it is refused without a trace;
- the listing law: rentals list in due order, status and overdue
  filters are exact (overdue is strict), and listing writes nothing.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets

from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Any

from conftest import (
    START,
    OffsetlessTz,
    balance_cents,
    charge_pairs,
    insert_customer,
    insert_depot,
    insert_reservation,
    insert_transfer,
    raises_code,
    stamp,
)
from kitward import ledger, rentals
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store
from test_property_rentals import (
    DAY,
    DAY_SECONDS,
    expected_late_days,
    make_asset,
    make_rental,
    snapshot,
)

# ---------------------------------------------------------------------------
# The refusal law and the credit boundary
# ---------------------------------------------------------------------------


def test_checkout_refusals_leave_no_trace(store: Store, actor: str) -> None:
    customer_id = insert_customer(store, "CUST-1")
    insert_customer(store, "CUST-BAD", blocked=1)
    asset = make_asset(store, "REF-1", 10_000)
    ends = START + 2 * DAY

    def reservation(
        lines: list[tuple[int, int]],
        *,
        customer: int = customer_id,
        status: str = "confirmed",
        quoted: int = 20_000,
    ) -> int:
        return insert_reservation(
            store,
            customer,
            lines,
            starts_at=stamp(START),
            ends_at=stamp(ends),
            status=status,
            quoted_cents=quoted,
        )

    draft = reservation([(asset, 10_000)], status="draft")
    cancelled = reservation([(asset, 10_000)], status="cancelled")
    blocked_row = store.fetch_one("SELECT id FROM customers WHERE code = 'CUST-BAD'")
    assert blocked_row is not None
    blocked = reservation([(asset, 10_000)], customer=int(blocked_row["id"]))
    empty = reservation([])
    good = reservation([(asset, 10_000)])
    naive = datetime(2026, 2, 2, 9, 0)
    cases: list[tuple[type[Exception], str, tuple[Any, ...]]] = [
        (StateError, "not_confirmed", (draft, START)),
        (StateError, "not_confirmed", (cancelled, START)),
        (StateError, "customer_blocked", (blocked, START)),
        (StateError, "empty_selection", (empty, START)),
        (ValidationError, "checkout_after_end", (good, ends)),
        (ValidationError, "checkout_after_end", (good, ends + timedelta(seconds=1))),
        (NotFoundError, "not_found", (999_999, START)),
        (ValidationError, "bad_time", (good, naive)),
        (ValidationError, "bad_time", (good, naive.replace(tzinfo=OffsetlessTz()))),
        (ValidationError, "bad_time", (good, START + timedelta(microseconds=1))),
        (ValidationError, "bad_money", (good, START, -1)),
        (ValidationError, "bad_money", (good, START, 10**5000)),
        (ValidationError, "bad_int", (True, START)),
    ]
    for error, code, args in cases:
        before = snapshot(store)
        with raises_code(error, code):
            rentals.checkout(store, actor, *args)
        assert snapshot(store) == before, code
    # An unavailable or in-transit asset refuses at the counter too.
    for status in ("maintenance", "retired", "lost"):
        other = make_asset(store, f"REF-{status}", 10_000, status=status)
        target = reservation([(other, 10_000)])
        before = snapshot(store)
        with raises_code(StateError, "asset_unavailable"):
            rentals.checkout(store, actor, target, START)
        assert snapshot(store) == before, status
    moving = make_asset(store, "REF-MOVE", 10_000)
    other_depot = insert_depot(store, "DEP-2")
    insert_transfer(
        store,
        moving,
        START - DAY,
        START + DAY,
        "in_transit",
        from_depot_id=1,
        to_depot_id=other_depot,
    )
    target = reservation([(moving, 10_000)])
    before = snapshot(store)
    with raises_code(StateError, "asset_in_transit"):
        rentals.checkout(store, actor, target, START)
    assert snapshot(store) == before
    # The good reservation still checks out cleanly afterwards, and
    # a second checkout of it (or of a rival for the same asset
    # while it is out) refuses without a trace.
    rental = rentals.checkout(store, actor, good, START, 5_000)
    rival = reservation([(asset, 10_000)])
    for target_id, code in ((good, "not_confirmed"), (rival, "asset_unavailable")):
        before = snapshot(store)
        with raises_code(StateError, code):
            rentals.checkout(store, actor, target_id, START)
        assert snapshot(store) == before, code
    assert balance_cents(store) == 20_000
    assert int(rental["deposit_held_cents"]) == 5_000


def test_credit_limit_boundary_is_exact(store: Store, actor: str) -> None:
    rng = random.Random(4242)
    for case in range(20):
        quoted = rng.randint(1, 200_000)
        deposit = rng.randint(0, quoted)
        existing = rng.randint(0, 50_000)
        limit = existing + quoted - deposit
        code = f"LIM-{case:02d}"
        customer_id = insert_customer(store, code, credit_limit_cents=limit)
        asset = make_asset(store, f"LIM-A-{case:02d}", 10_000)
        if existing:
            # An earlier settled-in-part hire leaves the balance the
            # limit arithmetic must count.
            earlier = make_rental(
                store,
                actor,
                customer_code=code,
                lines=[(asset, 10_000)],
                quoted_cents=existing,
                ends=START + DAY,
            )
            rentals.return_rental(store, actor, int(earlier["id"]), START + DAY)
            asset = make_asset(store, f"LIM-B-{case:02d}", 10_000)
        reservation_id = insert_reservation(
            store,
            customer_id,
            [(asset, 10_000)],
            starts_at=stamp(START),
            ends_at=stamp(START + 2 * DAY),
            quoted_cents=quoted,
        )
        # One cent less deposit projects one cent over the limit.
        if deposit > 0:
            before = snapshot(store)
            with raises_code(ConflictError, "credit_limit"):
                rentals.checkout(store, actor, reservation_id, START, deposit - 1)
            assert snapshot(store) == before, case
        # The exact boundary passes, and the balance lands on it
        # plus the deposit held in custody beside it.
        rental = rentals.checkout(store, actor, reservation_id, START, deposit)
        assert int(rental["deposit_held_cents"]) == deposit, case
        assert balance_cents(store, code) == existing + quoted, case
        assert balance_cents(store, code) - deposit == limit, case
    # A zero limit means no limit, however large the quote.
    customer_id = insert_customer(store, "LIM-FREE", credit_limit_cents=0)
    asset = make_asset(store, "LIM-FREE-A", 10_000)
    reservation_id = insert_reservation(
        store,
        customer_id,
        [(asset, 10_000)],
        starts_at=stamp(START),
        ends_at=stamp(START + DAY),
        quoted_cents=10**12,
    )
    rentals.checkout(store, actor, reservation_id, START, 0)
    assert balance_cents(store, "LIM-FREE") == 10**12


# ---------------------------------------------------------------------------
# Return composition and the meter law
# ---------------------------------------------------------------------------


def test_return_charge_composition_is_exact(store: Store, actor: str) -> None:
    rng = random.Random(90210)
    insert_customer(store, "CUST-1")
    for case in range(40):
        rates = [rng.randint(1, 50_000) for _ in range(rng.randint(1, 3))]
        lines = [
            (make_asset(store, f"RET-{case:02d}-{index}", rate), rate)
            for index, rate in enumerate(rates)
        ]
        due = START + rng.randint(1, 5) * DAY
        quoted = rng.randint(0, 300_000)
        deposit = rng.choice([0, 10_000])
        rental = make_rental(
            store,
            actor,
            lines=lines,
            ends=due,
            quoted_cents=quoted,
            deposit_held_cents=deposit,
        )
        damage = rng.choice([0, 0, 1, 999, 45_000])
        cleaning = rng.choice([0, 0, 1, 3_333])
        returned_at = due + timedelta(seconds=rng.randint(-DAY_SECONDS, 8 * DAY_SECONDS))
        result = rentals.return_rental(
            store,
            actor,
            int(rental["id"]),
            returned_at,
            damage,
            cleaning,
            note="yard note" if case % 3 == 0 else "",
        )
        days = expected_late_days(due, returned_at)
        added: list[tuple[str, int]] = []
        if days:
            added.append(("late", days * sum(rates)))
        if damage:
            added.append(("damage", damage))
        if cleaning:
            added.append(("cleaning", cleaning))
        # Charges land in late, damage, cleaning order, zero amounts
        # add no row, and the statement is quote plus exactly these.
        assert charge_pairs(result["charges_added"]) == added, case
        statement = ledger.rental_statement(store, int(rental["id"]))
        assert charge_pairs(statement["charges"]) == [("rental", quoted), *added], case
        assert statement["balance_cents"] == quoted + sum(a for _, a in added), case
        assert result["status"] == "returned", case
        assert result["returned_at"] == stamp(returned_at), case
        if damage and case % 3 == 0:
            notes = {str(c["kind"]): str(c["note"]) for c in statement["charges"]}
            assert notes["damage"] == "yard note", case
    # Every refusal flavour leaves the out rental untouched.
    asset = make_asset(store, "RET-REF", 10_000, meter_hours=500)
    rental = make_rental(store, actor, lines=[(asset, 10_000)], quoted_cents=20_000)
    rental_id = int(rental["id"])
    cases: list[tuple[type[Exception], str, tuple[Any, ...], dict[str, Any]]] = [
        (ValidationError, "return_before_checkout", (START - timedelta(seconds=1),), {}),
        (ValidationError, "bad_money", (START, -1), {}),
        (ValidationError, "bad_money", (START, 0, 10**5000), {}),
        (ValidationError, "bad_text", (START,), {"note": None}),
        (ValidationError, "bad_time", (datetime(2026, 2, 3, 9, 0),), {}),
        (ValidationError, "meter_backwards", (START,), {"meter_hours": 499}),
        (ValidationError, "bad_int", (START,), {"meter_hours": -1}),
    ]
    for error, code, args, kwargs in cases:
        before = snapshot(store)
        with raises_code(error, code):
            rentals.return_rental(store, actor, rental_id, *args, **kwargs)
        assert snapshot(store) == before, code
    before = snapshot(store)
    with raises_code(NotFoundError, "not_found"):
        rentals.return_rental(store, actor, 999_999, START)
    assert snapshot(store) == before
    # The meter may stay level or advance, never retreat; the asset
    # register carries exactly the accepted reading.
    rentals.return_rental(store, actor, rental_id, START + DAY, meter_hours=500)
    row = store.fetch_one("SELECT meter_hours FROM assets WHERE id = ?", (asset,))
    assert row is not None and int(row["meter_hours"]) == 500
    asset = make_asset(store, "RET-METER", 10_000, meter_hours=10)
    rental = make_rental(store, actor, lines=[(asset, 10_000)], quoted_cents=20_000)
    rentals.return_rental(store, actor, int(rental["id"]), START + DAY, meter_hours=9_999)
    row = store.fetch_one("SELECT meter_hours FROM assets WHERE id = ?", (asset,))
    assert row is not None and int(row["meter_hours"]) == 9_999
    # A meter reading on a multi-asset rental is ambiguous: refused.
    first = make_asset(store, "RET-M1", 10_000)
    second = make_asset(store, "RET-M2", 10_000)
    rental = make_rental(
        store, actor, lines=[(first, 10_000), (second, 10_000)], quoted_cents=40_000
    )
    before = snapshot(store)
    with raises_code(ValidationError, "meter_needs_single_asset"):
        rentals.return_rental(store, actor, int(rental["id"]), START, meter_hours=1)
    assert snapshot(store) == before


# ---------------------------------------------------------------------------
# The custody law
# ---------------------------------------------------------------------------


def test_deposit_custody_never_moves_the_balance(store: Store, actor: str) -> None:
    rng = random.Random(31337)
    insert_customer(store, "CUST-1")
    for case in range(25):
        held = rng.choice([0, 1, 100, 25_000, 90_000])
        quoted = rng.randint(0, 100_000)
        asset = make_asset(store, f"CUSTODY-{case:02d}", 10_000)
        rental = make_rental(
            store,
            actor,
            lines=[(asset, 10_000)],
            quoted_cents=quoted,
            deposit_held_cents=held,
        )
        rental_id = int(rental["id"])
        # The deposit row exists exactly when money was held.
        statement = ledger.rental_statement(store, rental_id)
        assert charge_pairs(statement["payments"]) == ([("deposit", held)] if held else [])
        assert statement["payments_cents"] == 0
        # Custody is not settlement: the full quote is owed, and the
        # deposit cannot be handed back while the kit is still out.
        assert balance_cents(store) == sum(
            ledger.rental_statement(store, int(row["id"]))["balance_cents"]
            for row in rentals.list_rentals(store)
        ), case
        if held:
            before = snapshot(store)
            with raises_code(StateError, "not_returned"):
                ledger.refund_deposit(store, actor, rental_id, 1)
            assert snapshot(store) == before, case
        rentals.return_rental(store, actor, rental_id, START + 2 * DAY)
        balance_before = balance_cents(store)
        refunded = 0
        while refunded < held:
            amount = rng.randint(1, held - refunded)
            refund = ledger.refund_deposit(store, actor, rental_id, amount)
            refunded += amount
            assert refund["deposit_refunded_cents"] == refunded, case
            assert refund["deposit_remaining_cents"] == held - refunded, case
            assert balance_cents(store) == balance_before, case
        statement = ledger.rental_statement(store, rental_id)
        assert statement["deposit_refunded_cents"] == held, case
        assert statement["balance_cents"] == quoted, case
        # One cent past the held amount, and non-positive amounts,
        # are refused without a trace.
        for amount, error, code in (
            (1, ConflictError, "deposit_exceeded"),
            (0, ValidationError, "bad_money"),
            (-5, ValidationError, "bad_money"),
            (10**5000, ValidationError, "bad_money"),
        ):
            before = snapshot(store)
            with raises_code(error, code):
                ledger.refund_deposit(store, actor, rental_id, amount)
            assert snapshot(store) == before, (case, amount)


# ---------------------------------------------------------------------------
# The listing law
# ---------------------------------------------------------------------------


def test_listing_order_filters_and_overdue_are_exact(store: Store, actor: str) -> None:
    rng = random.Random(60606)
    insert_customer(store, "CUST-1")
    insert_customer(store, "CUST-2")
    model: list[dict[str, Any]] = []
    for case in range(30):
        asset = make_asset(store, f"LIST-{case:02d}", 10_000)
        starts = START + rng.randint(0, 20) * DAY
        due = starts + rng.randint(1, 6) * DAY
        rental = make_rental(
            store,
            actor,
            customer_code=rng.choice(["CUST-1", "CUST-2"]),
            lines=[(asset, 10_000)],
            starts=starts,
            ends=due,
            quoted_cents=10_000,
            checked_out_at=starts,
        )
        status = "out"
        if rng.random() < 0.5:
            rentals.return_rental(store, actor, int(rental["id"]), due)
            status = "returned"
        model.append({"id": int(rental["id"]), "due": due, "status": status})
    ordered = [entry["id"] for entry in sorted(model, key=lambda e: (e["due"], e["id"]))]
    before = snapshot(store)
    assert [int(row["id"]) for row in rentals.list_rentals(store)] == ordered
    for status in ("out", "returned"):
        assert [int(row["id"]) for row in rentals.list_rentals(store, status=status)] == [
            entry["id"]
            for entry in sorted(model, key=lambda e: (e["due"], e["id"]))
            if entry["status"] == status
        ], status
    # Overdue is strict: due exactly at the probe is not overdue,
    # one second later it is, and returned rentals never appear.
    for entry in model:
        for probe, expected in (
            (entry["due"], False),
            (entry["due"] + timedelta(seconds=1), entry["status"] == "out"),
        ):
            found = {int(row["id"]) for row in rentals.list_rentals(store, overdue_as_of=probe)}
            assert (entry["id"] in found) is expected, (entry, probe)
            assert found == {
                other["id"] for other in model if other["status"] == "out" and other["due"] < probe
            }, probe
    # Combined filters intersect, and listing writes nothing.
    probe = START + 10 * DAY
    assert [
        int(row["id"]) for row in rentals.list_rentals(store, status="out", overdue_as_of=probe)
    ] == [
        entry["id"]
        for entry in sorted(model, key=lambda e: (e["due"], e["id"]))
        if entry["status"] == "out" and entry["due"] < probe
    ]
    assert rentals.list_rentals(store, status="returned", overdue_as_of=probe) == []
    assert snapshot(store) == before
    for bad_status in ("overdue", "", "OUT", 10**5000):
        with raises_code(ValidationError, "bad_choice"):
            rentals.list_rentals(store, status=bad_status)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_time"):
        rentals.list_rentals(store, overdue_as_of=datetime(2026, 2, 2, 9, 0))
    assert snapshot(store) == before
