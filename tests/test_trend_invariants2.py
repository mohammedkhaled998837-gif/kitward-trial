"""Cross-trend invariants for damage and maintenance, via the CLI.

The first invariants file proves the revenue, profit, demand,
utilisation and booking trend families agree. This file does the
same for the two families that read the workshop side of the ledger:
damage trends (asset, customer, depot, kit, category) and
maintenance trends (asset, customer, depot, kit). Where families
deliberately measure different things -- line returns versus rental
returns, first-line depot attribution versus split shares, kit
overlap double-counting a shared component, merged clipped downtime
versus booked downtime, customer attribution by most recent return --
the test pins the exact difference instead of forcing a false
equality.

The world, January to April 2026, all amounts in cents:

- Depots NORTH/SOUTH, categories POWER/TOOL. Assets GEN-1 and GEN-2
  (NORTH/POWER), DRILL-1, SAW-1 and idle IDLE-1 (SOUTH/TOOL). Kits
  KIT-A (GEN-1 + DRILL-1) and KIT-B (GEN-2 + DRILL-1) share DRILL-1;
  KIT-EMPTY is empty. Customers ACME, BETA and idle GAMMA.
- Returned rentals: ACME returns GEN-1 damaged in January (gross
  10001, a 1001 credit recorded in February), GEN-1 + DRILL-1
  damaged in February (30001, a 3001 credit in March), DRILL-1
  damaged in April (5000) and a line-less rental damaged in February
  (777, a 77 credit in March). BETA returns SAW-1 clean in January
  and March, GEN-2 + SAW-1 clean in March, and GEN-2 severely
  damaged in April (60000). One GEN-1 rental is still out at the
  window end with 7000 of damage already charged: open exposure,
  never in any rate. Damage gross is therefore 105779, credits
  4079, net 101700 over 8 returns, 5 of them damaged; 700 of the
  net is line-less. Claims sit beside the charges: a settled
  20000/15000 claim on DRILL-1 for the February joint hire and an
  open 70000 claim on GEN-2 for the April hire.
- Maintenance orders: GEN-2 done across the January/February edge
  (7000), DRILL-1 scheduled in January (2000, still open), GEN-1
  done in February (4000) and March (6000) with an overlapping
  in-progress order in March (3000), DRILL-1 done in March (1000),
  GEN-2 done in April (20000), SAW-1 scheduled (9999) and cancelled
  (5000) in April, IDLE-1 in progress across the window end (8000).
  Ten orders, five done for 38000, four open for 22999, one
  cancelled for 5000.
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
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    drill = insert_asset(store, "DRILL-1", south, tool)
    saw = insert_asset(store, "SAW-1", south, tool)
    idle = insert_asset(store, "IDLE-1", south, tool)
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

    # (id, customer, assets, out, returned); return month is the cohort.
    hires = [
        (1, acme, [gen1], "2026-01-05T09:00:00Z", "2026-01-07T09:00:00Z"),
        (2, acme, [gen1, drill], "2026-02-10T09:00:00Z", "2026-02-13T09:00:00Z"),
        (3, beta, [saw], "2026-03-05T09:00:00Z", "2026-03-09T09:00:00Z"),
        (4, acme, [drill], "2026-04-06T09:00:00Z", "2026-04-08T09:00:00Z"),
        (5, beta, [gen2], "2026-04-10T09:00:00Z", "2026-04-11T09:00:00Z"),
        (6, acme, [], "2026-02-02T09:00:00Z", "2026-02-09T09:00:00Z"),
        (7, beta, [saw], "2026-01-20T09:00:00Z", "2026-01-22T09:00:00Z"),
        (8, beta, [gen2, saw], "2026-03-15T09:00:00Z", "2026-03-17T09:00:00Z"),
    ]
    for rental_id, customer, assets, out, returned in hires:
        insert_returned_rental(
            store,
            rental_id,
            customer,
            assets,
            checked_out_at=out,
            due_at=returned,
            deposit_held_cents=0,
        )
    # Still out at the window end, damage already charged.
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "created_at) VALUES (9, ?, '2026-04-20T09:00:00Z', "
            "'2026-05-20T09:00:00Z', 'fulfilled', '2026-04-20T09:00:00Z')",
            (acme,),
        )
        conn.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, "
            "daily_rate_cents, deposit_cents) VALUES (9, ?, 10000, 50000)",
            (gen1,),
        )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, "
            "returned_at, status, deposit_held_cents, created_at) VALUES "
            "(9, 9, '2026-04-20T09:00:00Z', '2026-05-20T09:00:00Z', NULL, "
            "'out', 0, '2026-04-20T09:00:00Z')"
        )
        conn.execute(
            "INSERT INTO claims(rental_id, asset_id, status, claimed_cents, "
            "assessed_cents, created_at, settled_at) VALUES "
            "(2, ?, 'settled', 20000, 15000, '2026-02-14T09:00:00Z', "
            "'2026-03-01T09:00:00Z'), "
            "(5, ?, 'open', 70000, NULL, '2026-04-12T09:00:00Z', NULL)",
            (drill, gen2),
        )
    # Credits are recorded after the return month on purpose: the
    # cohort reads the ledger as it stands, in the return month.
    charges = [
        (1, 10_001, "2026-01-07T10:00:00Z"),
        (1, -1_001, "2026-02-06T10:00:00Z"),
        (2, 30_001, "2026-02-13T10:00:00Z"),
        (2, -3_001, "2026-03-06T10:00:00Z"),
        (6, 777, "2026-02-09T10:00:00Z"),
        (6, -77, "2026-03-05T10:00:00Z"),
        (4, 5_000, "2026-04-08T10:00:00Z"),
        (5, 60_000, "2026-04-11T10:00:00Z"),
        (9, 7_000, "2026-04-25T10:00:00Z"),
    ]
    for rental_id, amount, at in charges:
        insert_charge(store, rental_id, "damage", amount, at)

    orders = [
        (gen2, "2026-01-28T00:00:00Z", "2026-02-02T00:00:00Z", "done", 7_000),
        (drill, "2026-01-10T00:00:00Z", "2026-01-11T00:00:00Z", "scheduled", 2_000),
        (gen1, "2026-02-15T00:00:00Z", "2026-02-17T00:00:00Z", "done", 4_000),
        (gen1, "2026-03-10T00:00:00Z", "2026-03-12T00:00:00Z", "done", 6_000),
        (gen1, "2026-03-11T00:00:00Z", "2026-03-14T00:00:00Z", "in_progress", 3_000),
        (drill, "2026-03-15T00:00:00Z", "2026-03-16T00:00:00Z", "done", 1_000),
        (gen2, "2026-04-05T00:00:00Z", "2026-04-06T00:00:00Z", "done", 20_000),
        (saw, "2026-04-15T00:00:00Z", "2026-04-16T00:00:00Z", "scheduled", 9_999),
        (saw, "2026-04-20T00:00:00Z", "2026-04-22T00:00:00Z", "cancelled", 5_000),
        (idle, "2026-04-28T00:00:00Z", "2026-05-03T00:00:00Z", "in_progress", 8_000),
    ]
    for asset_id, starts, ends, status, cost in orders:
        insert_maintenance_order(store, asset_id, starts, status, cost, ends_at=ends)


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


def test_damage_trend_family_agrees_on_the_cohort(
    world: str, capsys: pytest.CaptureFixture[str]
) -> None:
    asset = trend(world, capsys, "asset-damage-trend")
    customer = trend(world, capsys, "customer-damage-trend")
    depot = trend(world, capsys, "depot-damage-trend")
    category = trend(world, capsys, "category-damage-trend")
    kit = trend(world, capsys, "kit-damage-trend")

    # The rental cohort is one history: 8 returns, 5 damaged, in
    # every family that counts rentals. Monthly rates 50/100/0/100
    # slope exactly +5 points a month, the strong-worsening edge.
    for report in (customer, depot, category):
        assert report["totals"]["returns"] == 8
        assert report["totals"]["damaged"] == 5
        assert report["totals"]["damage_rate_percent"] == 62.5
        assert report["totals"]["fleet_slope_points_per_month"] == 5.0
        assert report["totals"]["fleet_direction"] == "strong_worsening"
    assert [m["returns"] for m in customer["months"]] == [2, 2, 2, 2]
    assert [m["damaged"] for m in customer["months"]] == [1, 2, 0, 2]
    assert [m["damage_net_cents"] for m in customer["months"]] == [
        9_000,
        27_700,
        0,
        65_000,
    ]
    # Credits recorded in February and March still land in the
    # January and February return months, as a positive magnitude
    # here and a signed figure in the other families.
    assert [m["damage_credits_cents"] for m in customer["months"]] == [
        1_001,
        3_078,
        0,
        0,
    ]
    assert customer["totals"]["damage_gross_cents"] == 105_779
    assert customer["totals"]["damage_credits_cents"] == 4_079
    assert customer["totals"]["damage_net_cents"] == 101_700

    # Depot attribution is first line at full value, so depot money
    # is the whole ledger; the line-less rental is its own row.
    assert depot["totals"]["gross_cents"] == 105_779
    assert depot["totals"]["credits_cents"] == -4_079
    assert depot["totals"]["net_cents"] == 101_700
    assert depot["totals"]["charges"] == 8
    assert depot["totals"]["unattributed_returns"] == 1
    depots = by_code(depot["depots"], "depot_code")
    assert depots["NORTH"]["returns"] == 4
    assert depots["NORTH"]["damaged"] == 3
    assert depots["NORTH"]["net_cents"] == 96_000
    assert depots["SOUTH"]["returns"] == 3
    assert depots["SOUTH"]["damaged"] == 1
    assert depots["SOUTH"]["net_cents"] == 5_000
    assert depots["unattributed"]["net_cents"] == 700

    # Asset shares split the joint hire by depot then asset code:
    # GEN-1 takes the odd cent of both the 30001 gross and the 3001
    # credit. Shares sum to the ledger less the line-less 700 net,
    # and line returns (9) exceed rental returns (8) by the joint
    # hire, less the line-less rental.
    assert asset["totals"]["returns"] == 9
    assert asset["totals"]["damaged"] == 5
    assert asset["totals"]["gross_cents"] == 105_002
    assert asset["totals"]["credits_cents"] == -4_002
    assert asset["totals"]["net_cents"] == 101_000
    assert asset["totals"]["net_cents"] + 700 == depot["totals"]["net_cents"]
    assert [m["returns"] for m in asset["months"]] == [2, 2, 3, 2]
    assert [m["net_cents"] for m in asset["months"]] == [9_000, 27_000, 0, 65_000]
    assets = by_code(asset["assets"], "asset_code")
    assert assets["GEN-1"]["returns"] == 2
    assert assets["GEN-1"]["damaged"] == 2
    assert assets["GEN-1"]["gross_cents"] == 25_002
    assert assets["GEN-1"]["credits_cents"] == -2_502
    assert assets["GEN-1"]["net_cents"] == 22_500
    assert assets["DRILL-1"]["net_cents"] == 18_500
    assert assets["GEN-2"]["net_cents"] == 60_000
    assert assets["GEN-2"]["severe"] == 1
    assert assets["SAW-1"]["damaged"] == 0
    assert assets["IDLE-1"]["returns"] == 0
    assert asset["totals"]["severe"] == 1

    # Category shares are the asset shares regrouped; attributed
    # returns exceed the fleet because two hires touch both
    # categories, and the line-less rental stays unattributed.
    assert category["totals"]["gross_cents"] == 105_779
    assert category["totals"]["gross_share_cents"] == 105_002
    assert category["totals"]["net_share_cents"] == 101_000
    assert category["totals"]["unattributed_net_cents"] == 700
    assert category["totals"]["attributed_returns"] == 9
    assert category["totals"]["lines"] == 9
    categories = by_code(category["categories"], "category_code")
    assert categories["POWER"]["returns"] == 4
    assert categories["POWER"]["damaged"] == 3
    assert categories["POWER"]["net_cents"] == 82_500
    assert categories["TOOL"]["returns"] == 5
    assert categories["TOOL"]["damaged"] == 2
    assert categories["TOOL"]["net_cents"] == 18_500
    assert (
        categories["POWER"]["net_cents"]
        == assets["GEN-1"]["net_cents"] + assets["GEN-2"]["net_cents"]
    )

    customers = by_code(customer["customers"], "customer_code")
    assert customers["ACME"]["returns"] == 4
    assert customers["ACME"]["damaged"] == 4
    assert customers["ACME"]["damage_net_cents"] == 41_700
    assert customers["BETA"]["returns"] == 4
    assert customers["BETA"]["damaged"] == 1
    assert customers["BETA"]["damage_net_cents"] == 60_000
    assert customers["GAMMA"]["returns"] == 0

    # Kits overlap on DRILL-1: kit-attributed net exceeds the asset
    # shares by exactly DRILL-1's double-counted 18500, while the
    # distinct figures count each touched rental once. SAW-1-only
    # and line-less rentals touch no kit.
    assert kit["totals"]["returns"] == 7
    assert kit["totals"]["distinct_returns"] == 5
    assert kit["totals"]["damaged"] == 6
    assert kit["totals"]["distinct_damaged"] == 4
    assert kit["totals"]["net_cents"] == 119_500
    assert kit["totals"]["net_cents"] == asset["totals"]["net_cents"] + 18_500
    kits = by_code(kit["kits"], "kit_code")
    assert kits["KIT-A"]["returns"] == 3
    assert kits["KIT-A"]["whole_returns"] == 1
    assert kits["KIT-A"]["whole_damaged"] == 1
    assert kits["KIT-A"]["net_cents"] == 41_000
    assert kits["KIT-B"]["returns"] == 4
    assert kits["KIT-B"]["whole_returns"] == 0
    assert kits["KIT-B"]["net_cents"] == 78_500
    assert kits["KIT-EMPTY"]["returns"] == 0

    # Open damage on the still-out GEN-1 hire sits beside every
    # trend, never in returns, damaged or net.
    for report in (asset, depot, category):
        assert report["totals"]["open_damaged"] == 1
        assert report["totals"]["open_net_cents"] == 7_000
    assert assets["GEN-1"]["open_damaged"] == 1
    assert kits["KIT-A"]["open_damaged"] == 1
    assert kits["KIT-B"]["open_damaged"] == 0
    assert kit["totals"]["distinct_open_damaged"] == 1

    # Claims sit beside the charges, never summed with them: the
    # customer view counts each claim once, the kit view counts the
    # DRILL-1 claim in both kits.
    assert customer["totals"]["claims"] == 2
    assert customer["totals"]["claimed_cents"] == 90_000
    assert customer["totals"]["assessed_cents"] == 15_000
    assert customer["totals"]["settled_claims"] == 1
    assert customer["totals"]["recovery_cents"] == 15_000
    assert customers["ACME"]["claims"] == 1
    assert customers["BETA"]["claimed_cents"] == 70_000
    assert kit["totals"]["claims"] == 3
    assert kit["totals"]["claimed_cents"] == 110_000
    assert kits["KIT-A"]["claimed_cents"] == 20_000
    assert kits["KIT-B"]["claimed_cents"] == 90_000


def test_maintenance_trend_family_agrees_on_done_cost(
    world: str, capsys: pytest.CaptureFixture[str]
) -> None:
    asset = trend(world, capsys, "asset-maintenance-trend")
    customer = trend(world, capsys, "customer-maintenance-trend")
    depot = trend(world, capsys, "depot-maintenance-trend")
    kit = trend(world, capsys, "kit-maintenance-trend")

    # One workshop ledger: 10 orders starting in the window, 5 done
    # for 38000. Monthly done cost 7000/4000/7000/20000 slopes
    # exactly 4200 cents a month in both fleet views.
    for report in (asset, depot):
        assert report["totals"]["orders"] == 10
        assert report["totals"]["done"] == 5
        assert report["totals"]["scheduled"] == 2
        assert report["totals"]["in_progress"] == 2
        assert report["totals"]["cancelled"] == 1
        assert report["totals"]["done_cost_cents"] == 38_000
        assert report["totals"]["fleet_slope_cents_per_month"] == 4_200.0
        assert [m["done_cost_cents"] for m in report["months"]] == [
            7_000,
            4_000,
            7_000,
            20_000,
        ]
    assert asset["totals"]["fleet_direction"] == "strong_rising"
    assert depot["totals"]["fleet_direction"] == "strong_worsening"
    assert asset["totals"]["committed_cost_cents"] == 22_999
    assert depot["totals"]["open_cost_cents"] == 22_999
    assert depot["totals"]["cancelled_cost_cents"] == 5_000
    assert depot["totals"]["completion_rate_percent"] == 83.33

    assets = by_code(asset["assets"], "asset_code")
    assert assets["GEN-1"]["done_cost_cents"] == 10_000
    assert assets["GEN-2"]["done_cost_cents"] == 27_000
    assert assets["DRILL-1"]["done_cost_cents"] == 1_000
    assert assets["SAW-1"]["done_cost_cents"] == 0
    assert assets["IDLE-1"]["done_cost_cents"] == 0
    depots = by_code(depot["depots"], "depot_code")
    assert depots["NORTH"]["orders"] == 5
    assert depots["NORTH"]["done_cost_cents"] == 37_000
    assert depots["SOUTH"]["orders"] == 5
    assert depots["SOUTH"]["done_cost_cents"] == 1_000
    assert (
        depots["NORTH"]["done_cost_cents"]
        == assets["GEN-1"]["done_cost_cents"] + assets["GEN-2"]["done_cost_cents"]
    )

    # Downtime is where the families deliberately differ. Asset
    # downtime merges done and in-progress seconds clipped to the
    # window: 16 days. Depot downtime is the full booked window of
    # every non-cancelled order: 21 days. The 5-day difference is
    # exactly the two scheduled orders (2), the GEN-1 March overlap
    # counted twice (1) and IDLE-1's two days past the window end.
    assert asset["totals"]["downtime_seconds"] == 16 * DAY
    assert depot["totals"]["downtime_seconds"] == 21 * DAY
    assert assets["GEN-1"]["downtime_seconds"] == 6 * DAY
    assert assets["GEN-2"]["downtime_seconds"] == 6 * DAY
    assert assets["DRILL-1"]["downtime_seconds"] == 1 * DAY
    assert assets["SAW-1"]["downtime_seconds"] == 0
    assert assets["IDLE-1"]["downtime_seconds"] == 3 * DAY
    assert depots["NORTH"]["downtime_seconds"] == 13 * DAY
    assert depots["SOUTH"]["downtime_seconds"] == 8 * DAY

    # Open exposure agrees: four open orders, three past their
    # booked end at the window end (IDLE-1 runs past it).
    assert asset["totals"]["open_orders"] == 4
    assert asset["totals"]["open_overdue"] == 3
    assert asset["totals"]["open_committed_cents"] == 22_999
    assert depot["totals"]["open_orders"] == 4
    assert depot["totals"]["open_overdue"] == 3

    # Customer attribution is by most recent return of the asset:
    # ACME takes the four GEN-1/DRILL-1 orders after its hires, BETA
    # the three SAW-1/GEN-2 orders after its March returns, and the
    # three orders with no prior return stay unattributed. The two
    # parts sum back to the whole ledger.
    assert customer["totals"]["orders"] == 7
    assert customer["totals"]["done_cost_cents"] == 31_000
    assert customer["totals"]["unattributed_orders"] == 3
    assert customer["totals"]["unattributed_done_cost_cents"] == 7_000
    assert customer["totals"]["all_orders"] == 10
    assert (
        customer["totals"]["done_cost_cents"] + customer["totals"]["unattributed_done_cost_cents"]
        == asset["totals"]["done_cost_cents"]
    )
    customers = by_code(customer["customers"], "customer_code")
    assert customers["ACME"]["orders"] == 4
    assert customers["ACME"]["done_cost_cents"] == 11_000
    assert customers["BETA"]["orders"] == 3
    assert customers["BETA"]["done_cost_cents"] == 20_000
    assert customers["BETA"]["cancelled_cost_cents"] == 5_000
    assert customers["GAMMA"]["orders"] == 0
    # Return context narrows by first line, so the line-less rental
    # is not a denominator return here: 7, not the cohort's 8.
    assert customer["totals"]["returns"] == 7

    # Kit maintenance double-counts DRILL-1 like kit damage does:
    # attributed done cost exceeds the distinct kitted figure by
    # DRILL-1's 1000, and SAW-1/IDLE-1 orders touch no kit at all.
    assert kit["totals"]["orders"] == 9
    assert kit["totals"]["distinct_orders"] == 7
    assert kit["totals"]["done_cost_cents"] == 39_000
    assert kit["totals"]["distinct_done_cost_cents"] == 38_000
    assert kit["totals"]["downtime_seconds"] == 17 * DAY
    kits = by_code(kit["kits"], "kit_code")
    assert kits["KIT-A"]["orders"] == 5
    assert kits["KIT-A"]["done_cost_cents"] == 11_000
    assert kits["KIT-B"]["orders"] == 4
    assert kits["KIT-B"]["done_cost_cents"] == 28_000
    assert kits["KIT-EMPTY"]["orders"] == 0


def test_damage_and_maintenance_read_the_same_fleet(
    world: str, capsys: pytest.CaptureFixture[str]
) -> None:
    damage = trend(world, capsys, "depot-damage-trend")
    maintenance = trend(world, capsys, "depot-maintenance-trend")
    depots_damage = by_code(damage["depots"], "depot_code")
    depots_maint = by_code(maintenance["depots"], "depot_code")

    # The same depots carry both bills: NORTH damage net 96000
    # against 37000 of done maintenance, SOUTH 5000 against 1000,
    # and the 700 line-less damage has no depot maintenance at all.
    assert depots_damage["NORTH"]["net_cents"] - depots_maint["NORTH"]["done_cost_cents"] == 59_000
    assert depots_damage["SOUTH"]["net_cents"] - depots_maint["SOUTH"]["done_cost_cents"] == 4_000
    assert damage["totals"]["net_cents"] - maintenance["totals"]["done_cost_cents"] == 63_700

    # Filters narrow both families to the same slice. POWER is the
    # two generators: damage by first line, maintenance by register.
    power_damage = trend(world, capsys, "depot-damage-trend", "--category", "POWER")
    assert power_damage["totals"]["returns"] == 4
    assert power_damage["totals"]["damaged"] == 3
    assert power_damage["totals"]["net_cents"] == 96_000
    power_maint = trend(world, capsys, "asset-maintenance-trend", "--category", "POWER")
    assert power_maint["totals"]["orders"] == 5
    assert power_maint["totals"]["done_cost_cents"] == 37_000
    tool_maint = trend(world, capsys, "depot-maintenance-trend", "--category", "TOOL")
    assert tool_maint["totals"]["orders"] == 5
    assert tool_maint["totals"]["done_cost_cents"] == 1_000

    north_damage = trend(world, capsys, "asset-damage-trend", "--depot", "NORTH")
    assert north_damage["totals"]["returns"] == 4
    assert north_damage["totals"]["net_cents"] == 82_500
    north_maint = trend(world, capsys, "asset-maintenance-trend", "--depot", "NORTH")
    assert north_maint["totals"]["done_cost_cents"] == 37_000


def test_rows_limit_and_read_only_across_both_families(
    world: str, capsys: pytest.CaptureFixture[str], store: Store
) -> None:
    before = audit_count(store)

    def rows(name: str) -> list[dict[str, Any]]:
        document = cli_ok(world, capsys, "report", name, "--from", FROM, "--to", TO)
        assert isinstance(document, list)
        return document

    # Zero-filled entity-by-month rows sum back to their totals,
    # each family keeping its own attribution.
    asset_damage = rows("asset-damage-trend-rows")
    assert len(asset_damage) == 20  # 5 assets x 4 months
    assert sum(int(row["net_cents"]) for row in asset_damage) == 101_000
    depot_damage = rows("depot-damage-trend-rows")
    assert len(depot_damage) == 12  # NORTH, SOUTH, unattributed
    assert sum(int(row["net_cents"]) for row in depot_damage) == 101_700
    kit_damage = rows("kit-damage-trend-rows")
    assert len(kit_damage) == 12
    assert sum(int(row["net_cents"]) for row in kit_damage) == 119_500
    customer_damage = rows("customer-damage-trend-rows")
    assert len(customer_damage) == 12
    assert sum(int(row["damage_net_cents"]) for row in customer_damage) == 101_700

    asset_maint = rows("asset-maintenance-trend-rows")
    assert len(asset_maint) == 20
    assert sum(int(row["done_cost_cents"]) for row in asset_maint) == 38_000
    assert sum(int(row["downtime_seconds"]) for row in asset_maint) == 16 * DAY
    depot_maint = rows("depot-maintenance-trend-rows")
    assert len(depot_maint) == 8
    assert sum(int(row["done_cost_cents"]) for row in depot_maint) == 38_000
    assert sum(int(row["downtime_seconds"]) for row in depot_maint) == 21 * DAY

    # A limit caps the ranked list only; totals cover everyone.
    limited = trend(world, capsys, "asset-damage-trend", "--limit", "2")
    assert len(limited["assets"]) == 2
    assert limited["totals"]["net_cents"] == 101_000
    limited_maint = trend(world, capsys, "depot-maintenance-trend", "--limit", "1")
    assert len(limited_maint["depots"]) == 1
    assert limited_maint["totals"]["done_cost_cents"] == 38_000

    for name in (
        "customer-damage-trend",
        "category-damage-trend",
        "customer-maintenance-trend",
        "kit-maintenance-trend",
    ):
        trend(world, capsys, name)
    assert audit_count(store) == before


def test_partial_window_both_families_still_agree(
    world: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # 15 February to 15 March: partial months at both edges. The
    # only return inside is BETA's clean SAW-1 hire on 9 March; the
    # joint hire returned 13 February, before the window.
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

    customer = partial("customer-damage-trend")
    assert [m["label"] for m in customer["months"]] == ["2026-02", "2026-03"]
    assert [m["complete"] for m in customer["months"]] == [False, False]
    assert customer["totals"]["returns"] == 1
    assert customer["totals"]["damaged"] == 0
    assert customer["totals"]["damage_net_cents"] == 0
    depot = partial("depot-damage-trend")
    assert depot["totals"]["returns"] == 1
    assert depot["totals"]["net_cents"] == 0
    # SAW-1 touches no kit, so the kit cohort is empty here.
    kit = partial("kit-damage-trend")
    assert kit["totals"]["returns"] == 0
    assert kit["totals"]["distinct_returns"] == 0

    # Orders starting inside: GEN-1 done on 15 February exactly,
    # done and in-progress in March. DRILL-1's 15 March order starts
    # at the window end and is excluded.
    asset = partial("asset-maintenance-trend")
    assert asset["totals"]["orders"] == 3
    assert asset["totals"]["done"] == 2
    assert asset["totals"]["done_cost_cents"] == 10_000
    # Merged clipped downtime: 2 days in February, the March
    # overlap merged to 4; booked depot downtime counts it twice.
    assert asset["totals"]["downtime_seconds"] == 6 * DAY
    depot_maint = partial("depot-maintenance-trend")
    assert depot_maint["totals"]["orders"] == 3
    assert depot_maint["totals"]["done_cost_cents"] == 10_000
    assert depot_maint["totals"]["downtime_seconds"] == 7 * DAY
    # Open overdue at 15 March: DRILL-1's January scheduled order
    # and GEN-1's in-progress order, ended 14 March.
    assert asset["totals"]["open_overdue"] == 2
    assert depot_maint["totals"]["open_overdue"] == 2
