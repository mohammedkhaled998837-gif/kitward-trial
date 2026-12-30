"""Shared category/depot trend worlds: one seeder per family, scope picks
only the empty/inactive register rows each report must still list."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from conftest import (
    book_with_notice,
    cli_ok,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_maintenance,
    insert_maintenance_order,
    insert_payment,
    insert_rental_less_payment,
    insert_reservation,
    insert_returned_rental,
    insert_still_out_hire,
    insert_transfer,
    seed_discount_registry,
    seed_discount_trend_bookings,
    seed_monthly_charges,
    seed_monthly_damage_hires,
    seed_monthly_deposit_hires,
    seed_monthly_late_hires,
    seed_payment_trend_hires,
)
from kitward.store import Store

Scope = Literal["category", "depot"]


def hire_on_second(
    store: Store, rental_id: int, customer: int, assets: list[int], month: int, *, due_day: int
) -> None:
    """One returned hire checked out on the 2nd of a month (0 = Dec 2025)."""
    year, mon = (2025, 12) if month == 0 else (2026, month)
    insert_returned_rental(
        store,
        rental_id,
        customer,
        assets,
        checked_out_at=f"{year}-{mon:02d}-02T09:00:00Z",
        due_at=f"{year}-{mon:02d}-{due_day:02d}T09:00:00Z",
        deposit_held_cents=0,
    )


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


def _customers_assets(store: Store, north: int, south: int, east: int, power: int, tool: int):
    alpha = insert_customer(store, "ALPHA")
    beta = insert_customer(store, "BETA")
    gamma = insert_customer(store, "GAMMA")
    gen = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    old = insert_asset(store, "OLD-1", east, tool, status="retired")
    return alpha, beta, gamma, gen, gen2, saw, old


def seed_scoped_charge_world(store: Store, scope: Scope) -> Store:
    north, south, east, power, tool = _registry(store, scope)
    alpha, beta, gamma, gen, gen2, saw, old = _customers_assets(
        store, north, south, east, power, tool
    )
    insert_returned_rental(
        store,
        1,
        alpha,
        [gen],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-04-09T09:00:00Z",
        deposit_held_cents=50_000,
    )
    seed_monthly_charges(store, 1, "rental", (10000, 10000, 10000, 10000))
    seed_monthly_charges(store, 1, "late", (1000, 2000, 3000, 4000), day=6)
    insert_charge(store, 1, "cleaning", -500, "2026-02-07T09:00:00Z")
    insert_charge(store, 1, "damage", 2000, "2026-04-07T09:00:00Z")
    insert_charge(store, 1, "rental", 999999, "2025-12-31T23:59:59Z")  # before
    insert_charge(store, 1, "rental", 888888, "2026-05-01T00:00:00Z")  # end excluded
    insert_returned_rental(
        store,
        2,
        beta,
        [saw],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-04-09T09:00:00Z",
        deposit_held_cents=0,
    )
    seed_monthly_charges(store, 2, "rental", (20000, 20000, 20000, 20000))
    seed_monthly_charges(store, 2, "late", (4000, 3000, 2000, 1000), day=6)
    # Mixed hire: odd cents split across lines, remainder to the first
    # line (NORTH/POWER before SOUTH/TOOL); zero still counts.
    insert_returned_rental(
        store,
        3,
        gamma,
        [gen2, saw],
        checked_out_at="2026-04-02T09:00:00Z",
        due_at="2026-04-09T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 3, "rental", 10001, "2026-04-05T09:00:00Z")
    insert_charge(store, 3, "damage", 2001, "2026-04-06T09:00:00Z")
    insert_charge(store, 3, "other", 0, "2026-04-07T09:00:00Z")
    # Retired/inactive asset charged once; line-less charges unattributed.
    insert_returned_rental(
        store,
        4,
        gamma,
        [old],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 4, "other", 777, "2026-01-05T09:00:00Z")
    insert_returned_rental(
        store,
        5,
        gamma,
        [],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 5, "other", 8554, "2026-01-05T09:00:00Z")
    return store


def seed_scoped_deposit_world(store: Store, scope: Scope) -> Store:
    north, south, east, power, tool = _registry(store, scope)
    alpha, beta, gamma, gen, gen2, saw, old = _customers_assets(
        store, north, south, east, power, tool
    )
    required = (50000,) * 4 if scope == "category" else None
    # Growing deposit stream; refunds trail behind it, one marker
    # spelled with different case (matched as the ledger does).
    seed_monthly_deposit_hires(store, alpha, [gen], 1, (10000, 20000, 30000, 40000), required)
    insert_payment(store, alpha, 1, "refund", 5000, "2026-02-20T09:00:00Z", "deposit refund")
    insert_payment(store, alpha, 2, "refund", 5000, "2026-03-20T09:00:00Z", "Deposit Refund - part")
    insert_payment(store, alpha, 3, "refund", 10000, "2026-04-20T09:00:00Z", "deposit refund")
    # Settlement money and out-of-window custody never enter the flows.
    insert_payment(store, alpha, 1, "refund", 1234, "2026-01-20T09:00:00Z", "goodwill")
    insert_payment(store, alpha, 4, "refund", 8888, "2026-05-01T00:00:00Z", "deposit refund")
    insert_returned_rental(
        store,
        20,
        alpha,
        [gen],
        checked_out_at="2025-12-02T09:00:00Z",
        due_at="2025-12-09T09:00:00Z",
        deposit_held_cents=999999,
    )
    insert_returned_rental(
        store,
        21,
        alpha,
        [gen],
        checked_out_at="2026-02-03T09:00:00Z",
        due_at="2026-02-09T09:00:00Z",
        deposit_held_cents=0,  # zero moves no custody
    )
    # Shrinking stream with one late refund.
    seed_monthly_deposit_hires(store, beta, [saw], 5, (40000, 30000, 20000, 10000), required)
    insert_payment(store, beta, 5, "refund", 5000, "2026-04-20T09:00:00Z", "deposit refund")
    # Mixed hire: odd cents split across lines, remainder to first line.
    insert_returned_rental(
        store,
        9,
        gamma,
        [gen2, saw],
        checked_out_at="2026-04-02T09:00:00Z",
        due_at="2026-04-09T09:00:00Z",
        deposit_held_cents=10001,
    )
    # A retired asset still takes a deposit; line-less custody is
    # unattributed in both directions.
    insert_returned_rental(
        store,
        10,
        gamma,
        [old],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=7777,
    )
    insert_returned_rental(
        store,
        11,
        gamma,
        [],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=8554,
    )
    insert_payment(store, gamma, 11, "refund", 8554, "2026-02-20T09:00:00Z", "deposit refund")
    return store


def seed_scoped_balance_world(store: Store, scope: Scope) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    east = insert_depot(store, "EAST", active=0) if scope == "depot" else 0
    if scope == "depot":
        insert_depot(store, "EMPTY")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    if scope == "category":
        insert_category(store, "EMPTYCAT")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    insert_asset(store, "IDLE-1", south, tool)
    east_asset = insert_asset(store, "EAST-1", east, tool) if scope == "depot" else 0

    def hire(rental_id: int, assets: list[int], month: int) -> None:
        hire_on_second(store, rental_id, customer, assets, month, due_day=9)

    # Opening 4,000 (6,000 charged, 2,000 paid in December), then charges
    # grow 10k..40k against part payments, a refund and a write-off.
    hire(1, [gen1], 0)
    insert_charge(store, 1, "rental", 6000, "2025-12-15T09:00:00Z")
    insert_payment(store, customer, 1, "payment", 2000, "2025-12-18T09:00:00Z")
    seed_monthly_deposit_hires(store, customer, [gen1], 2, (0,) * 4, required=(50000,) * 4)
    for rental_id, month, charged in ((2, 1, 10000), (3, 2, 20000), (4, 3, 30000), (5, 4, 40000)):
        insert_charge(store, rental_id, "rental", charged, f"2026-{month:02d}-05T09:00:00Z")
    insert_payment(store, customer, 2, "payment", 5000, "2026-02-06T09:00:00Z")
    insert_payment(store, customer, 3, "refund", 1000, "2026-03-06T09:00:00Z", "goodwill")
    insert_payment(store, customer, 4, "payment", 15000, "2026-04-06T09:00:00Z")
    insert_payment(store, customer, 5, "writeoff", 2000, "2026-04-07T09:00:00Z")
    # Custody never moves the balance: a deposit row and a deposit refund.
    insert_payment(store, customer, 2, "deposit", 9999, "2026-01-02T09:00:00Z")
    insert_payment(store, customer, 2, "refund", 8888, "2026-02-07T09:00:00Z", "Deposit refund")
    # Opening 40,000, then 10k charged and 20k paid monthly to zero.
    hire(12, [saw], 0)
    insert_charge(store, 12, "rental", 40000, "2025-12-15T09:00:00Z")
    seed_monthly_deposit_hires(store, customer, [saw], 6, (0,) * 4, required=(50000,) * 4)
    for rental_id, month in ((6, 1), (7, 2), (8, 3), (9, 4)):
        insert_charge(store, rental_id, "rental", 10000, f"2026-{month:02d}-05T09:00:00Z")
        insert_payment(
            store, customer, rental_id, "payment", 20000, f"2026-{month:02d}-06T09:00:00Z"
        )
    # Shared hire: odd cents split across its two lines, one retired.
    hire(10, [old, gen2], 1)
    insert_charge(store, 10, "damage", 10001, "2026-01-05T09:00:00Z")
    insert_payment(store, customer, 10, "payment", 4001, "2026-02-06T09:00:00Z")
    if scope == "depot":
        # Inactive EAST: one January charge, never settled.
        hire(13, [east_asset], 1)
        insert_charge(store, 13, "other", 777, "2026-01-05T09:00:00Z")
    # Line-less rental and a rental-less payment: unattributed, never guessed.
    hire(11, [], 1)
    insert_charge(store, 11, "rental", 7777, "2026-01-05T09:00:00Z")
    insert_payment(store, customer, 11, "payment", 777, "2026-02-06T09:00:00Z")
    insert_rental_less_payment(store, customer, "payment", 555, "2026-03-06T09:00:00Z")
    return store


def seed_scoped_tax_world(store: Store, scope: Scope) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    east = insert_depot(store, "EAST", active=0) if scope == "depot" else 0
    if scope == "depot":
        insert_depot(store, "EMPTY")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    if scope == "category":
        insert_category(store, "EMPTYCAT")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    saw = old = 0
    if scope == "category":
        saw = insert_asset(store, "SAW-1", south, tool)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    if scope == "depot":
        saw = insert_asset(store, "SAW-1", south, tool)
    idle = insert_asset(store, "IDLE-1", south, tool)
    east_asset = (
        insert_asset(store, "OLD-2", east, tool, status="retired") if scope == "depot" else 0
    )

    def hire(rental_id: int, assets: list[int]) -> None:
        hire_on_second(store, rental_id, customer, assets, 1, due_day=10)

    # GEN-1: modelled tax grows 1100 -> 4100 at 10%.
    hire(1, [gen1])
    for kind, amount, at in (
        ("rental", 10000, "2026-01-05"),
        ("late", 1000, "2026-01-06"),
        ("other", 500, "2026-01-07"),
        ("rental", 20000, "2026-02-05"),
        ("cleaning", -1000, "2026-02-06"),
        ("other", -500, "2026-02-07"),
        ("rental", 30000, "2026-03-05"),
        ("damage", 2000, "2026-03-06"),
        ("rental", 40000, "2026-04-05"),
        ("delivery", 1000, "2026-04-06"),
        ("other", 0, "2026-04-07"),
    ):
        insert_charge(store, 1, kind, amount, f"{at}T09:00:00Z")
    insert_charge(store, 1, "rental", 999999, "2026-05-01T00:00:00Z")  # window end
    if scope == "depot":
        # Shared January hire: GEN-2 takes each odd cent (earlier code).
        hire(21, [old, gen2])
        insert_charge(store, 21, "rental", 10001, "2026-01-05T09:00:00Z")
        insert_charge(store, 21, "other", 1001, "2026-01-06T09:00:00Z")
    # SAW-1: modelled tax declines 4000 -> 1000.
    hire(11, [saw])
    for month, amount in ((1, 40000), (2, 30000), (3, 20000), (4, 10000)):
        insert_charge(store, 11, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")
    if scope == "category":
        # Shared January hire, both POWER: GEN-2 takes each odd cent.
        hire(21, [old, gen2])
        insert_charge(store, 21, "rental", 10001, "2026-01-05T09:00:00Z")
        insert_charge(store, 21, "other", 1001, "2026-01-06T09:00:00Z")
    # IDLE-1: credit-only March; floored per asset-month, so it never
    # shelters SAW-1's March tax in the same scope.
    hire(31, [idle])
    insert_charge(store, 31, "cleaning", -5000, "2026-03-05T09:00:00Z")
    insert_charge(store, 31, "other", 1000, "2026-03-06T09:00:00Z")
    if scope == "depot":
        hire(41, [east_asset])  # inactive EAST still charged once
        insert_charge(store, 41, "rental", 10000, "2026-01-05T09:00:00Z")
    # No lines: unattributed, never guessed onto a scope.
    hire(22, [])
    insert_charge(store, 22, "rental", 7777, "2026-02-05T09:00:00Z")
    if scope == "category":
        insert_charge(store, 22, "other", 223, "2026-02-06T09:00:00Z")
    return store


def seed_scoped_payment_world(store: Store, scope: Scope) -> Store:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    west = 0
    if scope == "depot":
        insert_depot(store, "EAST", active=0)
        west = insert_depot(store, "WEST")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    lift = 0
    if scope == "category":
        insert_category(store, "EMPTY")
        lift = insert_category(store, "LIFT")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    insert_asset(store, "IDLE-1", south, tool)
    if scope == "category":
        insert_asset(store, "DEAD-1", south, tool, status="retired")
        insert_asset(store, "FORK-1", south, lift, status="retired")
    else:
        insert_asset(store, "DEAD-1", west, tool, status="retired")
    # Rental 1 grows, rental 2 declines, rental 3 is a shared hire with
    # both lines in the first scope, so the whole 10,001 lands there and
    # the settlement counts once, not once per line; rental 4 has no
    # lines and one payment has no rental, so both sit unattributed.
    seed_payment_trend_hires(
        store,
        customer,
        [gen1],
        [saw],
        [old, gen2],
        first_payments=(10000, 20000, 30000, 40000),
        refund_cents=5000,
        writeoff_cents=7000,
        deposit_cents=50000,
    )
    return store


def seed_scoped_maintenance_world(store: Store, scope: Scope) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    if scope == "depot":
        insert_depot(store, "EAST", active=0)
    west = insert_depot(store, "WEST")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    lift = power
    if scope == "category":
        insert_category(store, "EMPTY")
        lift = insert_category(store, "LIFT")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    insert_asset(store, "IDLE-1", north, power)
    insert_asset(store, "OLD-1", west, lift, status="retired")
    first_done, second_done = (0, 0, 1, 1, 2, 2), (2, 2, 1, 1, 0, 0)
    for month in range(1, 7):
        for asset, done_count in ((gen, first_done[month - 1]), (saw, second_done[month - 1])):
            for index in range(2):
                done = index < done_count
                insert_maintenance_order(
                    store,
                    asset,
                    f"2026-{month:02d}-10T00:00:00Z",
                    "done" if done else "cancelled",
                    10000 if done else 3000,
                    ends_at=f"2026-{month:02d}-12T00:00:00Z",
                )
    # One generator order still open past its booked end at 1 July.
    insert_maintenance_order(
        store,
        gen,
        "2026-06-20T00:00:00Z",
        "scheduled",
        4000,
        ends_at="2026-06-22T00:00:00Z",
    )
    store.connection.commit()


def seed_scoped_demand_world(store: Store, scope: Scope) -> None:
    """Jan-Jun 2026: first scope 2..12 demand days, second 12..2, rest none."""
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    west = 0
    if scope == "depot":
        insert_depot(store, "EAST", active=0)
        west = insert_depot(store, "WEST")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    if scope == "category":
        insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    if scope == "depot":
        insert_asset(store, "OLD-1", west, power, status="retired")
    for month, first_days in enumerate((2, 4, 6, 8, 10, 12), start=1):
        second_days = 14 - first_days
        insert_reservation(
            store,
            customer,
            [(gen, 10000)],
            starts_at=f"2026-{month:02d}-01T00:00:00Z",
            ends_at=f"2026-{month:02d}-{1 + first_days:02d}T00:00:00Z",
            quoted_cents=first_days * 10000,
        )
        insert_reservation(
            store,
            customer,
            [(saw, 2500)],
            starts_at=f"2026-{month:02d}-01T00:00:00Z",
            ends_at=f"2026-{month:02d}-{1 + second_days:02d}T00:00:00Z",
            quoted_cents=second_days * 2500,
        )
    # Drafts and cancellations never count as demand.
    insert_reservation(
        store,
        customer,
        [(gen, 10000)],
        starts_at="2026-03-01T00:00:00Z",
        ends_at="2026-03-31T00:00:00Z",
        status="draft",
        quoted_cents=300000,
    )
    insert_reservation(
        store,
        customer,
        [(saw, 2500)],
        starts_at="2026-05-01T00:00:00Z",
        ends_at="2026-05-31T00:00:00Z",
        status="cancelled",
        quoted_cents=75000,
    )


def seed_scoped_discount_world(store: Store, scope: Scope) -> Store:
    north, south, power, tool = seed_discount_registry(store)
    east = 0
    if scope == "category":
        insert_category(store, "EMPTYCAT")
    else:
        east = insert_depot(store, "EAST", active=0)
        insert_depot(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    saw = insert_asset(store, "SAW-1", south, tool)
    old2 = insert_asset(
        store, "OLD-2", south if scope == "category" else east, tool, status="retired"
    )
    # First scope grows, second declines; retired premium/no-list;
    # line-less unattributed, never guessed (see conftest seeding).
    seed_discount_trend_bookings(store, customer, gen1, [(old, 5000), (gen2, 5000)], saw, old2)
    return store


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


def trend_cli(db, capsys, name, start, end, *extra):
    """One trend report document through the CLI over [start, end)."""
    document = cli_ok(db, capsys, "report", name, "--from", start, "--to", end, *extra)
    assert isinstance(document, dict)
    return document


def entries_by_code(entries, field):
    return {str(entry[field]): entry for entry in entries}


def _scoped_registry(store: Store, scope: Scope) -> tuple[int, int, int, int, int]:
    """NORTH/SOUTH (+EAST/WEST for depot), POWER/TOOL (+EMPTY category)."""
    north, south, _east, power, tool = _registry(
        store, scope, east=scope == "depot", empty="EMPTY", empty_depot=False
    )
    west = insert_depot(store, "WEST") if scope == "depot" else 0
    return north, south, west, power, tool


def seed_scoped_cancellation_world(store: Store, scope: Scope) -> None:
    north, south, west, power, tool = _scoped_registry(store, scope)
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    if scope == "depot":
        insert_asset(store, "IDLE-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    if scope == "category":
        insert_asset(store, "GEN-2", north, power)
    else:
        insert_asset(store, "PARKED-1", west, tool)
    # Two two-day hires a month per scope, booked on the 5th and starting
    # on the 10th; first-scope cancellations carry one day of notice,
    # second-scope cancellations have no audit row.
    streams = (
        (gen, (0, 0, 1, 1, 2, 2), "confirmed", True),
        (saw, (2, 2, 1, 1, 0, 0), "fulfilled", False),
    )
    for month in range(1, 7):
        for index in range(2):
            for asset, lost_pattern, kept_status, noticed in streams:
                lost = index < lost_pattern[month - 1]
                book_with_notice(
                    store,
                    customer,
                    asset,
                    created=f"2026-{month:02d}-05T00:00:00Z",
                    starts=f"2026-{month:02d}-10T00:00:00Z",
                    ends=f"2026-{month:02d}-12T00:00:00Z",
                    status="cancelled" if lost else kept_status,
                    quoted_cents=20000,
                    daily_rate_cents=10000,
                    notice_days=1 if lost and noticed else None,
                )
    store.connection.commit()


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


def seed_scoped_late_world(store: Store, scope: Scope) -> None:
    north, south, west, power, tool = _scoped_registry(store, scope)
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, tool)
    insert_asset(store, "IDLE-1", north, power)
    if scope == "depot":
        insert_asset(store, "OLD-1", west, power, status="retired")
    seed_monthly_late_hires(
        store,
        customer,
        [gen],
        [saw],
        first_late=(0, 0, 1, 1, 2, 2),
        second_late=(2, 2, 1, 1, 0, 0),
        first_charged_cents=15000,
        second_charged_cents=20000,
    )
    # One generator hire still out past due at the window end.
    insert_still_out_hire(store, customer, [gen])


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


def scoped_direction_counts(empty_key: str, empty_count: int = 1) -> dict:
    """One strong growth, one strong decline, one empty scope."""
    return {
        "strong_growth": 1,
        "growing": 0,
        "stable": 0,
        "declining": 0,
        "strong_decline": 1,
        "insufficient_data": 0,
        empty_key: empty_count,
    }
