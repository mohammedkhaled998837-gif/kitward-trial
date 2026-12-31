"""Cross-family trend invariants, outside the per-metric tables.

Moved verbatim from the scoped scope table; these drive several trend
families through the CLI on one shared world.
"""

from __future__ import annotations

from conftest import seed_maintenance_orders
from trend_table_support import (
    Any,
    Path,
    Store,
    assert_month_fields,
    audit_count,
    by_code,
    cli_ok,
    insert_charge,
    insert_maintenance_order,
    insert_payment,
    insert_reservation,
    insert_returned_rental,
    pytest,
    seed_invariant_registry,
)

# --- cross-family invariants (special: outside the table) ----------------
# Reason: these drive several trend families through the CLI on one
# shared world and pin where families deliberately disagree; there is
# no metric x scope row to loop over, so each stays its own function.

# Cross-trend invariants on one January-April 2026 world, via the CLI.
#
# Each trend report is unit-tested in its own file; this file proves the
# trend families agree with each other when they describe the same
# history. Where two families deliberately measure different things
# (booking cohorts by creation month versus demand by hire month, kit
# overlap double-counting a shared component, depreciation rounding at
# different grains), the test pins the exact difference instead of
# forcing a false equality.
#
# The world, all amounts in cents:
#
# - Depots NORTH/SOUTH, categories POWER/TOOL. Assets GEN-1 and GEN-2
#   (NORTH/POWER), DRILL-1, SAW-1 and idle IDLE-1 (SOUTH/TOOL), all
#   registered 1 January. Kits KIT-A (GEN-1 + DRILL-1) and KIT-B
#   (GEN-2 + DRILL-1) share DRILL-1; KIT-EMPTY is empty. Customers
#   ACME, BETA and idle GAMMA.
# - Fulfilled hires: ACME takes GEN-1 for 2 days in January (20000,
#   plus a 1000 damage credit in February), GEN-1 + DRILL-1 together
#   for 3 days in February (rental 30001, cleaning 1000), DRILL-1 for
#   2 days in April (12000), and a line-less rental billed 7777 in
#   February less a 777 credit in March. BETA takes SAW-1 for 4 days
#   in March (40000 rental, 3000 late) and GEN-2 for 1 day in April
#   (10000 rental, 5000 damage).
# - A draft booking created in February and a cancelled one created in
#   March sit beside the six fulfilled reservations. Creation months
#   deliberately differ from hire months for two bookings.
# - Done maintenance: GEN-1 in February (4000, 2 days), DRILL-1 in
#   March (1000, 1 day); a scheduled 9999 order in April is committed
#   only. One 2000 write-off on the February joint hire.
#
# Window charges therefore gross 128778, credits 1777, net 127001 over
# 11 charges; 7000 of the net is line-less and unattributed to any
# asset, depot, category or kit, but it is ACME revenue throughout.

INV1_FROM = "2026-01-01T00:00:00Z"

INV1_TO = "2026-05-01T00:00:00Z"

INV1_DAY = 86_400


def trend(
    db: str, capsys: pytest.CaptureFixture[str], metric: str, scope: str, *extra: str
) -> dict[str, Any]:
    """One trend report through ``report trend --metric M --scope S``."""
    document = cli_ok(
        db,
        capsys,
        "report",
        "trend",
        "--metric",
        metric,
        "--scope",
        scope,
        "--from",
        INV1_FROM,
        "--to",
        INV1_TO,
        *extra,
    )
    assert isinstance(document, dict)
    return document


def partial_trend(
    db: str, capsys: pytest.CaptureFixture[str], metric: str, scope: str
) -> dict[str, Any]:
    """One trend report over 15 February to 15 March, partial at both edges."""
    document = cli_ok(
        db,
        capsys,
        "report",
        "trend",
        "--metric",
        metric,
        "--scope",
        scope,
        "--from",
        "2026-02-15T00:00:00Z",
        "--to",
        "2026-03-15T00:00:00Z",
    )
    assert isinstance(document, dict)
    return document


def _inv1_seed_world(store: Store) -> None:
    acme, beta, gen1, gen2, drill, saw, _idle = seed_invariant_registry(store, replacement=True)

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
            store, rental_id, customer, assets, checked_out_at=out, due_at=due, deposit_held_cents=0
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
            "UPDATE reservations SET created_at = '2026-02-10T09:00:00Z' WHERE id = ?", (draft,)
        )
        conn.execute(
            "UPDATE reservations SET created_at = '2026-03-10T09:00:00Z' WHERE id = ?", (cancelled,)
        )
    seed_maintenance_orders(
        store,
        [
            (gen1, "2026-02-15T09:00:00Z", "done", 4_000, "2026-02-17T09:00:00Z"),
            (drill, "2026-03-15T09:00:00Z", "done", 1_000, "2026-03-16T09:00:00Z"),
            (saw, "2026-04-15T09:00:00Z", "scheduled", 9_999, "2026-04-16T09:00:00Z"),
        ],
    )


@pytest.fixture()
def inv1_world(store: Store, tmp_path: Path) -> str:
    _inv1_seed_world(store)
    return str(tmp_path / "kitward.db")


def test_revenue_trend_family_agrees_on_every_cent(
    inv1_world: str, capsys: pytest.CaptureFixture[str]
) -> None:
    asset = trend(inv1_world, capsys, "revenue", "asset")
    customer = trend(inv1_world, capsys, "revenue", "customer")
    depot = trend(inv1_world, capsys, "revenue", "depot")
    category = trend(inv1_world, capsys, "revenue", "category")
    kit = trend(inv1_world, capsys, "revenue", "kit")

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
    assert_month_fields(asset["fleet_months"], net_revenue_cents=[20_000, 30_001, 43_000, 27_000])
    assert_month_fields(asset["fleet_months"], unattributed_net_revenue_cents=[0, 7_777, -777, 0])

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
    inv1_world: str, capsys: pytest.CaptureFixture[str]
) -> None:
    asset = trend(inv1_world, capsys, "profit", "asset")
    customer = trend(inv1_world, capsys, "profit", "customer")
    depot = trend(inv1_world, capsys, "profit", "depot")
    category = trend(inv1_world, capsys, "profit", "category")
    kit = trend(inv1_world, capsys, "profit", "kit")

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


def test_utilization_trend_counts_booked_seconds(
    inv1_world: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # No overlaps, so merged booked time is the 15 asset-days of
    # fulfilled hire (draft and cancelled excluded), and the
    # exposure split is exact:
    # 5 assets x 120 days = booked 15 + maintenance 3 + idle 582.
    for scope in ("asset", "depot", "category"):
        report = trend(inv1_world, capsys, "utilization", scope)
        totals = report["totals"]
        assert totals["exposure_seconds"] == 600 * INV1_DAY, scope
        assert totals["booked_seconds"] == 15 * INV1_DAY, scope
        assert totals["maintenance_seconds"] == 3 * INV1_DAY, scope
        assert totals["transfer_seconds"] == 0, scope
        assert totals["idle_seconds"] == 582 * INV1_DAY, scope
        assert totals["utilization_percent"] == 2.5, scope

    asset_util = trend(inv1_world, capsys, "utilization", "asset")
    by_depot = {row["depot_code"]: row for row in asset_util["by_depot"]}
    assert by_depot["NORTH"]["exposure_seconds"] == 240 * INV1_DAY
    assert by_depot["NORTH"]["booked_seconds"] == 6 * INV1_DAY
    assert by_depot["SOUTH"]["exposure_seconds"] == 360 * INV1_DAY
    assert by_depot["SOUTH"]["booked_seconds"] == 9 * INV1_DAY
    by_category = {row["category_code"]: row for row in asset_util["by_category"]}
    assert by_category["POWER"]["booked_seconds"] == 6 * INV1_DAY
    assert by_category["TOOL"]["booked_seconds"] == 9 * INV1_DAY


def test_rows_limit_and_read_only_across_trend_families(
    inv1_world: str, capsys: pytest.CaptureFixture[str], store: Store
) -> None:
    before = audit_count(store)
    rows = cli_ok(
        inv1_world,
        capsys,
        "report",
        "trend",
        "--metric",
        "revenue",
        "--scope",
        "asset",
        "--rows",
        "--from",
        INV1_FROM,
        "--to",
        INV1_TO,
    )
    assert len(rows) == 20  # 5 assets x 4 months, zero-filled
    assert sum(int(row["net_revenue_cents"]) for row in rows) == 120_001
    util_rows = cli_ok(
        inv1_world,
        capsys,
        "report",
        "trend",
        "--metric",
        "utilization",
        "--scope",
        "asset",
        "--rows",
        "--from",
        INV1_FROM,
        "--to",
        INV1_TO,
    )
    assert len(util_rows) == 20
    assert sum(int(row["booked_seconds"]) for row in util_rows) == 15 * INV1_DAY

    # A limit caps the ranked list only; totals still cover everyone.
    limited = trend(inv1_world, capsys, "revenue", "asset", "--limit", "2")
    assert len(limited["assets"]) == 2
    assert limited["truncated"] is True
    assert limited["totals"]["window_net_revenue_cents"] == 127_001
    limited_util = trend(inv1_world, capsys, "utilization", "category", "--limit", "1")
    assert len(limited_util["categories"]) == 1
    assert limited_util["totals"]["booked_seconds"] == 15 * INV1_DAY

    # Every trend family is read-only against the same database.
    for metric, scope in (
        ("profit", "customer"),
        ("damage", "asset"),
        ("utilization", "category"),
        ("revenue", "kit"),
    ):
        trend(inv1_world, capsys, metric, scope)
    assert audit_count(store) == before


def test_partial_window_trends_still_agree(
    inv1_world: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # 15 February to 15 March: partial months at both edges. No
    # February charge falls inside (the last is 11 February); inside
    # are the March SAW-1 rental 40000 and late 3000 and the 777
    # line-less credit.

    customer = partial_trend(inv1_world, capsys, "revenue", "customer")
    assert [m["month"] for m in customer["fleet_months"]] == ["2026-02", "2026-03"]
    assert [m["complete"] for m in customer["fleet_months"]] == [False, False]
    assert [m["net_cents"] for m in customer["fleet_months"]] == [0, 42_223]
    asset = partial_trend(inv1_world, capsys, "revenue", "asset")
    assert asset["totals"]["window_net_revenue_cents"] == 42_223
    assert asset["totals"]["net_revenue_cents"] == 43_000
    assert asset["totals"]["unattributed_net_revenue_cents"] == -777

    util = partial_trend(inv1_world, capsys, "utilization", "category")
    # 5 assets x 28 covered days; booked 4, GEN-1 maintenance
    # 15-17 February inside, DRILL-1 maintenance starting after the
    # window end contributes nothing.
    assert util["totals"]["exposure_seconds"] == 140 * INV1_DAY
    assert util["totals"]["booked_seconds"] == 4 * INV1_DAY
    assert util["totals"]["maintenance_seconds"] == 2 * INV1_DAY
    assert util["totals"]["idle_seconds"] == 134 * INV1_DAY


# Cross-trend invariants for damage, via the CLI.
#
# The first part proves the revenue, profit and utilisation
# trend families agree. This part does the same for damage
# trends (asset, customer, depot, kit, category). Where families
# deliberately measure different things -- line returns versus rental
# returns, first-line depot attribution versus split shares, kit
# overlap double-counting a shared component, merged clipped downtime
# versus booked downtime, customer attribution by most recent return --
# the test pins the exact difference instead of forcing a false
# equality.
#
# The world, January to April 2026, all amounts in cents:
#
# - Depots NORTH/SOUTH, categories POWER/TOOL. Assets GEN-1 and GEN-2
#   (NORTH/POWER), DRILL-1, SAW-1 and idle IDLE-1 (SOUTH/TOOL). Kits
#   KIT-A (GEN-1 + DRILL-1) and KIT-B (GEN-2 + DRILL-1) share DRILL-1;
#   KIT-EMPTY is empty. Customers ACME, BETA and idle GAMMA.
# - Returned rentals: ACME returns GEN-1 damaged in January (gross
#   10001, a 1001 credit recorded in February), GEN-1 + DRILL-1
#   damaged in February (30001, a 3001 credit in March), DRILL-1
#   damaged in April (5000) and a line-less rental damaged in February
#   (777, a 77 credit in March). BETA returns SAW-1 clean in January
#   and March, GEN-2 + SAW-1 clean in March, and GEN-2 severely
#   damaged in April (60000). One GEN-1 rental is still out at the
#   window end with 7000 of damage already charged: open exposure,
#   never in any rate. Damage gross is therefore 105779, credits
#   4079, net 101700 over 8 returns, 5 of them damaged; 700 of the
#   net is line-less. Claims sit beside the charges: a settled
#   20000/15000 claim on DRILL-1 for the February joint hire and an
#   open 70000 claim on GEN-2 for the April hire.
# - Maintenance orders: GEN-2 done across the January/February edge
#   (7000), DRILL-1 scheduled in January (2000, still open), GEN-1
#   done in February (4000) and March (6000) with an overlapping
#   in-progress order in March (3000), DRILL-1 done in March (1000),
#   GEN-2 done in April (20000), SAW-1 scheduled (9999) and cancelled
#   (5000) in April, IDLE-1 in progress across the window end (8000).
#   Ten orders, five done for 38000, four open for 22999, one
#   cancelled for 5000.

INV2_FROM = "2026-01-01T00:00:00Z"

INV2_TO = "2026-05-01T00:00:00Z"

INV2_DAY = 86_400


def _inv2_seed_world(store: Store) -> None:
    acme, beta, gen1, gen2, drill, saw, idle = seed_invariant_registry(store, replacement=False)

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
def inv2_world(store: Store, tmp_path: Path) -> str:
    _inv2_seed_world(store)
    return str(tmp_path / "kitward.db")


def test_damage_trend_family_agrees_on_the_cohort(
    inv2_world: str, capsys: pytest.CaptureFixture[str]
) -> None:
    asset = trend(inv2_world, capsys, "damage", "asset")
    customer = trend(inv2_world, capsys, "damage", "customer")
    depot = trend(inv2_world, capsys, "damage", "depot")
    category = trend(inv2_world, capsys, "damage", "category")
    kit = trend(inv2_world, capsys, "damage", "kit")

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
    assert_month_fields(customer["months"], damage_net_cents=[9_000, 27_700, 0, 65_000])
    # Credits recorded in February and March still land in the
    # January and February return months, as a positive magnitude
    # here and a signed figure in the other families.
    assert_month_fields(customer["months"], damage_credits_cents=[1_001, 3_078, 0, 0])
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


def test_damage_reads_the_fleet_by_depot(
    inv2_world: str, capsys: pytest.CaptureFixture[str]
) -> None:
    damage = trend(inv2_world, capsys, "damage", "depot")
    depots_damage = by_code(damage["depots"], "depot_code")

    # NORTH damage net 96000, SOUTH 5000, and the 700 line-less
    # damage sits unattributed: 96000 + 5000 + 700 = 101700.
    assert depots_damage["NORTH"]["net_cents"] == 96_000
    assert depots_damage["SOUTH"]["net_cents"] == 5_000
    assert damage["totals"]["net_cents"] == 101_700

    # Filters narrow the family to a slice. POWER is the two
    # generators, damage by first line.
    power_damage = trend(inv2_world, capsys, "damage", "depot", "--category", "POWER")
    assert power_damage["totals"]["returns"] == 4
    assert power_damage["totals"]["damaged"] == 3
    assert power_damage["totals"]["net_cents"] == 96_000
    north_damage = trend(inv2_world, capsys, "damage", "asset", "--depot", "NORTH")
    assert north_damage["totals"]["returns"] == 4
    assert north_damage["totals"]["net_cents"] == 82_500


def test_rows_limit_and_read_only_across_damage_scopes(
    inv2_world: str, capsys: pytest.CaptureFixture[str], store: Store
) -> None:
    before = audit_count(store)

    def rows(metric: str, scope: str) -> list[dict[str, Any]]:
        document = cli_ok(
            inv2_world,
            capsys,
            "report",
            "trend",
            "--metric",
            metric,
            "--scope",
            scope,
            "--rows",
            "--from",
            INV2_FROM,
            "--to",
            INV2_TO,
        )
        assert isinstance(document, list)
        return document

        # Zero-filled entity-by-month rows sum back to their totals,
        # each family keeping its own attribution.

    asset_damage = rows("damage", "asset")
    assert len(asset_damage) == 20  # 5 assets x 4 months
    assert sum(int(row["net_cents"]) for row in asset_damage) == 101_000
    depot_damage = rows("damage", "depot")
    assert len(depot_damage) == 12  # NORTH, SOUTH, unattributed
    assert sum(int(row["net_cents"]) for row in depot_damage) == 101_700
    kit_damage = rows("damage", "kit")
    assert len(kit_damage) == 12
    assert sum(int(row["net_cents"]) for row in kit_damage) == 119_500
    customer_damage = rows("damage", "customer")
    assert len(customer_damage) == 12
    assert sum(int(row["damage_net_cents"]) for row in customer_damage) == 101_700

    # A limit caps the ranked list only; totals cover everyone.
    limited = trend(inv2_world, capsys, "damage", "asset", "--limit", "2")
    assert len(limited["assets"]) == 2
    assert limited["totals"]["net_cents"] == 101_000

    for metric, scope in (
        ("damage", "customer"),
        ("damage", "category"),
        ("revenue", "customer"),
        ("profit", "kit"),
    ):
        trend(inv2_world, capsys, metric, scope)
    assert audit_count(store) == before


def test_partial_window_damage_still_agrees(
    inv2_world: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # 15 February to 15 March: partial months at both edges. The
    # only return inside is BETA's clean SAW-1 hire on 9 March; the
    # joint hire returned 13 February, before the window.

    customer = partial_trend(inv2_world, capsys, "damage", "customer")
    assert [m["label"] for m in customer["months"]] == ["2026-02", "2026-03"]
    assert [m["complete"] for m in customer["months"]] == [False, False]
    assert customer["totals"]["returns"] == 1
    assert customer["totals"]["damaged"] == 0
    assert customer["totals"]["damage_net_cents"] == 0
    depot = partial_trend(inv2_world, capsys, "damage", "depot")
    assert depot["totals"]["returns"] == 1
    assert depot["totals"]["net_cents"] == 0
    # SAW-1 touches no kit, so the kit cohort is empty here.
    kit = partial_trend(inv2_world, capsys, "damage", "kit")
    assert kit["totals"]["returns"] == 0
    assert kit["totals"]["distinct_returns"] == 0
