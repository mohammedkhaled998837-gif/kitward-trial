"""One full week, hand-calculated: every money surface must agree.

The week (START = Mon 2026-02-02 09:00Z, seven days):
GEN-1 100.00/day deposit 500.00 + DRILL-1 40.00/day deposit 200.00.
Quoted (100 + 40) x 7 = 980.00; damage waiver 10% = 98.00, cap =
the 700.00 deposit. Deposit plan 700.00 in two: 350.00 cash on
account, 350.00 at the counter on checkout (held 700.00, counted
once). Day 3 DRILL-1 returns early (releasable share 200/700 of
700.00 = 200.00). Day 4 GEN-1 swaps to dearer GEN-2 with no
explicit charge, so the agreed price stands (difference 0).
Consumables: 2 x 37.50 = 75.00 cash, 1 x 37.50 = 37.50 on account.
Day 7 GEN-2 returns on time; 115.50 of the deposit is kept against
the balance (--method deposit) and the other 700.00 - 115.50 =
584.50 is refunded cash.

Hand totals:
  charges  = 980.00 rent + 98.00 waiver + 37.50 account = 1115.50
  balance  = 1115.50 - 115.50 kept from deposit         = 1000.00
  cash in  = 350.00 instalment + 350.00 counter deposit
             + 75.00 consumable cash                     =  775.00
  cash out = 584.50 deposit refund                       =  584.50
  net cash = 775.00 - 584.50                             =  190.50
  custody  = 700.00 held - 115.50 kept - 584.50 refunded =    0.00
Drawer, cash report, customer statement, balances and the web page
must all read these same numbers.

Event dating: the counter deposit belongs to the checkout day
(START, February), not the day this test runs, so it is the
drawer's opening cash today and the cash report window must span
from the scenario week to today to see every movement once.
"""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone

from conftest import START, at, confirm_ok, seed_fleet
from kitward import (
    bookings,
    consumables,
    deposit_instalments,
    ledger,
    ledger_reports,
    partial_returns,
    rental_swap,
    rentals,
    reports,
)
from kitward.cash_drawer import reconcile_cash_drawer
from kitward.cash_flow import cash_flow
from kitward.store import Store
from kitward.webui_pages import render_day


def test_full_week_every_money_surface_agrees(store: Store, actor: str) -> None:
    seed_fleet(store)
    now = datetime.now(timezone.utc).replace(microsecond=0)

    # Reservation with waiver: quoted 980.00, waiver 98.00, cap 700.00.
    reservation = bookings.create_reservation(
        store,
        actor,
        "CUST-1",
        START,
        at(days=7),
        asset_codes=["GEN-1", "DRILL-1"],
        damage_waiver_percent=10,
    )
    assert reservation["quoted_cents"] == 98_000
    assert reservation["damage_waiver_cents"] == 9_800
    assert reservation["damage_waiver_cap_cents"] == 70_000
    assert reservation["deposit_cents"] == 70_000
    confirm_ok(store, actor, reservation["id"])

    # Deposit plan 700.00 in two; first 350.00 paid cash on account.
    plan = deposit_instalments.create_plan(
        store, actor, reservation["id"], 2, START - timedelta(days=7), interval_days=7
    )
    assert [row["amount_cents"] for row in plan["instalments"]] == [35_000, 35_000]
    deposit_instalments.record_payment(
        store, actor, reservation["id"], 35_000, method="cash", paid_at=now
    )

    # Checkout completes the deposit at the counter: 350.00 more,
    # held 700.00 in total, the instalment not counted twice.
    rental = rentals.checkout(store, actor, reservation["id"], START, deposit_held_cents=35_000)
    rental_id = int(rental["id"])
    assert rental["deposit_held_cents"] == 70_000

    # Day 3: DRILL-1 back early; its share of the held deposit is
    # 200/700 x 700.00 = 200.00 releasable, 500.00 still held back.
    partial = partial_returns.partial_return(store, actor, rental_id, ["DRILL-1"], at(days=3))
    assert partial["deposit_releasable_cents"] == 20_000
    assert partial["deposit_not_yet_releasable_cents"] == 50_000

    # Day 4: GEN-1 breaks, swaps to dearer GEN-2; no explicit charge,
    # so the agreed price stands and no extra deposit is taken.
    swapped = rental_swap.swap_asset(store, actor, rental_id, "GEN-1", "GEN-2", at(days=4))
    assert swapped["swap"]["rate_adjustment_cents"] == 0
    assert swapped["swap"]["deposit_held_cents"] == 70_000

    # Consumables: 75.00 cash at the counter, 37.50 on account.
    consumables.add_consumable(
        store, actor, "DISC-115", "Cutting disc", price_cents=3_750, stock_qty=10
    )
    assert consumables.sell_consumable(store, actor, "DISC-115", 2)["total_cents"] == 7_500
    account = consumables.sell_consumable(
        store, actor, "DISC-115", 1, settlement="account", customer_code="CUST-1"
    )
    assert account["total_cents"] == 3_750

    # Day 7: GEN-2 back on time, rental closes.
    final = rentals.return_rental(store, actor, rental_id, at(days=7))
    assert final["status"] == "returned"

    # Keep 115.50 of the deposit against the balance, refund the
    # remaining 584.50 in cash. Custody ends at exactly zero.
    ledger.record_payment(store, actor, "CUST-1", 11_550, rental_id=rental_id, method="deposit")
    refund = ledger.refund_deposit(store, actor, rental_id, 58_450, method="cash")
    assert refund["deposit_remaining_cents"] == 0

    # --- The five readings, all hand-calculated above. ---
    # 1. Drawer today: the 350.00 counter deposit was taken on the
    # checkout day (event-dated START), so it is opening cash; today
    # adds the 350.00 instalment and 75.00 consumable cash and pays
    # out the 584.50 refund. Expected = net cash 190.50, counted.
    drawer = reconcile_cash_drawer(
        store, tz="UTC", opening_cents=35_000, counts={10_000: 1, 5_000: 1, 4_050: 1}
    )
    assert drawer["cash_in_cents"] == 42_500  # 350.00 instalment + 75.00 consumable
    assert drawer["cash_out_cents"] == 58_450
    assert drawer["expected_cents"] == 19_050  # 350.00 opening + 425.00 - 584.50
    assert drawer["balanced"] is True

    # 2. Cash report over the same movements: the window spans the
    # scenario week (charges and counter deposit, event-dated) to
    # today (instalment, consumables, refund), so every movement
    # appears once: same net, same sides.
    totals = cash_flow(store, START - timedelta(days=8), now + timedelta(days=1))["totals"]
    assert totals["cash_in_cents"] == 77_500
    assert totals["cash_out_cents"] == 58_450
    assert totals["net_cash_cents"] == drawer["expected_cents"] == 19_050
    assert totals["billed_net_cents"] == 119_050  # charges 1115.50 + 75.00 cash sale billed

    # 3. Customer statement: balance 1000.00, custody zero.
    statement = ledger_reports.customer_statement(store, "CUST-1")
    assert statement["closing_balance_cents"] == 100_000  # 1115.50 - 115.50
    assert statement["closing_custody_held_cents"] == 0

    # 4. Balances report: the same balance and custody.
    row = next(r for r in reports.customer_balances(store) if r["customer_code"] == "CUST-1")
    assert row["balance_cents"] == statement["closing_balance_cents"] == 100_000
    assert row["deposit_held_cents"] == 0

    # 5. The web page shows the same balance figure.
    page = render_day(store, token=secrets.token_urlsafe(16))
    assert "1000.00" in page
