"""Shared registry seeding for the analytics report worlds."""

from __future__ import annotations

from collections.abc import Sequence

from kitward.store import Store
from seeders import (
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_reservation,
    insert_returned_rental,
)


def seed_pair_registry(
    store: Store,
    second_category: str,
    *,
    east: int | None = None,
    west: bool = False,
    empty: bool = False,
) -> tuple[int, int, int, int, int | None]:
    """NORTH/SOUTH depots and POWER plus one category, in seed order.

    Optional EAST depot (``east`` is its active flag), WEST depot and
    EMPTY category keep the order the analytics worlds seed them in:
    depots first, then categories. Returns north, south, power, the
    second category and the EAST id (None when not seeded).
    """
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    east_id = insert_depot(store, "EAST", active=east) if east is not None else None
    if west:
        insert_depot(store, "WEST")
    power = insert_category(store, "POWER")
    second = insert_category(store, second_category)
    if empty:
        insert_category(store, "EMPTY")
    return north, south, power, second, east_id


def seed_single_registry(store: Store, customers: int) -> tuple[int, int, int, tuple[int, ...]]:
    """NORTH depot, POWER category, GEN-1 asset and CUST-1..N, in order."""
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category)
    seeded = tuple(insert_customer(store, f"CUST-{number}") for number in range(1, customers + 1))
    return depot, category, asset, seeded


def seed_returned_rentals(
    store: Store,
    rows: Sequence[tuple[int, int, Sequence[int], str, str, int]],
) -> None:
    """Seed returned rentals from one table.

    Each row is (rental_id, customer_id, asset_ids, checked_out_at,
    due_at, deposit_held_cents), inserted in table order.
    """
    for rental_id, customer_id, asset_ids, checked_out_at, due_at, deposit in rows:
        insert_returned_rental(
            store,
            rental_id,
            customer_id,
            asset_ids,
            checked_out_at=checked_out_at,
            due_at=due_at,
            deposit_held_cents=deposit,
        )


def seed_reservations(
    store: Store,
    rows: Sequence[
        tuple[int, Sequence[tuple[int, int]], str, str, int]
        | tuple[int, Sequence[tuple[int, int]], str, str, int, str]
    ],
) -> None:
    """Seed reservations from one table.

    Each row is (customer_id, lines, starts_at, ends_at, quoted_cents)
    with an optional status (confirmed unless given), inserted in
    table order; lines are (asset_id, rate).
    """
    for row in rows:
        customer_id, lines, starts_at, ends_at, quoted = row[:5]
        insert_reservation(
            store,
            customer_id,
            lines,
            starts_at=starts_at,
            ends_at=ends_at,
            status=row[5] if len(row) > 5 else "confirmed",
            quoted_cents=quoted,
        )
