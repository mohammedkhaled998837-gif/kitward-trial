"""Final batch, group A: the two return paths behave the same.

Numbers are Shaaban's, run by hand on 341bf4f: A and B out together,
A back alone; waiver cap 100.00 with damage 150.00 then 80.00 totalling
340.00 instead of 210.00; a rental closed by partial return leaving
turnaround_queue empty.
"""

from __future__ import annotations

from datetime import timedelta

from conftest import (
    balance_cents,
    ensure_depot_category,
    insert_asset,
    insert_customer,
    raises_code,
)
from kitward import bookings, partial_returns, rentals, reports, scan
from kitward.errors import StateError
from kitward.store import Store
from test_rentals import END, START


def two_out(store: Store, actor: str, *, waiver_percent: int | None = None) -> dict:
    """A-1 and B-1 out together: 25.00/day each, 50.00 deposit each.

    Two days quote 100.00; the deposit total (the waiver cap) is 100.00.
    """
    depot_id, category_id = ensure_depot_category(store)
    for code in ("A-1", "B-1"):
        insert_asset(
            store,
            code,
            depot_id,
            category_id,
            daily_rate_cents=2_500,
            deposit_cents=5_000,
        )
    insert_customer(store, "CUST-1")
    reservation = bookings.create_reservation(
        store,
        actor,
        "CUST-1",
        START,
        END,
        asset_codes=["A-1", "B-1"],
        damage_waiver_percent=waiver_percent,
    )
    assert reservation["quoted_cents"] == 10_000
    bookings.confirm_reservation(store, actor, reservation["id"])
    return rentals.checkout(store, actor, reservation["id"], START, deposit_held_cents=10_000)


def test_rescanning_already_returned_asset_refused_by_name(store: Store, actor: str) -> None:
    rental = two_out(store, actor)
    partial_returns.partial_return(store, actor, rental["id"], ["A-1"], END)
    # Scanning A-1 again must not close the rental while B-1 is out.
    with raises_code(StateError, "already_returned"):
        scan.scan_return(store, actor, "A-1", END)
    row = store.fetch_one("SELECT status FROM rentals WHERE id = ?", (rental["id"],))
    assert row is not None and row["status"] == "out"
    # The overdue report names only what is still out: B-1, not A-1.
    overdue = reports.overdue_rentals(store, END + timedelta(days=1))
    assert [row["asset_codes"] for row in overdue] == [["B-1"]]


def test_waiver_cap_once_per_rental_across_partial_and_final(store: Store, actor: str) -> None:
    rental = two_out(store, actor, waiver_percent=10)
    # Quoted 100.00 + waiver fee 10.00; cap is the 100.00 deposit total.
    first = partial_returns.partial_return(
        store, actor, rental["id"], ["A-1"], END, damage_cents=15_000
    )
    assert [(c["kind"], c["amount_cents"]) for c in first["charges_added"]] == [("damage", 10_000)]
    final = rentals.return_rental(store, actor, rental["id"], END, damage_cents=8_000)
    # The cap was spent on the partial return; the final 80.00 is absorbed.
    assert final["damage_charged_cents"] == 0
    assert final["damage_waived_cents"] == 8_000
    # 100.00 rental + 10.00 fee + 100.00 capped damage = 210.00, not 340.00.
    assert balance_cents(store) == 21_000


def test_partial_returns_queue_every_asset_for_turnaround(store: Store, actor: str) -> None:
    rental = two_out(store, actor)
    partial_returns.partial_return(store, actor, rental["id"], ["A-1"], END)
    queued = store.fetch_all(
        "SELECT a.code AS code FROM turnaround_queue q "
        "JOIN assets a ON a.id = q.asset_id WHERE q.ready_at IS NULL ORDER BY a.code"
    )
    assert [row["code"] for row in queued] == ["A-1"]
    last = partial_returns.partial_return(store, actor, rental["id"], ["B-1"], END)
    assert last["status"] == "returned"
    queued = store.fetch_all(
        "SELECT a.code AS code FROM turnaround_queue q "
        "JOIN assets a ON a.id = q.asset_id WHERE q.ready_at IS NULL ORDER BY a.code"
    )
    assert [row["code"] for row in queued] == ["A-1", "B-1"]
