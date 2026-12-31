"""Seeding helpers for the test suite, split from conftest.

Two flavours exist because tests differ in what they may assume:

- ``seed_fleet`` writes rows with raw SQL and fixed ids, for tests that
  poke statuses and windows directly in the tables.
- ``seed_registry_fleet`` goes through the registry API, for tests that
  want realistic audit rows and validation on the way in.

The fleet: depots NORTH and SOUTH, category POWER, customers CUST-1 and
CUST-2 plus blocked CUST-BAD, and assets GEN-1 (100.00/day, 500.00
deposit), GEN-2 (150.00/day, 750.00), DRILL-1 (40.00/day, 200.00) and
SAW-1 (25.00/day, 100.00). Kits KIT-A (GEN-1 + DRILL-1) and KIT-B
(GEN-2 + DRILL-1) bundle them.

The raw row inserters below seed exact history for report worlds.
Everything here is re-exported from ``conftest``, so tests keep
importing every helper from there.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone

from kitward import customers, registry
from kitward.store import Store

UTC = timezone.utc
CREATED = "2026-01-01T00:00:00Z"
# Monday 2026-02-02 09:00 UTC; booking windows start here unless a test
# says otherwise.
START = datetime(2026, 2, 2, 9, 0, tzinfo=UTC)


def at(days: float = 0, hours: float = 0, seconds: float = 0) -> datetime:
    """An instant offset from START, the shared window anchor."""
    return START + timedelta(days=days, hours=hours, seconds=seconds)


def stamp(moment: datetime) -> str:
    """Format an instant the way the tables store it."""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _insert_id(store: Store, sql: str, params: tuple[object, ...]) -> int:
    """Insert one row on the store connection; return its row id."""
    cursor = store.connection.execute(sql, params)
    return int(cursor.lastrowid or 0)


def _execute(store: Store, sql: str, params: tuple[object, ...]) -> None:
    """Insert one row on the store connection, in the caller's context."""
    store.connection.execute(sql, params)


def _execute_in_transaction(store: Store, sql: str, params: tuple[object, ...]) -> None:
    with store.transaction() as conn:
        conn.execute(sql, params)


def _default_name(name: str | None, kind: str, code: str) -> str:
    """The register name a raw inserter uses when none is given."""
    return name or f"{kind} {code}"


def _set_status(store: Store, sql: str, status: str, key: object) -> None:
    _execute_in_transaction(store, sql, (status, key))


def set_asset_status(store: Store, code: str, status: str) -> None:
    _set_status(store, "UPDATE assets SET status = ? WHERE code = ?", status, code)


def set_reservation_status(store: Store, reservation_id: int, status: str) -> None:
    _set_status(store, "UPDATE reservations SET status = ? WHERE id = ?", status, reservation_id)


_MAINTENANCE_SQL = (
    "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
    "cost_cents, created_at) VALUES (?, 'service', ?, ?, ?, ?, ?)"
)


def _maintenance_params(
    asset_id: int, starts_at: str, ends_at: str, status: str, cost_cents: int
) -> tuple[object, ...]:
    return (asset_id, starts_at, ends_at, status, cost_cents, CREATED)


def insert_maintenance(
    store: Store, asset_id: int, starts: datetime, ends: datetime, status: str
) -> None:
    """A maintenance order row over a window, in the given status."""
    _execute_in_transaction(
        store,
        _MAINTENANCE_SQL,
        _maintenance_params(asset_id, stamp(starts), stamp(ends), status, 0),
    )


def insert_transfer(
    store: Store,
    asset_id: int,
    starts: datetime,
    ends: datetime,
    status: str,
    *,
    from_depot_id: int = 1,
    to_depot_id: int = 2,
) -> None:
    """A transfer row over a window, in the given status."""
    _execute_in_transaction(
        store,
        "INSERT INTO transfers(asset_id, from_depot_id, to_depot_id, "
        "starts_at, ends_at, status, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (asset_id, from_depot_id, to_depot_id, stamp(starts), stamp(ends), status, CREATED),
    )


def insert_reservation(
    store: Store,
    customer_id: int,
    lines: Sequence[tuple[int, int]],
    *,
    starts_at: str,
    ends_at: str,
    status: str = "confirmed",
    quoted_cents: int,
    deposit_cents: int = 0,
) -> int:
    """A reservation row plus its lines; lines are (asset_id, daily rate)."""
    reservation_id = _insert_id(
        store,
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, "
        "deposit_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (customer_id, starts_at, ends_at, status, quoted_cents, deposit_cents, CREATED),
    )
    _insert_reservation_lines(
        store.connection, reservation_id, [(asset_id, rate, 0) for asset_id, rate in lines]
    )
    return reservation_id


def _insert_reservation_lines(
    connection: sqlite3.Connection, reservation_id: int, lines: Sequence[tuple[int, int, int]]
) -> None:
    """Reservation line rows; lines are (asset_id, daily rate, deposit)."""
    connection.executemany(
        "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
        "deposit_cents) VALUES (?, ?, ?, ?)",
        [(reservation_id, asset_id, rate, deposit) for asset_id, rate, deposit in lines],
    )


def ensure_depot_category(
    store: Store, depot_code: str = "DEP-1", category_code: str = "CAT-1"
) -> tuple[int, int]:
    """Create the depot/category pair if absent; return their ids."""
    _execute(
        store,
        "INSERT OR IGNORE INTO depots(code, name, created_at) VALUES (?, 'Main', ?)",
        (depot_code, CREATED),
    )
    _execute(
        store,
        "INSERT OR IGNORE INTO categories(code, name, created_at) VALUES (?, 'Plant', ?)",
        (category_code, CREATED),
    )
    return _id_for_code(store, "SELECT id FROM depots WHERE code = ?", depot_code), _id_for_code(
        store, "SELECT id FROM categories WHERE code = ?", category_code
    )


def _id_for_code(store: Store, sql: str, code: str) -> int:
    row = store.fetch_one(sql, (code,))
    assert row is not None
    return int(row["id"])


def insert_depot(store: Store, code: str, *, name: str | None = None, active: int = 1) -> int:
    return _insert_id(
        store,
        "INSERT INTO depots(code, name, active, created_at) VALUES (?, ?, ?, ?)",
        (code, _default_name(name, "Depot", code), active, CREATED),
    )


def insert_category(store: Store, code: str, *, name: str | None = None) -> int:
    return _insert_id(
        store,
        "INSERT INTO categories(code, name, created_at) VALUES (?, ?, ?)",
        (code, _default_name(name, "Category", code), CREATED),
    )


def insert_customer(
    store: Store,
    code: str,
    *,
    name: str | None = None,
    credit_limit_cents: int = 0,
    blocked: int = 0,
) -> int:
    return _insert_id(
        store,
        "INSERT INTO customers(code, name, credit_limit_cents, blocked, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (code, _default_name(name, "Customer", code), credit_limit_cents, blocked, CREATED),
    )


def insert_asset(
    store: Store,
    code: str,
    depot_id: int,
    category_id: int,
    *,
    name: str | None = None,
    daily_rate_cents: int = 10000,
    deposit_cents: int = 50000,
    replacement_cents: int = 900000,
    status: str = "available",
    meter_hours: int = 0,
    service_interval_hours: int | None = None,
    last_service_meter: int = 0,
) -> int:
    return _insert_id(
        store,
        "INSERT INTO assets(code, name, category_id, depot_id, daily_rate_cents, "
        "deposit_cents, replacement_cents, meter_hours, service_interval_hours, "
        "last_service_meter, status, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            code,
            _default_name(name, "Asset", code),
            category_id,
            depot_id,
            daily_rate_cents,
            deposit_cents,
            replacement_cents,
            meter_hours,
            service_interval_hours,
            last_service_meter,
            status,
            CREATED,
        ),
    )


def make_asset(
    store: Store,
    code: str,
    *,
    replacement_cents: int = 100000,
    created_at: str = "2025-01-01T00:00:00Z",
    depot_code: str = "NORTH",
    category_code: str = "POWER",
    status: str = "available",
    meter_hours: int = 0,
    service_interval_hours: int | None = None,
    last_service_meter: int = 0,
) -> int:
    """Insert one asset, creating its depot and category if absent."""
    depot = store.fetch_one("SELECT id FROM depots WHERE code = ?", (depot_code,))
    depot_id = int(depot["id"]) if depot else insert_depot(store, depot_code)
    category = store.fetch_one("SELECT id FROM categories WHERE code = ?", (category_code,))
    category_id = int(category["id"]) if category else insert_category(store, category_code)
    cursor = store.connection.execute(
        "INSERT INTO assets(code, name, category_id, depot_id, daily_rate_cents, "
        "deposit_cents, replacement_cents, meter_hours, service_interval_hours, "
        "last_service_meter, status, created_at) "
        "VALUES (?, ?, ?, ?, 10000, 50000, ?, ?, ?, ?, ?, ?)",
        (
            code,
            f"Asset {code}",
            category_id,
            depot_id,
            replacement_cents,
            meter_hours,
            service_interval_hours,
            last_service_meter,
            status,
            created_at,
        ),
    )
    return int(cursor.lastrowid or 0)


def delivery_rental(
    store: Store,
    suffix: str | int,
    *,
    status: str = "out",
    checked_out_at: str = "2026-01-05T09:00:00Z",
    due_at: str = "2026-01-08T09:00:00Z",
) -> int:
    """One customer, reservation and rental, written straight to the tables."""
    returned_at = "2026-01-07T09:00:00Z" if status == "returned" else None
    with store.transaction():
        customer = store.connection.execute(
            "INSERT INTO customers(code, name, created_at) VALUES (?, ?, ?)",
            (f"CUST-{suffix}", f"Customer {suffix}", "2026-01-01T00:00:00Z"),
        )
        reservation = store.connection.execute(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (?, ?, ?, 'fulfilled', ?)",
            (customer.lastrowid, checked_out_at, due_at, "2026-01-01T00:00:00Z"),
        )
        rental = store.connection.execute(
            "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
            "status, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                reservation.lastrowid,
                checked_out_at,
                due_at,
                returned_at,
                status,
                "2026-01-01T00:00:00Z",
            ),
        )
    return int(rental.lastrowid or 0)


def insert_returned_rental(
    store: Store,
    rental_id: int,
    customer_id: int,
    asset_ids: Sequence[int],
    *,
    checked_out_at: str,
    due_at: str,
    deposit_held_cents: int,
    daily_rate_cents: int = 10000,
    line_deposit_cents: int = 50000,
) -> None:
    """A fulfilled reservation, its lines, and the returned rental.

    Reservation and rental share ``rental_id``; the rental is returned
    at its due instant. For report worlds that seed history directly.
    """
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "created_at) VALUES (?, ?, ?, ?, 'fulfilled', ?)",
            (rental_id, customer_id, checked_out_at, due_at, CREATED),
        )
        _insert_reservation_lines(
            conn,
            rental_id,
            [(asset_id, daily_rate_cents, line_deposit_cents) for asset_id in asset_ids],
        )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, "
            "returned_at, status, deposit_held_cents, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'returned', ?, ?)",
            (rental_id, rental_id, checked_out_at, due_at, due_at, deposit_held_cents, CREATED),
        )


def insert_charge(store: Store, rental_id: int, kind: str, amount_cents: int, at: str) -> None:
    """One charge row at an exact creation instant."""
    _execute(
        store,
        "INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, ?, ?, ?)",
        (rental_id, kind, amount_cents, at),
    )


def insert_payment(
    store: Store,
    customer_id: int,
    rental_id: int,
    kind: str,
    amount_cents: int,
    at: str,
    note: str = "",
) -> None:
    """One payment row at an exact creation instant."""
    _execute(
        store,
        "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, "
        "created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (customer_id, rental_id, kind, amount_cents, note, at),
    )


def insert_maintenance_order(
    store: Store, asset_id: int, starts_at: str, status: str, cost_cents: int, *, ends_at: str
) -> None:
    """One maintenance order row with an exact cost and status."""
    _execute(
        store,
        _MAINTENANCE_SQL,
        _maintenance_params(asset_id, starts_at, ends_at, status, cost_cents),
    )


def insert_vendor(store: Store, code: str, name: str) -> int:
    return _insert_id(
        store, "INSERT INTO vendors(code, name, created_at) VALUES (?, ?, ?)", (code, name, CREATED)
    )


def insert_purchase_order(
    store: Store,
    vendor_id: int,
    category_id: int,
    *,
    status: str,
    ordered_at: str | None,
    quantity: int,
    received: int,
    unit_cost_cents: int,
    description: str = "Generator",
) -> tuple[int, int]:
    """One purchase order with a single line; return (order, line) ids."""
    po_id = _insert_id(
        store,
        "INSERT INTO purchase_orders(vendor_id, status, ordered_at, created_at) "
        "VALUES (?, ?, ?, ?)",
        (vendor_id, status, ordered_at, CREATED),
    )
    line_id = _insert_id(
        store,
        "INSERT INTO purchase_order_lines(po_id, category_id, description, quantity, "
        "unit_cost_cents, received_quantity) VALUES (?, ?, ?, ?, ?, ?)",
        (po_id, category_id, description, quantity, unit_cost_cents, received),
    )
    return po_id, line_id


def seed_maintenance_orders(store: Store, rows: Sequence[tuple[int, str, str, int, str]]) -> None:
    """Seed maintenance orders from one table.

    Each row is (asset_id, starts_at, status, cost_cents, ends_at),
    inserted in table order.
    """
    for asset_id, starts_at, status, cost_cents, ends_at in rows:
        insert_maintenance_order(store, asset_id, starts_at, status, cost_cents, ends_at=ends_at)


def seed_purchase_orders(
    store: Store,
    rows: Sequence[tuple[int, int, str, str | None, int, int, int]],
) -> None:
    """Seed purchase orders from one table.

    Each row is (vendor_id, category_id, status, ordered_at, quantity,
    received, unit_cost_cents), inserted in table order.
    """
    for vendor_id, category_id, status, ordered_at, quantity, received, unit_cost in rows:
        insert_purchase_order(
            store,
            vendor_id,
            category_id,
            status=status,
            ordered_at=ordered_at,
            quantity=quantity,
            received=received,
            unit_cost_cents=unit_cost,
        )


# code -> (name, depot, daily rate, deposit, replacement), all cents.
_FLEET_ASSETS: dict[str, tuple[str, str, int, int, int]] = {
    "GEN-1": ("Generator 5kW", "NORTH", 10000, 50000, 900000),
    "GEN-2": ("Generator 9kW", "NORTH", 15000, 75000, 1400000),
    "DRILL-1": ("Rotary drill", "SOUTH", 4000, 20000, 120000),
    "SAW-1": ("Cut-off saw", "SOUTH", 2500, 10000, 80000),
    # Matches GEN-1's rate with a smaller deposit, for quote tie-breaks.
    "PUMP-1": ("Water pump", "NORTH", 10000, 10000, 300000),
}

_FLEET_KITS: dict[str, tuple[str, tuple[str, ...]]] = {
    "KIT-A": ("Generator and drill", ("GEN-1", "DRILL-1")),
    "KIT-B": ("Big generator and drill", ("GEN-2", "DRILL-1")),
}


def seed_fleet(store: Store, *, kits: bool = False, pump_in_maintenance: bool = False) -> None:
    """The shared fleet by raw SQL, with fixed ids.

    Depots 1/2 (NORTH/SOUTH), category 1 (POWER), customers 1/2/3
    (CUST-1, CUST-2, blocked CUST-BAD), assets 1-4 (GEN-1, GEN-2,
    DRILL-1, SAW-1). With ``kits``, kits 1-3 (KIT-A, KIT-B and empty
    KIT-EMPTY) follow; with ``pump_in_maintenance``, asset 5 is PUMP-1
    stuck in maintenance so it can never be offered as-is.
    """
    assets = ["GEN-1", "GEN-2", "DRILL-1", "SAW-1"]
    if pump_in_maintenance:
        assets.append("PUMP-1")
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO depots(id, code, name, created_at) VALUES "
            "(1, 'NORTH', 'North depot', ?), (2, 'SOUTH', 'South depot', ?)",
            (CREATED, CREATED),
        )
        conn.execute(
            "INSERT INTO categories(id, code, name, created_at) "
            "VALUES (1, 'POWER', 'Power tools', ?)",
            (CREATED,),
        )
        conn.execute(
            "INSERT INTO customers(id, code, name, blocked, created_at) VALUES "
            "(1, 'CUST-1', 'Alpha Builders', 0, ?), "
            "(2, 'CUST-2', 'Beta Sites', 0, ?), "
            "(3, 'CUST-BAD', 'Blocked Co', 1, ?)",
            (CREATED, CREATED, CREATED),
        )
        for asset_id, code in enumerate(assets, start=1):
            name, depot, rate, deposit, replacement = _FLEET_ASSETS[code]
            # The maintenance pump keeps its own rate, deposit and
            # replacement figures; the registry flavour uses tie-break ones.
            if code == "PUMP-1":
                rate, deposit, replacement = 6000, 30000, 400000
            status = "maintenance" if code == "PUMP-1" else "available"
            conn.execute(
                "INSERT INTO assets(id, code, name, category_id, depot_id, "
                "daily_rate_cents, deposit_cents, replacement_cents, status, "
                "created_at) VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?)",
                (
                    asset_id,
                    code,
                    name,
                    1 if depot == "NORTH" else 2,
                    rate,
                    deposit,
                    replacement,
                    status,
                    CREATED,
                ),
            )
        if kits:
            asset_ids = {code: asset_id for asset_id, code in enumerate(assets, start=1)}
            kit_rows = [
                (kit_id, code, name, CREATED)
                for kit_id, (code, (name, _members)) in enumerate(_FLEET_KITS.items(), start=1)
            ]
            kit_rows.append((len(kit_rows) + 1, "KIT-EMPTY", "Nothing yet", CREATED))
            conn.executemany(
                "INSERT INTO kits(id, code, name, created_at) VALUES (?, ?, ?, ?)", kit_rows
            )
            conn.executemany(
                "INSERT INTO kit_items(kit_id, asset_id) VALUES (?, ?)",
                [
                    (kit_id, asset_ids[member])
                    for kit_id, (_code, (_name, members)) in enumerate(_FLEET_KITS.items(), start=1)
                    for member in members
                ],
            )


def seed_registry_fleet(
    store: Store, actor: str, asset_codes: Sequence[str], kit_codes: Sequence[str] = ()
) -> None:
    """Part of the shared fleet through the registry API.

    Creates the depots the chosen assets live at (NORTH first, then
    SOUTH when needed), category POWER, customers CUST-1 and blocked
    CUST-BAD, the named assets in the given order, then the named kits.
    """
    depots = ["NORTH"]
    if any(_FLEET_ASSETS[code][1] == "SOUTH" for code in asset_codes):
        depots.append("SOUTH")
    for depot in depots:
        registry.add_depot(store, actor, depot, f"{depot.title()} depot")
    registry.add_category(store, actor, "POWER", "Power tools")
    customers.add_customer(store, actor, "CUST-1", "Alpha Builders")
    customers.add_customer(store, actor, "CUST-BAD", "Blocked Co")
    customers.set_customer_blocked(store, actor, "CUST-BAD", True)
    for code in asset_codes:
        name, depot, rate, deposit, replacement = _FLEET_ASSETS[code]
        registry.add_asset(store, actor, code, name, "POWER", depot, rate, deposit, replacement)
    for code in kit_codes:
        name, members = _FLEET_KITS[code]
        registry.create_kit(store, actor, code, name, list(members))
