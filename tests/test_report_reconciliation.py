"""Cross-report reconciliation on one seeded February 2026 world.

Each report is unit-tested elsewhere; this file proves the reports agree
with each other, cent for cent, when they describe the same ledger:
revenue against tax, statements against balances, depot profit against
revenue, and the monthly budget against depot profit's maintenance cost.

The world, all amounts in cents:

- ACME hires GEN-1 (NORTH) and DRILL-1 (SOUTH) together in February:
  rental 100001, delivery 2501 less a 501 reversal, damage 12000 less a
  9000 claim credit, cleaning 1501 and a non-taxable ``other`` 777.
  ACME also has a January SAW-1 hire (20000, 15000 paid) with February
  cleaning 999 and late 4001, so statements carry an opening balance.
- BETA hires GEN-2 (NORTH) for 41000 in February, pays in full, then
  takes an 8888 charge recorded on 1 March, outside the February window
  but inside the all-time balances.
- GAMMA has a 333 rental charge on a rental with no reservation lines,
  which revenue and depot profit must attribute to ``unattributed``
  rather than drop, and pays it in full.
- Maintenance done in February costs NORTH 7500, SOUTH 1200 and the
  unbudgeted EAST 700; scheduled and in-progress work is committed
  only. Procurement ordered in February totals 65000, of which 40000
  is attributed through received assets and 25000 is not yet received.

February charges therefore total 153612 across 13 charges. The guide
in ``docs/guide-reports.md`` walks through the same figures.
"""

from __future__ import annotations

from typing import Any

import pytest

from conftest import (
    CREATED,
    audit_count,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_maintenance_order,
    insert_vendor,
    statement_charge_cents,
    statement_settlement_effect_cents,
)
from conftest import insert_charge as _charge
from conftest import insert_payment as _payment
from conftest import insert_purchase_order as _order
from conftest import insert_returned_rental as _rental
from kitward import budget as budget_module
from kitward import ledger_reports, reports, tax_reports
from kitward.store import Store

FEB_START = "2026-02-01T00:00:00Z"
MAR_START = "2026-03-01T00:00:00Z"
BUDGETS: dict[str, Any] = {
    "NORTH": 50_000,
    "SOUTH": {"maintenance_cents": 1_000, "procurement_cents": 25_000},
}


def _received_asset(
    store: Store,
    code: str,
    depot_id: int,
    depot_code: str,
    category_id: int,
    po_id: int,
    line_id: int,
) -> None:
    asset_id = insert_asset(store, code, depot_id, category_id)
    store.connection.execute(
        "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
        "VALUES ('tester', 'asset.create', 'asset', ?, ?, ?)",
        (
            asset_id,
            f"{code} at {depot_code} from purchase order {po_id} line {line_id}",
            CREATED,
        ),
    )


def seed_world(store: Store) -> None:
    """The February world described in the module docstring."""
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    east = insert_depot(store, "EAST")
    category = insert_category(store, "POWER")
    acme = insert_customer(store, "ACME")
    beta = insert_customer(store, "BETA")
    gamma = insert_customer(store, "GAMMA")
    gen1 = insert_asset(store, "GEN-1", north, category)
    drill = insert_asset(store, "DRILL-1", south, category)
    gen2 = insert_asset(store, "GEN-2", north, category)
    saw = insert_asset(store, "SAW-1", south, category)
    pump = insert_asset(store, "PUMP-1", east, category)

    # Rental 1: ACME, GEN-1 + DRILL-1 across NORTH and SOUTH.
    _rental(
        store,
        1,
        acme,
        [gen1, drill],
        checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-06T09:00:00Z",
        deposit_held_cents=50_000,
    )
    _charge(store, 1, "rental", 100_001, "2026-02-02T09:00:00Z")
    _charge(store, 1, "delivery", 2_501, "2026-02-02T10:00:00Z")
    _charge(store, 1, "delivery", -501, "2026-02-03T09:00:00Z")
    _charge(store, 1, "damage", 12_000, "2026-02-05T09:00:00Z")
    _charge(store, 1, "damage", -9_000, "2026-02-06T09:00:00Z")
    _charge(store, 1, "cleaning", 1_501, "2026-02-05T10:00:00Z")
    _charge(store, 1, "other", 777, "2026-02-07T09:00:00Z")
    _payment(store, acme, 1, "deposit", 50_000, "2026-02-02T09:00:00Z")
    _payment(store, acme, 1, "payment", 50_000, "2026-02-06T10:00:00Z")
    _payment(store, acme, 1, "refund", 1_000, "2026-02-07T10:00:00Z", "goodwill")
    _payment(store, acme, 1, "writeoff", 2_000, "2026-02-08T09:00:00Z")
    _payment(store, acme, 1, "refund", 20_000, "2026-02-12T09:00:00Z", "deposit refund partial")

    # Rental 2: BETA, GEN-2 at NORTH, paid in full in February; the
    # 1 March charge belongs to balances but not to February reports.
    _rental(
        store,
        2,
        beta,
        [gen2],
        checked_out_at="2026-02-04T09:00:00Z",
        due_at="2026-02-09T09:00:00Z",
        deposit_held_cents=75_000,
    )
    _charge(store, 2, "rental", 30_000, "2026-02-04T09:00:00Z")
    _charge(store, 2, "delivery", 1_000, "2026-02-04T10:00:00Z")
    _charge(store, 2, "late", 10_000, "2026-02-09T10:00:00Z")
    _charge(store, 2, "rental", 8_888, MAR_START)
    _payment(store, beta, 2, "deposit", 75_000, "2026-02-04T09:00:00Z")
    _payment(store, beta, 2, "payment", 41_000, "2026-02-10T09:00:00Z")

    # Rental 3: ACME's January SAW-1 hire, still settling in February.
    _rental(
        store,
        3,
        acme,
        [saw],
        checked_out_at="2026-01-15T09:00:00Z",
        due_at="2026-01-20T09:00:00Z",
        deposit_held_cents=10_000,
    )
    _charge(store, 3, "rental", 20_000, "2026-01-15T09:00:00Z")
    _charge(store, 3, "cleaning", 999, FEB_START)
    _charge(store, 3, "late", 4_001, "2026-02-10T09:00:00Z")
    _payment(store, acme, 3, "deposit", 10_000, "2026-01-15T09:00:00Z")
    _payment(store, acme, 3, "payment", 15_000, "2026-01-16T09:00:00Z")

    # Rental 4: GAMMA, no reservation lines, so its charge cannot be
    # split across depots and must land in ``unattributed``.
    _rental(
        store,
        4,
        gamma,
        [],
        checked_out_at="2026-02-11T09:00:00Z",
        due_at="2026-02-12T09:00:00Z",
        deposit_held_cents=0,
    )
    _charge(store, 4, "rental", 333, "2026-02-11T09:00:00Z")
    _payment(store, gamma, 4, "payment", 333, "2026-02-11T10:00:00Z")

    # Maintenance: done work is February cost, booked work is committed.
    for asset_id, starts_at, status, cost_cents in (
        (gen1, "2026-02-12T09:00:00Z", "done", 7_500),
        (drill, "2026-02-20T09:00:00Z", "done", 1_200),
        (pump, "2026-02-15T09:00:00Z", "done", 700),
        (gen2, "2026-02-25T09:00:00Z", "scheduled", 9_999),
        (saw, "2026-02-26T09:00:00Z", "in_progress", 3_000),
        (gen1, "2026-02-27T09:00:00Z", "cancelled", 444),
    ):
        insert_maintenance_order(
            store, asset_id, starts_at, status, cost_cents, ends_at="2026-03-05T00:00:00Z"
        )

    # Procurement ordered in February: three units at 20000, two of
    # them received (one per depot), plus one unreceived 5000 unit.
    vendor = insert_vendor(store, "VEND-1", "Vendor")
    po_id, line_id = _order(
        store,
        vendor,
        category,
        status="partially_received",
        ordered_at="2026-02-10T09:00:00Z",
        quantity=3,
        received=2,
        unit_cost_cents=20_000,
    )
    _received_asset(store, "NEW-1", north, "NORTH", category, po_id, line_id)
    _received_asset(store, "NEW-2", south, "SOUTH", category, po_id, line_id)
    _order(
        store,
        vendor,
        category,
        status="placed",
        ordered_at="2026-02-21T09:00:00Z",
        quantity=1,
        received=0,
        unit_cost_cents=5_000,
    )
    _order(
        store,
        vendor,
        category,
        status="draft",
        ordered_at=None,
        quantity=1,
        received=0,
        unit_cost_cents=99_000,
    )
    _order(
        store,
        vendor,
        category,
        status="cancelled",
        ordered_at="2026-02-15T09:00:00Z",
        quantity=1,
        received=0,
        unit_cost_cents=88_000,
    )


@pytest.fixture()
def world(store: Store) -> Store:
    seed_world(store)
    return store


def test_revenue_total_by_kind_and_by_depot_agree(world: Store) -> None:
    revenue = reports.revenue(world, FEB_START, MAR_START)
    assert revenue["total_cents"] == 153_612
    assert revenue["charge_count"] == 13
    # The 999 cleaning charge at the first February instant is in; the
    # 8888 charge at the first March instant is out (half-open window).
    assert revenue["by_kind"] == [
        {"kind": "cleaning", "total_cents": 2_500, "charge_count": 2},
        {"kind": "damage", "total_cents": 3_000, "charge_count": 2},
        {"kind": "delivery", "total_cents": 3_000, "charge_count": 3},
        {"kind": "late", "total_cents": 14_001, "charge_count": 2},
        {"kind": "other", "total_cents": 777, "charge_count": 1},
        {"kind": "rental", "total_cents": 130_334, "charge_count": 3},
    ]
    # Rental 1 splits evenly across NORTH and SOUTH with the remainder
    # cents to NORTH, the first depot in code order: of its 107279,
    # NORTH takes 53641 and SOUTH 53638. BETA's 41000 is all NORTH,
    # ACME's February SAW-1 charges (5000) are all SOUTH, and GAMMA's
    # lineless 333 is unattributed rather than dropped.
    assert revenue["by_depot"] == [
        {"depot_code": "NORTH", "total_cents": 94_641},
        {"depot_code": "SOUTH", "total_cents": 58_638},
        {"depot_code": "unattributed", "total_cents": 333},
    ]
    assert sum(row["total_cents"] for row in revenue["by_kind"]) == 153_612
    assert sum(row["total_cents"] for row in revenue["by_depot"]) == 153_612


def test_adjacent_revenue_windows_sum_to_the_whole(world: Store) -> None:
    january = reports.revenue(world, "2026-01-01T00:00:00Z", FEB_START)
    february = reports.revenue(world, FEB_START, MAR_START)
    march = reports.revenue(world, MAR_START, "2026-04-01T00:00:00Z")
    assert (january["total_cents"], january["charge_count"]) == (20_000, 1)
    assert (march["total_cents"], march["charge_count"]) == (8_888, 1)
    whole = reports.revenue(world, "2026-01-01T00:00:00Z", "2026-04-01T00:00:00Z")
    assert whole["total_cents"] == 182_500
    assert whole["charge_count"] == 15
    assert (
        january["total_cents"] + february["total_cents"] + march["total_cents"]
        == whole["total_cents"]
    )
    # Splitting February in half at a charge instant keeps the total:
    # the damage credit at 2026-02-06T09:00:00Z belongs to the second
    # half, never to both.
    first = reports.revenue(world, FEB_START, "2026-02-06T09:00:00Z")
    second = reports.revenue(world, "2026-02-06T09:00:00Z", MAR_START)
    assert first["total_cents"] + second["total_cents"] == 153_612
    assert first["charge_count"] + second["charge_count"] == 13


def test_tax_summary_reconciles_with_revenue(world: Store) -> None:
    tax = tax_reports.tax_summary(world, FEB_START, MAR_START, 10)
    revenue = reports.revenue(world, FEB_START, MAR_START)
    assert tax["charges_total_cents"] == revenue["total_cents"] == 153_612
    assert tax["charge_count"] == revenue["charge_count"] == 13
    # Every revenue kind appears in the tax rows with the same net,
    # split into gross and adjustments: the delivery reversal and the
    # damage credit are the only negative charges.
    revenue_by_kind = {row["kind"]: row["total_cents"] for row in revenue["by_kind"]}
    for row in tax["by_kind"]:
        assert row["total_cents"] == revenue_by_kind[row["kind"]]
        assert row["gross_cents"] + row["adjustments_cents"] == row["total_cents"]
    assert tax["gross_charges_cents"] == 163_113
    assert tax["adjustments_cents"] == -9_501
    # Only the 777 ``other`` charge is non-taxable, so the base is the
    # revenue total less 777 and tax is 10% of it, half away from zero.
    assert tax["non_taxable_cents"] == 777
    assert tax["gross_taxable_cents"] == 162_336
    assert tax["taxable_adjustments_cents"] == -9_501
    assert tax["net_taxable_cents"] == 152_835
    assert tax["taxable_base_cents"] == 152_835
    assert tax["tax_cents"] == 15_284
    assert tax["total_with_tax_cents"] == 168_896
    # Payments: settlements in cash, the write-off apart, and deposit
    # custody never mixed into either.
    assert tax["payments_received_cents"] == 91_333
    assert tax["payment_count"] == 3
    assert tax["refunds_cents"] == 1_000
    assert tax["writeoffs_cents"] == 2_000
    assert tax["net_cash_received_cents"] == 90_333
    assert tax["deposits_received_cents"] == 125_000
    assert tax["deposit_refunds_cents"] == 20_000
    # The flat CSV rows carry the same headline figures.
    rows = {(row["section"], row["item"]): row["amount_cents"] for row in tax["csv_rows"]}
    assert rows[("charges", "total")] == 153_612
    assert rows[("tax", "taxable_base")] == 152_835
    assert rows[("tax", "tax")] == 15_284
    assert rows[("payments", "net_cash_received")] == 90_333
    assert rows[("custody", "deposits_received")] == 125_000
    assert rows[("month:2026-02", "charges_total")] == 153_612


def test_monthly_tax_sums_back_except_rounding(world: Store) -> None:
    tax = tax_reports.tax_summary(world, "2026-01-01T00:00:00Z", "2026-04-01T00:00:00Z", 10)
    assert tax["charges_total_cents"] == 182_500
    months = tax["monthly_breakdown"]
    assert [row["month"] for row in months] == ["2026-01", "2026-02", "2026-03"]
    assert [row["charges_total_cents"] for row in months] == [20_000, 153_612, 8_888]
    assert [row["payments_received_cents"] for row in months] == [15_000, 91_333, 0]
    assert sum(row["charges_total_cents"] for row in months) == tax["charges_total_cents"]
    assert sum(row["payments_received_cents"] for row in months) == tax["payments_received_cents"]
    # Tax is modelled per month and for the whole period separately,
    # so the monthly figures (2000 + 15284 + 889) can differ from the
    # period figure by rounding cents; neither is forced to agree.
    assert [row["tax_cents"] for row in months] == [2_000, 15_284, 889]
    assert tax["taxable_base_cents"] == 181_723
    assert tax["tax_cents"] == 18_172
    assert sum(row["tax_cents"] for row in months) == tax["tax_cents"] + 1


def test_statements_reconcile_with_balances_and_revenue(world: Store) -> None:
    balances = {row["customer_code"]: row for row in reports.customer_balances(world)}
    # Balances are all-time: ACME carries January in, BETA carries the
    # 1 March charge, GAMMA is square. Deposit custody is separate.
    assert balances["ACME"] == {
        "customer_code": "ACME",
        "name": "Customer ACME",
        "charges_cents": 132_279,
        "payments_cents": 66_000,
        "balance_cents": 66_279,
        "deposit_held_cents": 40_000,
    }
    assert balances["BETA"]["charges_cents"] == 49_888
    assert balances["BETA"]["payments_cents"] == 41_000
    assert balances["BETA"]["balance_cents"] == 8_888
    assert balances["BETA"]["deposit_held_cents"] == 75_000
    assert balances["GAMMA"]["balance_cents"] == 0
    assert sum(row["charges_cents"] for row in balances.values()) == 182_500
    assert sum(row["payments_cents"] for row in balances.values()) == 107_333
    assert sum(row["balance_cents"] for row in balances.values()) == 75_167
    assert sum(row["deposit_held_cents"] for row in balances.values()) == 115_000
    # All-time charges are January plus February plus March revenue;
    # all-time settlements are January's 15000 plus February's cash
    # and write-off from the tax summary (90333 + 2000).
    tax = tax_reports.tax_summary(world, FEB_START, MAR_START, 10)
    february_settlements = tax["net_cash_received_cents"] + tax["writeoffs_cents"]
    assert february_settlements == 92_333
    assert 15_000 + february_settlements == 107_333

    # ACME's February statement opens where January left off and closes
    # on the all-time balance, because nothing of ACME's falls after
    # February. Its February charge lines are ACME's share of February
    # revenue: rental 1's 107279 plus rental 3's 5000.
    statement = ledger_reports.customer_statement(world, "ACME", FEB_START, MAR_START)
    assert statement["opening_balance_cents"] == 5_000
    assert statement["opening_custody_held_cents"] == 10_000
    assert statement_charge_cents(statement) == 112_279
    assert statement_settlement_effect_cents(statement) == -51_000
    assert statement["closing_balance_cents"] == balances["ACME"]["balance_cents"] == 66_279
    assert statement["closing_custody_held_cents"] == 40_000
    # Custody lines never move the balance: the running balance only
    # changes on charge and settlement lines.
    for line in statement["lines"]:
        if line["kind"] in {"deposit_held", "deposit_refund"}:
            assert line["balance_effect_cents"] == 0
    # February custody flow (50000 held, 20000 refunded) plus the
    # opening 10000 is the closing custody. Across all customers the
    # tax summary's February custody flow nets to 105000, which is
    # ACME's 30000 plus BETA's 75000 deposit.
    assert statement["closing_custody_held_cents"] == 10_000 + 50_000 - 20_000
    assert tax["deposits_received_cents"] - tax["deposit_refunds_cents"] == 105_000

    # BETA's February statement closes at zero even though the all-time
    # balance is 8888: the March charge is outside the window. The
    # unwindowed statement closes on the balance.
    beta_february = ledger_reports.customer_statement(world, "BETA", FEB_START, MAR_START)
    assert beta_february["opening_balance_cents"] == 0
    assert beta_february["closing_balance_cents"] == 0
    assert beta_february["closing_custody_held_cents"] == 75_000
    beta_all = ledger_reports.customer_statement(world, "BETA")
    assert beta_all["closing_balance_cents"] == balances["BETA"]["balance_cents"] == 8_888

    # Every customer's February charge lines sum to February revenue.
    february_charges = sum(
        statement_charge_cents(ledger_reports.customer_statement(world, code, FEB_START, MAR_START))
        for code in ("ACME", "BETA", "GAMMA")
    )
    assert february_charges == 153_612


def test_aging_buckets_sum_to_outstanding_balances(world: Store) -> None:
    aging = ledger_reports.receivables_aging(world, "2026-03-08T09:00:00Z")
    # GAMMA owes nothing and is omitted. ACME's balance is allocated
    # oldest-due first: rental 3 (due 20 January, 47 days) still
    # carries 10000, rental 1 (due 6 February, exactly 30 days)
    # carries the remaining 56279. BETA's 8888 sits on rental 2, due
    # 9 February, 27 days past due.
    assert [row["customer_code"] for row in aging["customers"]] == ["ACME", "BETA"]
    acme, beta = aging["customers"]
    assert acme["balance_cents"] == 66_279
    assert acme["current_cents"] == 0
    assert acme["days_1_30_cents"] == 56_279
    assert acme["days_31_60_cents"] == 10_000
    assert acme["days_61_90_cents"] == 0
    assert acme["days_over_90_cents"] == 0
    assert acme["oldest_due_at"] == "2026-01-20T09:00:00Z"
    assert beta["balance_cents"] == 8_888
    assert beta["days_1_30_cents"] == 8_888
    assert aging["totals"] == {
        "balance_cents": 75_167,
        "current_cents": 0,
        "days_1_30_cents": 65_167,
        "days_31_60_cents": 10_000,
        "days_61_90_cents": 0,
        "days_over_90_cents": 0,
    }
    outstanding = reports.customer_balances(world, only_outstanding=True)
    assert sum(row["balance_cents"] for row in outstanding) == aging["totals"]["balance_cents"]


def test_depot_profit_reconciles_with_revenue_and_tax(world: Store) -> None:
    profit = reports.depot_profit(world, FEB_START, MAR_START)
    revenue = reports.revenue(world, FEB_START, MAR_START)
    # Every depot is listed, EAST at zero revenue, plus unattributed.
    assert profit["depots"] == [
        {
            "depot_code": "EAST",
            "gross_revenue_cents": 0,
            "delivery_reversals_cents": 0,
            "delivery_fees_net_cents": 0,
            "revenue_cents": 0,
            "maintenance_cost_cents": 700,
            "profit_cents": -700,
        },
        {
            "depot_code": "NORTH",
            "gross_revenue_cents": 94_892,
            "delivery_reversals_cents": 251,
            "delivery_fees_net_cents": 2_000,
            "revenue_cents": 94_641,
            "maintenance_cost_cents": 7_500,
            "profit_cents": 87_141,
        },
        {
            "depot_code": "SOUTH",
            "gross_revenue_cents": 58_888,
            "delivery_reversals_cents": 250,
            "delivery_fees_net_cents": 1_000,
            "revenue_cents": 58_638,
            "maintenance_cost_cents": 1_200,
            "profit_cents": 57_438,
        },
        {
            "depot_code": "unattributed",
            "gross_revenue_cents": 333,
            "delivery_reversals_cents": 0,
            "delivery_fees_net_cents": 0,
            "revenue_cents": 333,
            "maintenance_cost_cents": 0,
            "profit_cents": 333,
        },
    ]
    assert profit["totals"] == {
        "gross_revenue_cents": 154_113,
        "delivery_reversals_cents": 501,
        "delivery_fees_net_cents": 3_000,
        "revenue_cents": 153_612,
        "maintenance_cost_cents": 9_400,
        "profit_cents": 144_212,
    }
    # Depot revenue is the revenue report's by-depot split, EAST aside.
    by_depot = {row["depot_code"]: row["total_cents"] for row in revenue["by_depot"]}
    for row in profit["depots"]:
        assert row["revenue_cents"] == by_depot.get(row["depot_code"], 0)
        assert row["gross_revenue_cents"] - row["delivery_reversals_cents"] == row["revenue_cents"]
        assert row["revenue_cents"] - row["maintenance_cost_cents"] == row["profit_cents"]
    # Gross revenue excludes only the negative delivery charge; the
    # damage credit stays inside gross, unlike the tax report's gross,
    # which excludes every negative charge. The two gross figures
    # therefore differ by exactly the 9000 damage credit.
    tax = tax_reports.tax_summary(world, FEB_START, MAR_START, 10)
    assert profit["totals"]["gross_revenue_cents"] - tax["gross_charges_cents"] == -9_000
    # Net delivery fees are already inside revenue and match the
    # revenue report's delivery kind; they are not subtracted again.
    delivery_kind = next(row for row in revenue["by_kind"] if row["kind"] == "delivery")
    assert profit["totals"]["delivery_fees_net_cents"] == delivery_kind["total_cents"] == 3_000
    # Scheduled and in-progress maintenance is not yet a cost.
    assert profit["totals"]["maintenance_cost_cents"] == 7_500 + 1_200 + 700


def test_budget_reconciles_with_depot_profit(world: Store) -> None:
    budget = budget_module.budget_report(world, BUDGETS, 2026, 2)
    profit = reports.depot_profit(world, FEB_START, MAR_START)
    assert budget["starts_at"] == FEB_START
    assert budget["ends_at"] == MAR_START
    rows = {row["depot_code"]: row for row in budget["depots"]}
    assert sorted(rows) == ["EAST", "NORTH", "SOUTH"]

    # Maintenance spend is depot profit's maintenance cost, depot by
    # depot, including unbudgeted EAST. Booked-but-not-done work is
    # committed only, and the cancelled order counts nowhere.
    profit_maintenance = {
        row["depot_code"]: row["maintenance_cost_cents"] for row in profit["depots"]
    }
    for code in ("NORTH", "SOUTH", "EAST"):
        assert rows[code]["maintenance"]["spend_cents"] == profit_maintenance[code]
    assert rows["NORTH"]["maintenance_committed_cents"] == 9_999
    assert rows["SOUTH"]["maintenance_committed_cents"] == 3_000
    assert rows["EAST"]["maintenance_committed_cents"] == 0

    # Procurement is recognised at order time: 65000 ordered, 40000
    # attributed through the two received assets, 25000 unattributed.
    assert rows["NORTH"]["procurement"]["spend_cents"] == 20_000
    assert rows["SOUTH"]["procurement"]["spend_cents"] == 20_000
    assert rows["EAST"]["procurement"]["spend_cents"] == 0
    assert budget["totals"]["ordered_procurement_cents"] == 65_000
    assert budget["totals"]["unattributed_procurement_cents"] == 25_000
    attributed = sum(row["procurement"]["spend_cents"] for row in budget["depots"])
    assert attributed + budget["totals"]["unattributed_procurement_cents"] == 65_000

    # NORTH has a total budget only; SOUTH's components imply its
    # total and its maintenance line is over while the depot total is
    # under; EAST has spend and no budget, stated as such.
    assert rows["NORTH"]["total"] == {
        "budget_cents": 50_000,
        "spend_cents": 27_500,
        "variance_cents": 22_500,
        "over_budget": False,
        "over_by_cents": 0,
        "utilisation_percent": 55.0,
        "status": "under",
    }
    assert rows["NORTH"]["maintenance"]["budget_cents"] is None
    assert rows["NORTH"]["maintenance"]["status"] == "no_budget"
    assert rows["SOUTH"]["maintenance"]["budget_cents"] == 1_000
    assert rows["SOUTH"]["maintenance"]["variance_cents"] == -200
    assert rows["SOUTH"]["maintenance"]["over_budget"] is True
    assert rows["SOUTH"]["maintenance"]["utilisation_percent"] == 120.0
    assert rows["SOUTH"]["total"]["budget_cents"] == 26_000
    assert rows["SOUTH"]["total"]["spend_cents"] == 21_200
    assert rows["SOUTH"]["total"]["variance_cents"] == 4_800
    assert rows["SOUTH"]["total"]["utilisation_percent"] == 81.54
    assert rows["SOUTH"]["total"]["status"] == "under"
    assert rows["EAST"]["total"]["budget_cents"] is None
    assert rows["EAST"]["total"]["spend_cents"] == 700
    assert rows["EAST"]["total"]["status"] == "no_budget"
    assert budget["over_budget"] is False
    assert budget["over_budget_depots"] == []
    assert budget["at_risk_depots"] == []

    # Totals pair budgets with the budgeted depots' spend, while spend
    # totals cover every depot. Grand spend adds unattributed
    # procurement back, so it is maintenance plus everything ordered.
    totals = budget["totals"]
    assert totals["maintenance"]["budget_cents"] == 1_000
    assert totals["maintenance"]["budgeted_spend_cents"] == 1_200
    assert totals["maintenance"]["spend_cents"] == 9_400
    assert totals["maintenance"]["budgeted_depots"] == ["SOUTH"]
    assert totals["procurement"]["budget_cents"] == 25_000
    assert totals["procurement"]["budgeted_spend_cents"] == 20_000
    assert totals["procurement"]["spend_cents"] == 40_000
    assert totals["total"]["budget_cents"] == 76_000
    assert totals["total"]["budgeted_spend_cents"] == 48_700
    assert totals["total"]["spend_cents"] == 49_400
    assert totals["total"]["variance_cents"] == 27_300
    assert totals["maintenance_committed_cents"] == 12_999
    assert totals["grand_spend_cents"] == 74_400
    assert (
        totals["grand_spend_cents"]
        == profit["totals"]["maintenance_cost_cents"] + totals["ordered_procurement_cents"]
    )
    # Profit plus maintenance is revenue; budget grand spend is a
    # different question (spend, not income) and does not net off.
    assert (
        profit["totals"]["profit_cents"] + profit["totals"]["maintenance_cost_cents"]
        == profit["totals"]["revenue_cents"]
        == 153_612
    )

    flat = {row["depot_code"]: row for row in budget_module.budget_rows(budget)}
    assert flat["NORTH"]["spend_cents"] == 27_500
    assert flat["SOUTH"]["variance_cents"] == 4_800
    assert flat["EAST"]["budget_cents"] is None
    assert sum(row["spend_cents"] for row in flat.values()) == totals["total"]["spend_cents"]


def test_reports_are_read_only(world: Store) -> None:
    before = audit_count(world)
    reports.revenue(world, FEB_START, MAR_START)
    reports.depot_profit(world, FEB_START, MAR_START)
    reports.customer_balances(world)
    ledger_reports.customer_statement(world, "ACME", FEB_START, MAR_START)
    ledger_reports.receivables_aging(world, "2026-03-08T09:00:00Z")
    tax_reports.tax_summary(world, FEB_START, MAR_START, 10)
    budget_module.budget_report(world, BUDGETS, 2026, 2)
    assert audit_count(world) == before == 2
