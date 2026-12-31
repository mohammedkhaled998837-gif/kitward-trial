"""Shared category/depot trend worlds: one seeder per family, scope picks
only the empty/inactive register rows each report must still list."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from conftest import (
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_maintenance,
    insert_reservation,
    insert_still_out_hire,
    insert_transfer,
    seed_monthly_damage_hires,
)
from kitward.store import Store

__all__ = [
    "assert_worsening_rate_entry",
    "seed_invariant_registry",
    "seed_scoped_damage_world",
    "seed_scoped_utilization_world",
]

Scope = Literal["category", "depot"]


def _registry(
    store: Store,
    scope: Scope,
    *,
    east: bool = True,
    empty: str = "EMPTYCAT",
    empty_depot: bool = True,
) -> tuple[int, int, int, int, int]:
    """NORTH/SOUTH (+ inactive EAST) depots and POWER/TOOL categories, plus
    the empty scope row (EMPTYCAT category or EMPTY depot) in its old slot."""
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    east_id = insert_depot(store, "EAST", active=0) if east else 0
    if scope == "depot" and empty_depot:
        insert_depot(store, "EMPTY")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    if scope == "category":
        insert_category(store, empty)
    return north, south, east_id, power, tool


def seed_scoped_utilization_world(store: Store, scope: Scope, start: str, end: str) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    if scope == "depot":
        insert_depot(store, "EAST")
        insert_depot(store, "WEST", active=0)
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    if scope == "category":
        insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    drill = insert_asset(store, "DRILL-1", south, tool)
    saw = insert_asset(store, "SAW-1", south, tool)
    new = insert_asset(store, "NEW-1", north, power)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    future = insert_asset(store, "FUTURE-1", north, power)
    with store.transaction() as conn:
        conn.execute("UPDATE assets SET created_at = '2026-02-15T00:00:00Z' WHERE id = ?", (new,))
        conn.execute(
            "UPDATE assets SET created_at = '2026-05-01T00:00:00Z' WHERE id = ?", (future,)
        )

    def book(asset: int, starts_at: str, ends_at: str, *, status: str = "confirmed") -> None:
        insert_reservation(
            store,
            customer,
            [(asset, 10_000)],
            starts_at=starts_at,
            ends_at=ends_at,
            status=status,
            quoted_cents=10_000,
        )

    with store.transaction():
        book(gen1, start, "2026-01-16T12:00:00Z")
        # Overlapping second line: seconds merge, lines count both.
        book(gen1, "2026-01-02T00:00:00Z", "2026-01-03T00:00:00Z")
        book(gen1, "2026-02-01T00:00:00Z", "2026-02-15T00:00:00Z", status="fulfilled")
        book(gen1, "2026-03-01T00:00:00Z", end)
        book(gen2, "2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z", status="draft")
        book(drill, start, "2026-02-01T00:00:00Z")
        book(drill, "2026-03-01T00:00:00Z", "2026-03-16T12:00:00Z")
        book(saw, "2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z")
        book(new, "2026-02-15T00:00:00Z", "2026-03-01T00:00:00Z")
        book(old, start, "2026-02-01T00:00:00Z")
    utc = timezone.utc
    insert_maintenance(
        store, gen2, datetime(2026, 1, 1, tzinfo=utc), datetime(2026, 2, 1, tzinfo=utc), "done"
    )
    insert_maintenance(
        store, gen1, datetime(2026, 3, 5, tzinfo=utc), datetime(2026, 3, 6, tzinfo=utc), "scheduled"
    )
    insert_transfer(
        store, gen2, datetime(2026, 2, 1, tzinfo=utc), datetime(2026, 2, 8, tzinfo=utc), "received"
    )
    # A transfer inside GEN-1's booked March attributes nothing.
    insert_transfer(
        store,
        gen1,
        datetime(2026, 3, 10, tzinfo=utc),
        datetime(2026, 3, 12, tzinfo=utc),
        "received",
    )


def seed_invariant_registry(store: Store, *, replacement: bool) -> tuple[int, ...]:
    """NORTH/SOUTH, POWER/TOOL, ACME/BETA/GAMMA, five assets, three kits
    sharing DRILL-1; returns (acme, beta, gen1, gen2, drill, saw, idle)."""
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    acme = insert_customer(store, "ACME")
    beta = insert_customer(store, "BETA")
    insert_customer(store, "GAMMA")
    prices = (1_000_000, 500_000, 300_000, 200_000, 0) if replacement else (900000,) * 5
    assets = [
        insert_asset(store, code, depot, category, replacement_cents=price)
        for code, depot, category, price in (
            ("GEN-1", north, power, prices[0]),
            ("GEN-2", north, power, prices[1]),
            ("DRILL-1", south, tool, prices[2]),
            ("SAW-1", south, tool, prices[3]),
            ("IDLE-1", south, tool, prices[4]),
        )
    ]
    gen1, gen2, drill, saw, idle = assets
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO kits(id, code, name, created_at) VALUES "
            "(1, 'KIT-A', 'Generator and drill', '2026-01-01T00:00:00Z'), "
            "(2, 'KIT-B', 'Big generator and drill', '2026-01-01T00:00:00Z'), "
            "(3, 'KIT-EMPTY', 'Nothing yet', '2026-01-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO kit_items(kit_id, asset_id) VALUES (?, ?), (?, ?), (?, ?), (?, ?)",
            (1, gen1, 1, drill, 2, gen2, 2, drill),
        )
    return acme, beta, gen1, gen2, drill, saw, idle


def _scoped_registry(store: Store, scope: Scope) -> tuple[int, int, int, int, int]:
    """NORTH/SOUTH (+EAST/WEST for depot), POWER/TOOL (+EMPTY category)."""
    north, south, _east, power, tool = _registry(
        store, scope, east=scope == "depot", empty="EMPTY", empty_depot=False
    )
    west = insert_depot(store, "WEST") if scope == "depot" else 0
    return north, south, west, power, tool


def seed_scoped_damage_world(store: Store, scope: Scope) -> None:
    north, south, west, power, tool = _scoped_registry(store, scope)
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    insert_asset(store, "IDLE-1", north, power)
    if scope == "depot":
        insert_asset(store, "OLD-1", west, power, status="retired")
    march_first = seed_monthly_damage_hires(
        store,
        customer,
        gen,
        saw,
        first_damaged=(0, 0, 1, 1, 2, 2),
        second_damaged=(2, 2, 1, 1, 0, 0),
        first_gross_cents=60000,
        second_gross_cents=20000,
    )
    # A credit booked in August against the March incident still lands
    # in March: the cohort reads the ledger as it stands now.
    credit_at = "2026-08-15T00:00:00Z" if scope == "category" else "2026-08-01T00:00:00Z"
    insert_charge(store, march_first, "damage", -6000, credit_at)
    # One generator hire still out at the window end, damage charged.
    insert_still_out_hire(store, customer, [gen])
    insert_charge(store, 900, "damage", 70000, "2026-06-19T00:00:00Z")
    store.connection.commit()


def assert_worsening_rate_entry(entry) -> None:
    """The 0,0,50,50,100,100 rate stream's exact trend fields."""
    assert entry["slope_points_per_month"] == 22.86
    assert entry["intercept_percent"] == -7.14
    assert entry["direction"] == "strong_worsening"
    assert entry["first_half_rate_percent"] == 16.67
    assert entry["second_half_rate_percent"] == 83.33
    assert entry["half_rate_change_points"] == 66.67
    assert entry["recent_momentum_points"] == 66.67
    assert entry["peak_month"] == "2026-05" and entry["peak_rate_percent"] == 100.0
    assert entry["trough_month"] == "2026-01" and entry["trough_rate_percent"] == 0.0
