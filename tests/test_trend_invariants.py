"""Cross-trend invariants on one January-April 2026 world, via the CLI.

Each trend report is unit-tested in its own file; this file proves the
trend families agree with each other when they describe the same
history. Where two families deliberately measure different things
(booking cohorts by creation month versus demand by hire month, kit
overlap double-counting a shared component, depreciation rounding at
different grains), the test pins the exact difference instead of
forcing a false equality.

The world, all amounts in cents:

- Depots NORTH/SOUTH, categories POWER/TOOL. Assets GEN-1 and GEN-2
  (NORTH/POWER), DRILL-1, SAW-1 and idle IDLE-1 (SOUTH/TOOL), all
  registered 1 January. Kits KIT-A (GEN-1 + DRILL-1) and KIT-B
  (GEN-2 + DRILL-1) share DRILL-1; KIT-EMPTY is empty. Customers
  ACME, BETA and idle GAMMA.
- Fulfilled hires: ACME takes GEN-1 for 2 days in January (20000,
  plus a 1000 damage credit in February), GEN-1 + DRILL-1 together
  for 3 days in February (rental 30001, cleaning 1000), DRILL-1 for
  2 days in April (12000), and a line-less rental billed 7777 in
  February less a 777 credit in March. BETA takes SAW-1 for 4 days
  in March (40000 rental, 3000 late) and GEN-2 for 1 day in April
  (10000 rental, 5000 damage).
- A draft booking created in February and a cancelled one created in
  March sit beside the six fulfilled reservations. Creation months
  deliberately differ from hire months for two bookings.
- Done maintenance: GEN-1 in February (4000, 2 days), DRILL-1 in
  March (1000, 1 day); a scheduled 9999 order in April is committed
  only. One 2000 write-off on the February joint hire.

Window charges therefore gross 128778, credits 1777, net 127001 over
11 charges; 7000 of the net is line-less and unattributed to any
asset, depot, category or kit, but it is ACME revenue throughout.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from conftest import (
    audit_count,
    cli_ok,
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
from kitward.store import Store

FROM = "2026-01-01T00:00:00Z"
TO = "2026-05-01T00:00:00Z"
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
    gen2 = insert_asset(store, "GEN-2", north, power, replacement_cents=500_000)
    drill = insert_asset(store, "DRILL-1", south, tool, replacement_cents=300_000)
    saw = insert_asset(store, "SAW-1", south, tool, replacement_cents=200_000)
    insert_asset(store, "IDLE-1", south, tool, replacement_cents=0)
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

    # (id, customer, assets, out, due, created, quoted)
    hires = [
        (
            1,
            acme,
            [gen1],
            "2026-01-05T09:00:00Z",
            "2026-01-07T09:00:00Z",
            "2026-01-02T09:00:00Z",
            20_000,
        ),
        (
            2,
            acme,
            [gen1, drill],
            "2026-02-10T09:00:00Z",
            "2026-02-13T09:00:00Z",
            "2026-02-01T09:00:00Z",
            31_001,
        ),
        (
            3,
            beta,
            [saw],
            "2026-03-05T09:00:00Z",
            "2026-03-09T09:00:00Z",
            "2026-02-20T09:00:00Z",
            43_000,
        ),
        (
            4,
            acme,
            [drill],
            "2026-04-06T09:00:00Z",
            "2026-04-08T09:00:00Z",
            "2026-03-15T09:00:00Z",
            12_000,
        ),
        (
            5,
            beta,
            [gen2],
            "2026-04-10T09:00:00Z",
            "2026-04-11T09:00:00Z",
            "2026-04-01T09:00:00Z",
            15_000,
        ),
        (
            6,
            acme,
            [],
            "2026-02-02T09:00:00Z",
            "2026-02-09T09:00:00Z",
            "2026-02-02T09:00:00Z",
            7_777,
        ),
    ]
    for rental_id, customer, assets, out, due, created, quoted in hires:
        insert_returned_rental(
            store,
            rental_id,
            customer,
            assets,
            checked_out_at=out,
            due_at=due,
            deposit_held_cents=0,
        )
        with store.transaction() as conn:
            conn.execute(
                "UPDATE reservations SET created_at = ?, quoted_cents = ? WHERE id = ?",
                (created, quoted, rental_id),
            )
    charges = [
        (1, "rental", 20_000, "2026-01-05T10:00:00Z"),
        (1, "damage", -1_000, "2026-02-06T10:00:00Z"),
        (2, "rental", 30_001, "2026-02-10T10:00:00Z"),
        (2, "cleaning", 1_000, "2026-02-11T10:00:00Z"),
        (6, "rental", 7_777, "2026-02-05T10:00:00Z"),
        (6, "rental", -777, "2026-03-05T10:00:00Z"),
        (3, "rental", 40_000, "2026-03-05T10:00:00Z"),
        (3, "late", 3_000, "2026-03-09T10:00:00Z"),
        (4, "rental", 12_000, "2026-04-06T10:00:00Z"),
        (5, "rental", 10_000, "2026-04-10T10:00:00Z"),
        (5, "damage", 5_000, "2026-04-11T10:00:00Z"),
    ]
    for rental_id, kind, amount, at in charges:
        insert_charge(store, rental_id, kind, amount, at)
    insert_payment(store, acme, 2, "writeoff", 2_000, "2026-02-20T10:00:00Z")

    draft = insert_reservation(
        store,
        acme,
        [(gen2, 15_000)],
        starts_at="2026-05-04T09:00:00Z",
        ends_at="2026-05-06T09:00:00Z",
        status="draft",
        quoted_cents=9_000,
    )
    cancelled = insert_reservation(
        store,
        beta,
        [(saw, 2_500)],
        starts_at="2026-05-11T09:00:00Z",
        ends_at="2026-05-13T09:00:00Z",
        status="cancelled",
        quoted_cents=8_000,
    )
    with store.transaction() as conn:
        conn.execute(
            "UPDATE reservations SET created_at = '2026-02-10T09:00:00Z' WHERE id = ?",
            (draft,),
        )
        conn.execute(
            "UPDATE reservations SET created_at = '2026-03-10T09:00:00Z' WHERE id = ?",
            (cancelled,),
        )
    insert_maintenance_order(
        store,
        gen1,
        "2026-02-15T09:00:00Z",
        "done",
        4_000,
        ends_at="2026-02-17T09:00:00Z",
    )
    insert_maintenance_order(
        store,
        drill,
        "2026-03-15T09:00:00Z",
        "done",
        1_000,
        ends_at="2026-03-16T09:00:00Z",
    )
    insert_maintenance_order(
        store,
        saw,
        "2026-04-15T09:00:00Z",
        "scheduled",
        9_999,
        ends_at="2026-04-16T09:00:00Z",
    )


@pytest.fixture()
def world(store: Store, tmp_path: Path) -> str:
    seed_world(store)
    return str(tmp_path / "kitward.db")


def trend(db: str, capsys: pytest.CaptureFixture[str], name: str, *extra: str) -> dict[str, Any]:
    document = cli_ok(db, capsys, "report", name, "--from", FROM, "--to", TO, *extra)
    assert isinstance(document, dict)
    return document


def by_code(entries: list[dict[str, Any]], field: str) -> dict[str, dict[str, Any]]:
    return {str(entry[field]): entry for entry in entries}


def test_revenue_trend_family_agrees_on_every_cent(
    world: str, capsys: pytest.CaptureFixture[str]
) -> None:
    asset = trend(world, capsys, "asset-revenue-trend")
    customer = trend(world, capsys, "customer-revenue-trend")
    depot = trend(world, capsys, "depot-revenue-trend")
    category = trend(world, capsys, "category-revenue-trend")
    kit = trend(world, capsys, "kit-revenue-trend")

    # The window itself, seen identically by every family.
    assert asset["totals"]["window_gross_revenue_cents"] == 128_778
    assert asset["totals"]["window_credits_cents"] == 1_777
    assert asset["totals"]["window_net_revenue_cents"] == 127_001
    assert customer["totals"]["gross_revenue_cents"] == 128_778
    assert customer["totals"]["credits_cents"] == 1_777
    assert customer["totals"]["net_cents"] == 127_001
    assert depot["totals"]["net_cents"] == 127_001
    assert category["totals"]["net_cents"] == 127_001
    assert kit["totals"]["window_net_cents"] == 127_001

    # Monthly nets agree month by month, not just in total.
    monthly = [20_000, 37_778, 42_223, 27_000]
    assert [m["net_cents"] for m in customer["fleet_months"]] == monthly
    assert [m["net_cents"] for m in depot["fleet_months"]] == monthly
    assert [m["net_cents"] for m in category["fleet_months"]] == monthly
    assert [m["net_cents"] for m in kit["fleet_months"]] == monthly
    # Asset fleet months are the attributed part; the line-less 7000
    # rides beside them and the two sum to the same monthly net.
    assert [m["net_revenue_cents"] for m in asset["fleet_months"]] == [
        20_000,
        30_001,
        43_000,
        27_000,
    ]
    assert [m["unattributed_net_revenue_cents"] for m in asset["fleet_months"]] == [
        0,
        7_777,
        -777,
        0,
    ]

    # The joint February hire splits by depot then asset code: GEN-1
    # (NORTH) takes the odd cent of the 30001 rental.
    assets = by_code(asset["assets"], "asset_code")
    assert assets["GEN-1"]["net_revenue_cents"] == 34_501
    assert assets["DRILL-1"]["net_revenue_cents"] == 27_500
    assert assets["SAW-1"]["net_revenue_cents"] == 43_000
    assert assets["GEN-2"]["net_revenue_cents"] == 15_000
    assert assets["IDLE-1"]["net_revenue_cents"] == 0
    assert asset["totals"]["net_revenue_cents"] == 120_001
    assert asset["totals"]["unattributed_net_revenue_cents"] == 7_000

    customers = by_code(customer["customers"], "customer_code")
    assert customers["ACME"]["net_cents"] == 69_001
    assert customers["BETA"]["net_cents"] == 58_000
    assert customers["GAMMA"]["net_cents"] == 0

    depots = by_code(depot["depots"], "depot_code")
    assert depots["NORTH"]["net_cents"] == 49_501
    assert depots["SOUTH"]["net_cents"] == 70_500
    assert depots["unattributed"]["net_cents"] == 7_000
    categories = by_code(category["categories"], "category_code")
    assert categories["POWER"]["net_cents"] == 49_501
    assert categories["TOOL"]["net_cents"] == 70_500
    assert categories["unattributed"]["net_cents"] == 7_000

    # Kits overlap on DRILL-1: kit-attributed revenue exceeds the
    # asset-attributed revenue of kit components by exactly DRILL-1's
    # double-counted 27500, and SAW-1 (in no kit) is absent.
    kits = by_code(kit["kits"], "kit_code")
    assert kits["KIT-A"]["net_revenue_cents"] == 62_001
    assert kits["KIT-B"]["net_revenue_cents"] == 42_500
    assert kits["KIT-EMPTY"]["net_revenue_cents"] == 0
    assert kit["totals"]["kit_attributed_net_cents"] == 104_501
    assert kit["totals"]["unattributed_net_cents"] == 7_000
    assert kit["totals"]["whole_kit_net_cents"] == 31_001
    assert kit["totals"]["partial_net_cents"] == 73_500
    assert (
        kit["totals"]["kit_attributed_net_cents"]
        == asset["totals"]["net_revenue_cents"] - 43_000 + 27_500
    )


def test_profit_trend_family_reconciles_with_exact_rounding_differences(
    world: str, capsys: pytest.CaptureFixture[str]
) -> None:
    asset = trend(world, capsys, "asset-profit-trend")
    customer = trend(world, capsys, "customer-profit-trend")
    depot = trend(world, capsys, "depot-profit-trend")
    category = trend(world, capsys, "category-profit-trend")
    kit = trend(world, capsys, "kit-profit-trend")

    # Operating profit is one number however it is cut: net 127001
    # less done maintenance 5000 less the 2000 write-off.
    assert asset["totals"]["net_revenue_cents"] == 127_001
    assert asset["totals"]["maintenance_cents"] == 5_000
    assert asset["totals"]["writeoff_cents"] == 2_000
    assert asset["totals"]["operating_profit_cents"] == 120_001
    assert depot["totals"]["operating_profit_cents"] == 120_001
    assert depot["totals"]["committed_maintenance_cents"] == 9_999
    depots = by_code(depot["depots"], "depot_code")
    assert depots["NORTH"]["operating_profit_cents"] == 45_501
    assert depots["SOUTH"]["operating_profit_cents"] == 69_500
    # The write-off names a customer, not a depot: it sits unattributed.
    assert depots["unattributed"]["operating_profit_cents"] == 5_000

    # Asset depreciation is allocated to the exact rounded window
    # wear per asset (120 days of 2,000,000 replacement over 10 years).
    assert asset["totals"]["depreciation_cents"] == 65_753
    assert asset["totals"]["profit_cents"] == 54_248
    assets = by_code(asset["assets"], "asset_code")
    assert assets["GEN-1"]["depreciation_cents"] == 32_877
    assert assets["GEN-2"]["depreciation_cents"] == 16_438
    assert assets["DRILL-1"]["depreciation_cents"] == 9_863
    assert assets["SAW-1"]["depreciation_cents"] == 6_575

    # Category depreciation rounds once per category-month instead,
    # which costs exactly 3 cents more over this window; the profit
    # difference is that rounding and nothing else.
    categories = by_code(category["categories"], "category_code")
    assert categories["POWER"]["depreciation_cents"] == 49_316
    assert categories["TOOL"]["depreciation_cents"] == 16_440
    assert sum(int(e["depreciation_cents"]) for e in category["categories"]) == 65_756
    assert sum(int(e["profit_cents"]) for e in category["categories"]) == 54_245
    assert categories["unattributed"]["profit_cents"] == 5_000

    # Customer profit wears only hire time and never sees maintenance:
    # ACME 69001 - 2000 write-off - 1780 wear, BETA 58000 - 356 wear.
    assert customer["totals"]["net_revenue_cents"] == 127_001
    assert customer["totals"]["writeoff_cents"] == 2_000
    assert customer["totals"]["depreciation_cents"] == 2_136
    assert customer["totals"]["profit_cents"] == 122_865
    customers = by_code(customer["customers"], "customer_code")
    assert customers["ACME"]["profit_cents"] == 65_221
    assert customers["BETA"]["profit_cents"] == 57_644
    assert customers["GAMMA"]["profit_cents"] == 0

    # Kit profit double-counts the shared component's costs exactly
    # as kit revenue double-counts its shares.
    assert kit["totals"]["window_net_cents"] == 127_001
    assert kit["totals"]["kit_attributed_net_cents"] == 104_501
    assert kit["totals"]["kit_maintenance_cents"] == 6_000
    assert kit["totals"]["kit_writeoff_cents"] == 3_000
    assert kit["totals"]["kit_depreciation_cents"] == 69_042
    assert kit["totals"]["kit_profit_cents"] == 26_459


def test_demand_and_utilization_trends_count_the_same_seconds(
    world: str, capsys: pytest.CaptureFixture[str]
) -> None:
    demand_names = [
        "asset-demand-trend",
        "customer-demand-trend",
        "depot-demand-trend",
        "category-demand-trend",
    ]
    for name in demand_names:
        report = trend(world, capsys, name)
        # 15 asset-days of fulfilled hire; draft and cancelled excluded.
        assert report["totals"]["demand_seconds"] == 15 * DAY, name
    kit_demand = trend(world, capsys, "kit-demand-trend")
    # KIT-A holds 10 component-days, KIT-B 6; DRILL-1 counted in both,
    # SAW-1 in neither, so distinct component demand is 11 days.
    assert kit_demand["totals"]["demand_seconds"] == 16 * DAY
    assert kit_demand["totals"]["distinct_component_demand_seconds"] == 11 * DAY

    asset_demand = trend(world, capsys, "asset-demand-trend")
    assert [m["demand_seconds"] for m in asset_demand["months"]] == [
        2 * DAY,
        6 * DAY,
        4 * DAY,
        3 * DAY,
    ]

    # No overlaps, so merged booked time in utilisation equals gross
    # demand second for second, and the exposure split is exact:
    # 5 assets x 120 days = booked 15 + maintenance 3 + idle 582.
    for name in (
        "asset-utilization-trend",
        "depot-utilization-trend",
        "category-utilization-trend",
    ):
        report = trend(world, capsys, name)
        totals = report["totals"]
        assert totals["exposure_seconds"] == 600 * DAY, name
        assert totals["booked_seconds"] == 15 * DAY, name
        assert totals["maintenance_seconds"] == 3 * DAY, name
        assert totals["transfer_seconds"] == 0, name
        assert totals["idle_seconds"] == 582 * DAY, name
        assert totals["utilization_percent"] == 2.5, name

    asset_util = trend(world, capsys, "asset-utilization-trend")
    by_depot = {row["depot_code"]: row for row in asset_util["by_depot"]}
    assert by_depot["NORTH"]["exposure_seconds"] == 240 * DAY
    assert by_depot["NORTH"]["booked_seconds"] == 6 * DAY
    assert by_depot["SOUTH"]["exposure_seconds"] == 360 * DAY
    assert by_depot["SOUTH"]["booked_seconds"] == 9 * DAY
    by_category = {row["category_code"]: row for row in asset_util["by_category"]}
    assert by_category["POWER"]["booked_seconds"] == 6 * DAY
    assert by_category["TOOL"]["booked_seconds"] == 9 * DAY


def test_booking_trend_family_reads_the_creation_cohort(
    world: str, capsys: pytest.CaptureFixture[str]
) -> None:
    asset = trend(world, capsys, "asset-booking-trend")
    customer = trend(world, capsys, "customer-booking-trend")
    depot = trend(world, capsys, "depot-booking-trend")
    category = trend(world, capsys, "category-booking-trend")
    kit = trend(world, capsys, "kit-booking-trend")

    # Eight bookings created in the window, whatever became of them:
    # Jan 1, Feb 4 (joint hire, SAW-1 hire, line-less, draft),
    # Mar 2 (DRILL-1 hire, cancelled), Apr 1. The SAW-1 hire counts
    # in February here but its demand fell in March above.
    for report in (asset, customer, depot, category):
        assert report["totals"]["bookings"] == 8
    assert [m["bookings"] for m in customer["months"]] == [1, 4, 2, 1]
    assert customer["totals"]["quoted_cents"] == 145_778
    assert depot["totals"]["quoted_cents"] == 145_778
    assert depot["totals"]["unattributed_bookings"] == 1
    depots = by_code(depot["depots"], "depot_code")
    assert depots["NORTH"]["bookings"] == 4
    assert depots["SOUTH"]["bookings"] == 3
    assert depots["unattributed"]["bookings"] == 1

    # Category intake touches both categories on the joint hire, so
    # attributed bookings sum past the fleet by that one booking,
    # while quoted shares still partition the attributed quote.
    assert category["totals"]["attributed_bookings"] == 8
    assert category["totals"]["unattributed_bookings"] == 1
    assert category["totals"]["quoted_cents"] == 145_778
    assert category["totals"]["quoted_share_cents"] == 138_001
    assert category["totals"]["lines"] == 8
    assert category["totals"]["converted"] == 6
    assert category["totals"]["cancelled"] == 1

    # Asset booking quoted covers firm bookings only and splits the
    # joint quote by asset code (DRILL-1 first), the one place the
    # remainder cent lands differently from the revenue split.
    assert asset["totals"]["firm_bookings"] == 6
    assert asset["totals"]["quoted_cents"] == 121_001
    assert asset["totals"]["booked_seconds"] == 15 * DAY
    assets = by_code(asset["assets"], "asset_code")
    assert assets["GEN-1"]["bookings"] == 2
    assert assets["DRILL-1"]["bookings"] == 2
    assert assets["SAW-1"]["bookings"] == 2
    assert assets["GEN-2"]["bookings"] == 2
    assert assets["IDLE-1"]["bookings"] == 0

    # Kit bookings are kit-attributed (7) beside distinct bookings
    # touching any kit (5: the joint hire, the GEN-1, DRILL-1 and
    # GEN-2 hires, and the draft GEN-2 booking).
    assert kit["totals"]["bookings"] == 7
    assert kit["totals"]["distinct_bookings"] == 5
    kits = by_code(kit["kits"], "kit_code")
    assert kits["KIT-A"]["bookings"] == 3
    assert kits["KIT-A"]["quoted_cents"] == 63_001
    assert kits["KIT-A"]["whole_kit_bookings"] == 1
    assert kits["KIT-B"]["bookings"] == 4
    assert kits["KIT-B"]["quoted_cents"] == 51_500
    assert kits["KIT-EMPTY"]["bookings"] == 0


def test_rows_limit_and_read_only_across_trend_families(
    world: str, capsys: pytest.CaptureFixture[str], store: Store
) -> None:
    before = audit_count(store)
    rows = cli_ok(
        world,
        capsys,
        "report",
        "asset-revenue-trend-rows",
        "--from",
        FROM,
        "--to",
        TO,
    )
    assert len(rows) == 20  # 5 assets x 4 months, zero-filled
    assert sum(int(row["net_revenue_cents"]) for row in rows) == 120_001
    demand_rows = cli_ok(
        world,
        capsys,
        "report",
        "asset-demand-trend-rows",
        "--from",
        FROM,
        "--to",
        TO,
    )
    assert len(demand_rows) == 20
    assert sum(int(row["demand_seconds"]) for row in demand_rows) == 15 * DAY

    # A limit caps the ranked list only; totals still cover everyone.
    limited = trend(world, capsys, "asset-revenue-trend", "--limit", "2")
    assert len(limited["assets"]) == 2
    assert limited["truncated"] is True
    assert limited["totals"]["window_net_revenue_cents"] == 127_001
    limited_demand = trend(world, capsys, "customer-demand-trend", "--limit", "1")
    assert len(limited_demand["customers"]) == 1
    assert limited_demand["totals"]["demand_seconds"] == 15 * DAY

    # Every trend family is read-only against the same database.
    for name in (
        "customer-profit-trend",
        "depot-booking-trend",
        "category-utilization-trend",
        "kit-demand-trend",
    ):
        trend(world, capsys, name)
    assert audit_count(store) == before


def test_partial_window_trends_still_agree(world: str, capsys: pytest.CaptureFixture[str]) -> None:
    # 15 February to 15 March: partial months at both edges. No
    # February charge falls inside (the last is 11 February); inside
    # are the March SAW-1 rental 40000 and late 3000 and the 777
    # line-less credit.
    def partial(name: str) -> dict[str, Any]:
        document = cli_ok(
            world,
            capsys,
            "report",
            name,
            "--from",
            "2026-02-15T00:00:00Z",
            "--to",
            "2026-03-15T00:00:00Z",
        )
        assert isinstance(document, dict)
        return document

    customer = partial("customer-revenue-trend")
    assert [m["month"] for m in customer["fleet_months"]] == ["2026-02", "2026-03"]
    assert [m["complete"] for m in customer["fleet_months"]] == [False, False]
    assert [m["net_cents"] for m in customer["fleet_months"]] == [0, 42_223]
    asset = partial("asset-revenue-trend")
    assert asset["totals"]["window_net_revenue_cents"] == 42_223
    assert asset["totals"]["net_revenue_cents"] == 43_000
    assert asset["totals"]["unattributed_net_revenue_cents"] == -777

    # Demand clips to the window: the SAW-1 hire 5-9 March is whole
    # inside; the joint hire ended 13 February, before the window.
    demand = partial("asset-demand-trend")
    assert demand["totals"]["demand_seconds"] == 4 * DAY
    util = partial("category-utilization-trend")
    # 5 assets x 28 covered days; booked 4, GEN-1 maintenance
    # 15-17 February inside, DRILL-1 maintenance starting after the
    # window end contributes nothing.
    assert util["totals"]["exposure_seconds"] == 140 * DAY
    assert util["totals"]["booked_seconds"] == 4 * DAY
    assert util["totals"]["maintenance_seconds"] == 2 * DAY
    assert util["totals"]["idle_seconds"] == 134 * DAY
