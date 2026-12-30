"""Cross-report invariants on one January/February 2026 world.

Each analytics report is unit-tested in its own file; this file proves
the newer reports agree with each other and with the base ledger when
they describe the same rentals, cent for cent and second for second.
Where two reports deliberately measure different things (maintenance
ROI counts only rental/late/damage revenue, for example), the test
pins the exact difference instead of forcing a false equality.

The world, all amounts in cents:

- ACME hires GEN-1 in January (20000, 15000 paid, deposit returned),
  then GEN-1 (NORTH/POWER) and DRILL-1 (SOUTH/TOOL) together in
  February: rental 30001, damage 5000 less a 1000 credit, delivery
  2000, cleaning 1000; 20000 paid, a 1000 goodwill refund, a 2000
  write-off, and 10000 of the 30000 deposit refunded.
- BETA hires SAW-1 (NORTH/TOOL) in February for 15000 plus 3000 late,
  pays in full, deposit returned. ACME hires DRILL-1 again for 12000,
  pays 5000, deposit still held. GAMMA never rents. GEN-2 sits idle.
- Done maintenance in February costs 4000 (GEN-1) and 1000 (DRILL-1);
  a scheduled 9999 order is committed only.
- A draft and a cancelled reservation sit beside the four fulfilled
  ones, all created on 1 January, for the booking funnel.

February charges therefore total 67001 (gross 68001, credits 1000)
across 8 charges and 3 rentals; all-time charges total 87001.
"""

from __future__ import annotations

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_maintenance_order,
    insert_payment,
    insert_reservation,
    insert_returned_rental,
)
from kitward import (
    asset_turnover,
    booking_funnel,
    cash_flow,
    customer_lifetime,
    customer_retention,
    customer_segments,
    demand_patterns,
    depot_efficiency,
    depot_performance,
    fleet_mix,
    maintenance_roi,
    profit_waterfall,
    reports,
    revenue_by_category,
    revenue_concentration,
    revenue_quality,
    working_capital,
)
from kitward.store import Store

JAN_START = "2026-01-01T00:00:00Z"
FEB_START = "2026-02-01T00:00:00Z"
MAR_START = "2026-03-01T00:00:00Z"
DAY = 86_400


def seed_world(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    acme = insert_customer(store, "ACME")
    beta = insert_customer(store, "BETA")
    insert_customer(store, "GAMMA")
    gen1 = insert_asset(store, "GEN-1", north, power, replacement_cents=1_000_000)
    drill = insert_asset(store, "DRILL-1", south, tool, replacement_cents=500_000)
    saw = insert_asset(store, "SAW-1", north, tool, replacement_cents=400_000)
    insert_asset(store, "GEN-2", south, power, replacement_cents=800_000)

    # Rental 1: ACME's January hire, partly paid, deposit returned.
    insert_returned_rental(
        store,
        1,
        acme,
        [gen1],
        checked_out_at="2026-01-05T09:00:00Z",
        due_at="2026-01-07T09:00:00Z",
        deposit_held_cents=20_000,
    )
    insert_charge(store, 1, "rental", 20_000, "2026-01-05T09:00:00Z")
    insert_payment(store, acme, 1, "deposit", 20_000, "2026-01-05T09:00:00Z")
    insert_payment(store, acme, 1, "payment", 15_000, "2026-01-06T09:00:00Z")
    insert_payment(store, acme, 1, "refund", 20_000, "2026-01-07T09:00:00Z", "deposit refund")

    # Rental 2: ACME, GEN-1 + DRILL-1 across depots and categories.
    insert_returned_rental(
        store,
        2,
        acme,
        [gen1, drill],
        checked_out_at="2026-02-03T09:00:00Z",
        due_at="2026-02-06T09:00:00Z",
        deposit_held_cents=30_000,
    )
    insert_charge(store, 2, "rental", 30_001, "2026-02-03T09:00:00Z")
    insert_charge(store, 2, "delivery", 2_000, "2026-02-03T10:00:00Z")
    insert_charge(store, 2, "damage", 5_000, "2026-02-05T09:00:00Z")
    insert_charge(store, 2, "damage", -1_000, "2026-02-06T09:00:00Z")
    insert_charge(store, 2, "cleaning", 1_000, "2026-02-06T10:00:00Z")
    insert_payment(store, acme, 2, "deposit", 30_000, "2026-02-03T09:00:00Z")
    insert_payment(store, acme, 2, "payment", 20_000, "2026-02-07T09:00:00Z")
    insert_payment(store, acme, 2, "refund", 1_000, "2026-02-08T09:00:00Z", "goodwill")
    insert_payment(store, acme, 2, "writeoff", 2_000, "2026-02-09T09:00:00Z")
    insert_payment(store, acme, 2, "refund", 10_000, "2026-02-10T09:00:00Z", "deposit refund part")

    # Rental 3: BETA, SAW-1, paid in full, deposit returned.
    insert_returned_rental(
        store,
        3,
        beta,
        [saw],
        checked_out_at="2026-02-10T09:00:00Z",
        due_at="2026-02-12T09:00:00Z",
        deposit_held_cents=10_000,
    )
    insert_charge(store, 3, "rental", 15_000, "2026-02-10T09:00:00Z")
    insert_charge(store, 3, "late", 3_000, "2026-02-12T10:00:00Z")
    insert_payment(store, beta, 3, "deposit", 10_000, "2026-02-10T09:00:00Z")
    insert_payment(store, beta, 3, "payment", 18_000, "2026-02-13T09:00:00Z")
    insert_payment(store, beta, 3, "refund", 10_000, "2026-02-14T09:00:00Z", "deposit refund")

    # Rental 4: ACME again, DRILL-1, partly paid, deposit still held.
    insert_returned_rental(
        store,
        4,
        acme,
        [drill],
        checked_out_at="2026-02-20T09:00:00Z",
        due_at="2026-02-22T09:00:00Z",
        deposit_held_cents=10_000,
    )
    insert_charge(store, 4, "rental", 12_000, "2026-02-20T09:00:00Z")
    insert_payment(store, acme, 4, "deposit", 10_000, "2026-02-20T09:00:00Z")
    insert_payment(store, acme, 4, "payment", 5_000, "2026-02-23T09:00:00Z")

    # Funnel filler: one draft, one cancelled, both created 1 January.
    insert_reservation(
        store,
        beta,
        [(saw, 10_000)],
        starts_at="2026-03-05T09:00:00Z",
        ends_at="2026-03-07T09:00:00Z",
        status="draft",
        quoted_cents=20_000,
    )
    insert_reservation(
        store,
        acme,
        [(gen1, 10_000)],
        starts_at="2026-03-10T09:00:00Z",
        ends_at="2026-03-11T09:00:00Z",
        status="cancelled",
        quoted_cents=10_000,
    )

    insert_maintenance_order(
        store, gen1, "2026-02-15T09:00:00Z", "done", 4_000, ends_at="2026-02-16T09:00:00Z"
    )
    insert_maintenance_order(
        store, drill, "2026-02-16T09:00:00Z", "done", 1_000, ends_at="2026-02-17T09:00:00Z"
    )
    insert_maintenance_order(
        store, saw, "2026-02-25T09:00:00Z", "scheduled", 9_999, ends_at="2026-02-26T09:00:00Z"
    )


@pytest.fixture()
def world(store: Store) -> Store:
    seed_world(store)
    return store


def test_february_revenue_agrees_everywhere(world: Store) -> None:
    revenue = reports.revenue(world, FEB_START, MAR_START)
    breakdown = revenue_by_category.revenue_breakdown(world, FEB_START, MAR_START)
    waterfall = profit_waterfall.profit_waterfall(world, FEB_START, MAR_START)
    concentration = revenue_concentration.concentration_report(world, FEB_START, MAR_START)
    quality = revenue_quality.revenue_quality_report(world, FEB_START, MAR_START, as_of=MAR_START)
    flow = cash_flow.cash_flow(world, FEB_START, MAR_START)

    assert revenue["total_cents"] == 67_001
    assert revenue["charge_count"] == 8
    assert breakdown["totals"]["total_cents"] == 67_001
    assert breakdown["totals"]["gross_cents"] == 68_001
    assert breakdown["totals"]["credits_cents"] == 1_000
    assert breakdown["totals"]["charge_count"] == 8
    assert breakdown["totals"]["rental_count"] == 3
    assert waterfall["totals"]["gross_billed_revenue_cents"] == 68_001
    assert waterfall["totals"]["credits_cents"] == 1_000
    assert waterfall["totals"]["net_revenue_cents"] == 67_001
    assert concentration["totals"] == {
        "gross_cents": 68_001,
        "credits_cents": 1_000,
        "net_cents": 67_001,
        "charge_count": 8,
        "rental_count": 3,
        "unattributed_cents": 0,
    }
    assert quality["totals"]["gross_cents"] == 68_001
    assert quality["totals"]["credits_cents"] == 1_000
    assert quality["totals"]["net_cents"] == 67_001
    assert quality["totals"]["charge_count"] == 8
    assert flow["totals"]["billed_gross_cents"] == 68_001
    assert flow["totals"]["billed_credits_cents"] == 1_000
    assert flow["totals"]["billed_net_cents"] == 67_001
    assert flow["totals"]["charge_count"] == 8

    # Every slicing of the same charges sums back to the same total:
    # by kind, by depot, by category, by month and by cell. Rental 2
    # splits across NORTH/SOUTH and POWER/TOOL with the odd cent to
    # the first line, so NORTH and POWER each carry 18501 of it.
    assert {row["kind"]: row["total_cents"] for row in breakdown["by_kind"]} == {
        "rental": 57_001,
        "late": 3_000,
        "damage": 4_000,
        "cleaning": 1_000,
        "delivery": 2_000,
        "other": 0,
    }
    assert {row["depot_code"]: row["total_cents"] for row in breakdown["by_depot"]} == {
        "NORTH": 36_501,
        "SOUTH": 30_500,
    }
    assert {row["category_code"]: row["total_cents"] for row in breakdown["by_category"]} == {
        "POWER": 18_501,
        "TOOL": 48_500,
    }
    assert sum(row["total_cents"] for row in breakdown["by_month"]) == 67_001
    assert sum(row["total_cents"] for row in breakdown["cells"]) == 67_001
    assert {row["depot_code"]: row["total_cents"] for row in revenue["by_depot"]} == {
        "NORTH": 36_501,
        "SOUTH": 30_500,
    }
    # Concentration dimensions carry the same gross in every view.
    for dimension in concentration["dimensions"].values():
        assert sum(row["gross_cents"] for row in dimension["entities"]) == 68_001
        assert sum(row["net_cents"] for row in dimension["entities"]) == 67_001


def test_waterfall_steps_and_depot_profit_agree(world: Store) -> None:
    waterfall = profit_waterfall.profit_waterfall(world, FEB_START, MAR_START)
    profit = reports.depot_profit(world, FEB_START, MAR_START)
    scorecard = depot_performance.depot_scorecard(world, FEB_START, MAR_START)
    efficiency = depot_efficiency.efficiency_report(world, FEB_START, MAR_START)

    # Net 67001 less done maintenance 5000 is gross profit 62001;
    # less the 2000 write-off is operating profit 60001. The scheduled
    # 9999 order is a memo figure, never subtracted.
    assert waterfall["totals"]["maintenance_cost_cents"] == 5_000
    assert waterfall["totals"]["gross_profit_cents"] == 62_001
    assert waterfall["totals"]["writeoff_cents"] == 2_000
    assert waterfall["totals"]["operating_profit_cents"] == 60_001
    assert waterfall["memo"]["maintenance_committed_cents"] == 9_999
    steps = {row["step"]: row for row in waterfall["steps"]}
    assert steps["gross_billed_revenue"]["cumulative_cents"] == 68_001
    assert steps["net_revenue"]["cumulative_cents"] == 67_001
    assert steps["gross_profit"]["cumulative_cents"] == 62_001
    assert steps["operating_profit"]["cumulative_cents"] == 60_001
    assert (
        sum(row["amount_cents"] for row in waterfall["steps"] if row["kind"] == "deduction")
        == -8_000
    )
    assert sum(row["operating_profit_cents"] for row in waterfall["by_depot"]) == 60_001
    assert sum(row["operating_profit_cents"] for row in waterfall["by_month"]) == 60_001

    # Depot profit, the scorecard and depot efficiency all stop at
    # gross profit: none of them deducts the customer write-off.
    assert profit["totals"]["revenue_cents"] == 67_001
    assert profit["totals"]["maintenance_cost_cents"] == 5_000
    assert profit["totals"]["profit_cents"] == 62_001
    assert scorecard["totals"]["revenue_cents"] == 67_001
    assert scorecard["totals"]["maintenance_cost_cents"] == 5_000
    assert scorecard["totals"]["profit_cents"] == 62_001
    assert efficiency["reconciled_totals"]["revenue_cents"] == 67_001
    assert efficiency["reconciled_totals"]["maintenance_cost_cents"] == 5_000
    assert efficiency["reconciled_totals"]["profit_cents"] == 62_001
    by_depot = {row["depot_code"]: row for row in waterfall["by_depot"]}
    assert by_depot["NORTH"]["net_revenue_cents"] == 36_501
    assert by_depot["NORTH"]["maintenance_cost_cents"] == 4_000
    assert by_depot["SOUTH"]["net_revenue_cents"] == 30_500
    assert by_depot["SOUTH"]["maintenance_cost_cents"] == 1_000


def test_cash_quality_and_balances_agree(world: Store) -> None:
    flow = cash_flow.cash_flow(world, FEB_START, MAR_START)
    quality = revenue_quality.revenue_quality_report(world, FEB_START, MAR_START, as_of=MAR_START)
    balances = {row["customer_code"]: row for row in reports.customer_balances(world)}
    capital = working_capital.working_capital_report(world, as_of=MAR_START)

    # February cash: 43000 paid in, 1000 goodwill refund out, 50000
    # deposits in, 20000 deposit refunds out. Write-offs are not cash.
    totals = flow["totals"]
    assert totals["payments_in_cents"] == 43_000
    assert totals["refunds_out_cents"] == 1_000
    assert totals["deposits_in_cents"] == 50_000
    assert totals["deposit_refunds_out_cents"] == 20_000
    assert totals["writeoff_cents"] == 2_000
    assert totals["net_cash_cents"] == 72_000
    assert totals["receivables_change_cents"] == 23_001
    assert totals["custody_change_cents"] == 30_000
    assert sum(row["net_cash_cents"] for row in flow["weeks"]) == 72_000
    assert flow["weeks"][-1]["cumulative_net_cash_cents"] == 72_000

    # Revenue quality sees the same February cohort: cash collected
    # 42000 net of the goodwill refund, outstanding exactly the
    # receivables change, deposit movements only as a memo.
    assert quality["totals"]["cash_collected_cents"] == 42_000
    assert quality["totals"]["writeoff_cents"] == 2_000
    assert quality["totals"]["outstanding_cents"] == 23_001
    # The deposit memo is gross custody movement (50000 in plus 20000
    # refunded), beside the figures, never inside outstanding.
    assert quality["totals"]["deposit_memo_cents"] == 70_000
    assert (
        quality["totals"]["net_cents"]
        - quality["totals"]["cash_collected_cents"]
        - quality["totals"]["writeoff_cents"]
        == totals["receivables_change_cents"]
    )

    # All-time balances: ACME owes 28001 (January's 5000 shortfall plus
    # February's 23001), BETA and GAMMA owe nothing. Custody held is
    # ACME's 20000 unrefunded plus 10000 still held, never netted.
    assert balances["ACME"]["charges_cents"] == 69_001
    assert balances["ACME"]["payments_cents"] == 41_000
    assert balances["ACME"]["balance_cents"] == 28_001
    assert balances["ACME"]["deposit_held_cents"] == 30_000
    assert balances["BETA"]["balance_cents"] == 0
    assert balances["GAMMA"]["balance_cents"] == 0
    assert 5_000 + totals["receivables_change_cents"] == balances["ACME"]["balance_cents"]

    assert capital["totals"]["receivables_cents"] == 28_001
    assert capital["totals"]["customer_credit_cents"] == 0
    assert capital["totals"]["deposit_custody_held_cents"] == 30_000
    assert capital["totals"]["net_working_capital_cents"] == -1_999
    assert capital["totals"]["trailing_billed_net_cents"] == 87_001
    rows = working_capital.working_capital_rows(capital)
    assert (
        sum(row["signed_cents"] for row in rows if row["side"] in {"asset", "liability"}) == -1_999
    )
    assert {row["component"]: row["signed_cents"] for row in rows}["net_working_capital"] == -1_999


def test_customer_value_views_agree(world: Store) -> None:
    lifetime = customer_lifetime.lifetime_report(world, as_of=MAR_START)
    segments = customer_segments.segment_report(world, as_of=MAR_START)
    retention = customer_retention.retention_report(world, as_of=MAR_START)
    balances = {row["customer_code"]: row for row in reports.customer_balances(world)}

    # All-time net charges on completed rentals: ACME 69001 over three
    # hires, BETA 18000 over one, GAMMA nothing. Every customer view
    # must carry the same 87001, however it slices time.
    assert lifetime["totals"]["historical_value_cents"] == 87_001
    assert lifetime["totals"]["gross_cents"] == 88_001
    assert segments["totals"]["monetary_cents"] == 87_001
    assert segments["totals"]["rated_monetary_cents"] == 87_001
    assert segments["totals"]["completed_rentals"] == 4
    assert segments["totals"]["never_rented_count"] == 1
    assert retention["totals"]["spend_cents"] == 87_001
    assert retention["totals"]["completed_rentals"] == 4
    assert retention["totals"]["cohort_customer_count"] == 2
    assert retention["totals"]["never_rented_count"] == 1
    assert sum(row["charges_cents"] for row in balances.values()) == 87_001

    by_code = {row["customer_code"]: row for row in lifetime["customers"]}
    assert by_code["ACME"]["historical_value_cents"] == 69_001
    assert by_code["BETA"]["historical_value_cents"] == 18_000
    assert by_code["GAMMA"]["historical_value_cents"] == 0
    segment_rows = {row["customer_code"]: row for row in segments["customers"]}
    for code in ("ACME", "BETA", "GAMMA"):
        assert segment_rows[code]["monetary_cents"] == by_code[code]["historical_value_cents"]
    assert sum(row["monetary_cents"] for row in segments["segments"]) == 87_001
    assert sum(row["historical_value_cents"] for row in lifetime["cohorts"]) == 87_001
    # Retention attributes spend to checkout month: ACME's January
    # cohort spends 20000 in January and 49001 in February, BETA's
    # February cohort spends 18000; the cells sum to the same total.
    assert sum(row["spend_cents"] for row in customer_retention.retention_rows(retention)) == 87_001
    cohorts = {row["cohort"]: row for row in retention["cohorts"]}
    assert cohorts["2026-01"]["spend_cents"] == 69_001
    assert cohorts["2026-02"]["spend_cents"] == 18_000


def test_asset_views_agree(world: Store) -> None:
    turnover = asset_turnover.asset_turnover_report(world, FEB_START, MAR_START)
    roi = maintenance_roi.maintenance_roi_report(world, FEB_START, MAR_START)
    waterfall = profit_waterfall.profit_waterfall(world, FEB_START, MAR_START)

    # Turnover attributes every February charge to an asset line, so
    # its revenue is the whole 67001 and its maintenance cost is the
    # waterfall's 5000. GEN-2 earned nothing and is named idle.
    assert turnover["totals"]["revenue_cents"] == 67_001
    assert turnover["totals"]["gross_billed_cents"] == 68_001
    assert turnover["totals"]["credits_cents"] == 1_000
    assert turnover["totals"]["maintenance_cost_cents"] == 5_000
    assert turnover["totals"]["net_contribution_cents"] == 62_001
    assert turnover["totals"]["idle_rentable_assets"] == ["GEN-2"]
    assert turnover["totals"]["replacement_cents"] == 2_700_000
    by_asset = {row["asset_code"]: row for row in turnover["assets"]}
    assert by_asset["GEN-1"]["revenue_cents"] == 18_501
    assert by_asset["DRILL-1"]["revenue_cents"] == 30_500
    assert by_asset["SAW-1"]["revenue_cents"] == 18_000
    assert by_asset["GEN-2"]["revenue_cents"] == 0
    assert sum(row["revenue_cents"] for row in turnover["by_category"]) == 67_001
    assert sum(row["revenue_cents"] for row in turnover["by_depot"]) == 67_001

    # Maintenance ROI deliberately counts only rental, late and
    # damage revenue (57001 + 3000 + 4000), so it sits exactly the
    # delivery and cleaning kinds (3000) below turnover revenue,
    # while its cost and net reconcile on their own terms.
    assert roi["totals"]["revenue_cents"] == 64_001
    assert roi["totals"]["rental_revenue_cents"] == 57_001
    assert roi["totals"]["late_revenue_cents"] == 3_000
    assert roi["totals"]["damage_revenue_cents"] == 4_000
    assert turnover["totals"]["revenue_cents"] - roi["totals"]["revenue_cents"] == 3_000
    assert roi["totals"]["maintenance_cost_cents"] == 5_000
    assert roi["totals"]["net_cents"] == 59_001
    assert roi["totals"]["committed_cents"] == 9_999
    assert waterfall["totals"]["maintenance_cost_cents"] == roi["totals"]["maintenance_cost_cents"]
    assert sum(row["revenue_cents"] for row in roi["by_depot"]) == 64_001
    assert sum(row["revenue_cents"] for row in roi["by_category"]) == 64_001
    assert sum(row["revenue_cents"] for row in roi["by_month"]) == 64_001


def test_demand_and_fleet_views_agree(world: Store) -> None:
    demand = demand_patterns.demand_pattern_report(world, FEB_START, MAR_START)
    mix = fleet_mix.fleet_mix_report(world, FEB_START, MAR_START)
    scorecard = depot_performance.depot_scorecard(world, FEB_START, MAR_START)
    turnover = asset_turnover.asset_turnover_report(world, FEB_START, MAR_START)

    # February demand is three reservations over four lines and ten
    # asset-days: rental 2 takes two assets for three days, rentals 3
    # and 4 take one asset for two days each. The draft and cancelled
    # March reservations are not February demand.
    assert demand["totals"]["reservations"] == 3
    assert demand["totals"]["lines"] == 4
    assert demand["totals"]["distinct_assets"] == 3
    assert demand["totals"]["distinct_customers"] == 2
    assert demand["totals"]["asset_seconds"] == 10 * DAY
    assert demand["totals"]["asset_days"] == 10.0
    assert sum(row["asset_seconds"] for row in demand["by_category"]) == 10 * DAY
    assert sum(row["asset_seconds"] for row in demand["by_depot"]) == 10 * DAY
    assert sum(row["asset_seconds"] for row in demand["weekdays"]) == 10 * DAY
    assert sum(row["asset_seconds"] for row in demand["duration_bands"]) == 10 * DAY
    assert sum(row["asset_seconds"] for row in demand["hours"]) == 10 * DAY

    # Fleet mix books the same ten asset-days against four rentable
    # assets over 28 days, and attributes the same February revenue.
    assert mix["totals"]["rentable_fleet"] == 4
    assert mix["totals"]["booked_seconds"] == 10 * DAY
    assert mix["totals"]["demand_seconds"] == 10 * DAY
    assert mix["totals"]["capacity_seconds"] == 4 * 28 * DAY
    assert mix["totals"]["revenue_cents"] == 67_001
    assert mix["totals"]["replacement_cents"] == 2_700_000
    categories = {row["category_code"]: row for row in mix["categories"]}
    assert categories["POWER"]["demand_seconds"] == 3 * DAY
    assert categories["TOOL"]["demand_seconds"] == 7 * DAY
    assert categories["POWER"]["revenue_cents"] == 18_501
    assert categories["TOOL"]["revenue_cents"] == 48_500

    # The scorecard and turnover book the same seconds again; no
    # report invents or loses a booked day.
    assert scorecard["totals"]["booked_seconds"] == 10 * DAY
    assert turnover["totals"]["booked_seconds"] == 10 * DAY
    assert turnover["totals"]["rentable_booked_seconds"] == 10 * DAY


def test_funnel_counts_agree(world: Store) -> None:
    funnel = booking_funnel.funnel_report(world, JAN_START, FEB_START)
    retention = customer_retention.retention_report(world, as_of=MAR_START)

    # Six reservations were created in January; the four fulfilled
    # ones reached every stage, the draft and the cancelled one did
    # not. Outcomes partition the cohort exactly.
    totals = funnel["totals"]
    assert totals["created_count"] == 6
    assert totals["confirmed_count"] == 4
    assert totals["checked_out_count"] == 4
    assert totals["returned_count"] == 4
    assert totals["overall_conversion_percent"] == 66.67
    outcomes = funnel["outcomes"]
    assert outcomes["returned"]["count"] == 4
    assert outcomes["draft_pending"]["count"] == 1
    assert outcomes["cancelled"]["count"] == 1
    assert sum(row["count"] for row in outcomes.values()) == 6
    stages = {row["stage"]: row["count"] for row in funnel["stages"]}
    assert stages == {"created": 6, "confirmed": 4, "checked_out": 4, "returned": 4}
    assert sum(row["created_count"] for row in funnel["by_customer"]) == 6
    assert sum(row["returned_count"] for row in funnel["by_customer"]) == 4
    # Returned rentals are the completed rentals every customer view
    # counts, and February created nothing new.
    assert totals["returned_count"] == retention["totals"]["completed_rentals"]
    february = booking_funnel.funnel_report(world, FEB_START, MAR_START)
    assert february["totals"]["created_count"] == 0


def test_adjacent_windows_and_limits_preserve_totals(world: Store) -> None:
    january = profit_waterfall.profit_waterfall(world, JAN_START, FEB_START)
    february = profit_waterfall.profit_waterfall(world, FEB_START, MAR_START)
    whole = profit_waterfall.profit_waterfall(world, JAN_START, MAR_START)
    assert january["totals"]["net_revenue_cents"] == 20_000
    assert february["totals"]["net_revenue_cents"] == 67_001
    assert whole["totals"]["net_revenue_cents"] == 87_001
    assert (
        january["totals"]["net_revenue_cents"] + february["totals"]["net_revenue_cents"]
        == whole["totals"]["net_revenue_cents"]
    )
    assert whole["totals"]["maintenance_cost_cents"] == 5_000
    assert whole["totals"]["operating_profit_cents"] == 80_001
    assert [row["month"] for row in whole["by_month"]] == ["2026-01", "2026-02"]
    assert sum(row["net_revenue_cents"] for row in whole["by_month"]) == 87_001

    # A limit caps listed rows only; totals describe everyone in
    # every report that offers one.
    limited_lifetime = customer_lifetime.lifetime_report(world, as_of=MAR_START, limit=1)
    assert len(limited_lifetime["customers"]) == 1
    assert limited_lifetime["totals"]["historical_value_cents"] == 87_001
    limited_segments = customer_segments.segment_report(world, as_of=MAR_START, limit=1)
    assert limited_segments["totals"]["monetary_cents"] == 87_001
    limited_turnover = asset_turnover.asset_turnover_report(world, FEB_START, MAR_START, limit=1)
    assert len(limited_turnover["assets"]) == 1
    assert limited_turnover["totals"]["revenue_cents"] == 67_001
    limited_quality = revenue_quality.revenue_quality_report(
        world, FEB_START, MAR_START, as_of=MAR_START, limit=1
    )
    assert limited_quality["totals"]["net_cents"] == 67_001
    limited_mix = fleet_mix.fleet_mix_report(world, FEB_START, MAR_START, limit=1)
    assert limited_mix["totals"]["revenue_cents"] == 67_001
    limited_capital = working_capital.working_capital_report(world, as_of=MAR_START, limit=1)
    assert limited_capital["totals"]["receivables_cents"] == 28_001


def test_flat_rows_sum_to_totals(world: Store) -> None:
    waterfall = profit_waterfall.profit_waterfall(world, FEB_START, MAR_START)
    rows = profit_waterfall.waterfall_rows(waterfall)
    assert [row["step"] for row in rows] == [row["step"] for row in waterfall["steps"]]
    assert rows[-1]["cumulative_cents"] == 60_001

    breakdown = revenue_by_category.revenue_breakdown(world, FEB_START, MAR_START)
    flat = revenue_by_category.revenue_rows(breakdown)
    assert sum(row["total_cents"] for row in flat) == 67_001
    assert sum(row["total_cents"] for row in flat if row["category_code"] == "POWER") == 18_501
    assert sum(row["total_cents"] for row in flat if row["depot_code"] == "NORTH") == 36_501

    flow = cash_flow.cash_flow(world, FEB_START, MAR_START)
    assert sum(row["net_cash_cents"] for row in cash_flow.cash_flow_rows(flow)) == 72_000

    lifetime = customer_lifetime.lifetime_report(world, as_of=MAR_START)
    assert (
        sum(row["historical_value_cents"] for row in customer_lifetime.lifetime_rows(lifetime))
        == 87_001
    )
    segments = customer_segments.segment_report(world, as_of=MAR_START)
    assert sum(row["monetary_cents"] for row in customer_segments.segment_rows(segments)) == 87_001

    turnover = asset_turnover.asset_turnover_report(world, FEB_START, MAR_START)
    assert sum(row["revenue_cents"] for row in asset_turnover.turnover_rows(turnover)) == 67_001
    roi = maintenance_roi.maintenance_roi_report(world, FEB_START, MAR_START)
    assert sum(row["revenue_cents"] for row in maintenance_roi.maintenance_roi_rows(roi)) == 64_001
    mix = fleet_mix.fleet_mix_report(world, FEB_START, MAR_START)
    assert sum(row["revenue_cents"] for row in fleet_mix.mix_rows(mix)) == 67_001
    demand = demand_patterns.demand_pattern_report(world, FEB_START, MAR_START)
    demand_rows = demand_patterns.demand_pattern_rows(demand)
    # Five dimension views of the same ten asset-days.
    for dimension in ("hour", "weekday", "duration_band", "category", "depot"):
        assert (
            sum(row["asset_seconds"] for row in demand_rows if row["dimension"] == dimension)
            == 10 * DAY
        )


def test_analytics_reports_are_read_only(world: Store) -> None:
    before = audit_count(world)
    reports.revenue(world, FEB_START, MAR_START)
    revenue_by_category.revenue_breakdown(world, FEB_START, MAR_START)
    profit_waterfall.profit_waterfall(world, FEB_START, MAR_START)
    revenue_concentration.concentration_report(world, FEB_START, MAR_START)
    revenue_quality.revenue_quality_report(world, FEB_START, MAR_START, as_of=MAR_START)
    cash_flow.cash_flow(world, FEB_START, MAR_START)
    working_capital.working_capital_report(world, as_of=MAR_START)
    customer_lifetime.lifetime_report(world, as_of=MAR_START)
    customer_segments.segment_report(world, as_of=MAR_START)
    customer_retention.retention_report(world, as_of=MAR_START)
    depot_performance.depot_scorecard(world, FEB_START, MAR_START)
    depot_efficiency.efficiency_report(world, FEB_START, MAR_START)
    asset_turnover.asset_turnover_report(world, FEB_START, MAR_START)
    maintenance_roi.maintenance_roi_report(world, FEB_START, MAR_START)
    demand_patterns.demand_pattern_report(world, FEB_START, MAR_START)
    fleet_mix.fleet_mix_report(world, FEB_START, MAR_START)
    booking_funnel.funnel_report(world, JAN_START, FEB_START)
    assert audit_count(world) == before == 0
