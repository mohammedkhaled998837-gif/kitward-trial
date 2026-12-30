"""Kit profitability: attributed revenue less upkeep, wear, bad debt."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

from conftest import CREATED, START, audit_count, raises_code, seed_fleet, stamp
from kitward import kit_profitability
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

# 73 days at life 10 depreciates replacement / 50 exactly.
END = START + timedelta(days=73)


def _hire(
    store: Store,
    reservation_id: int,
    asset_ids: list[int],
    charges: list[tuple[str, int, datetime]],
) -> None:
    """One fulfilled reservation, its rental, and charges as given."""
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (?, 1, ?, ?, 'fulfilled', ?)",
            (reservation_id, stamp(START), stamp(START + timedelta(days=2)), CREATED),
        )
        conn.executemany(
            "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (?, ?, 10000, 50000)",
            [(reservation_id, asset_id) for asset_id in asset_ids],
        )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
            "status, created_at) VALUES (?, ?, ?, ?, ?, 'returned', ?)",
            (
                reservation_id,
                reservation_id,
                stamp(START),
                stamp(START + timedelta(days=2)),
                stamp(START + timedelta(days=2)),
                CREATED,
            ),
        )
        conn.executemany(
            "INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, ?, ?, ?)",
            [(reservation_id, kind, amount, stamp(created)) for kind, amount, created in charges],
        )


def _seed_world(store: Store) -> None:
    """KIT-A whole then broken up; KIT-B whole once; SAW-1 in no kit.

    Rental 1 hires KIT-A whole (rental 30,001, damage 5,000, credit
    1,001), rental 2 the drill alone (8,000), rental 3 KIT-B whole
    (20,000), rental 4 SAW-1 (7,000, no kit), rental 5 has no lines
    (999 unattributed). A late charge at the window end is outside.
    """
    seed_fleet(store, kits=True)
    inside = START + timedelta(days=3)
    _hire(
        store,
        1,
        [1, 3],
        [("rental", 30001, inside), ("damage", 5000, inside), ("rental", -1001, inside),
         ("late", 777, END)],
    )  # fmt: skip
    _hire(store, 2, [3], [("rental", 8000, inside)])
    _hire(store, 3, [2, 3], [("rental", 20000, inside)])
    _hire(store, 4, [4], [("rental", 7000, inside)])
    _hire(store, 5, [], [("other", 999, inside)])
    with store.transaction() as conn:
        conn.executemany(
            "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
            "cost_cents, created_at) VALUES (?, 'service', ?, ?, ?, ?, ?)",
            [
                (1, stamp(inside), stamp(inside + timedelta(days=1)), "done", 6000, CREATED),
                (3, stamp(inside), stamp(inside + timedelta(days=1)), "done", 3000, CREATED),
                (2, stamp(inside), stamp(inside + timedelta(days=1)), "scheduled", 9999, CREATED),
                (4, stamp(inside), stamp(inside + timedelta(days=1)), "done", 1111, CREATED),
                (1, stamp(START - timedelta(days=2)), stamp(START - timedelta(days=1)),
                 "done", 555, CREATED),
                (1, stamp(inside), stamp(inside + timedelta(days=1)), "cancelled", 444, CREATED),
            ],
        )  # fmt: skip
        conn.executemany(
            "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, created_at) "
            "VALUES (1, ?, 'writeoff', ?, ?)",
            [(1, 2001, stamp(inside)), (None, 500, stamp(inside))],
        )


def test_exact_kit_profitability(store: Store) -> None:
    _seed_world(store)
    before = audit_count(store)
    report = kit_profitability.kit_profitability_report(store, START, END)
    assert audit_count(store) == before  # read-only
    assert report["window_seconds"] == 73 * 86400
    assert report["life_years"] == 10
    assert [kit["kit_code"] for kit in report["kits"]] == ["KIT-A", "KIT-B", "KIT-EMPTY"]

    kit_a, kit_b, empty = report["kits"]
    assert kit_a["rank"] == 1
    assert kit_a["component_count"] == 2
    assert kit_a["replacement_value_cents"] == 1020000
    assert kit_a["list_daily_rate_cents"] == 14000
    assert kit_a["rental_count"] == 3
    assert kit_a["whole_kit_rentals"] == 1
    assert kit_a["partial_rentals"] == 2
    # Split: rental 1 whole (34,000 net), drill alone 8,000, drill
    # share of KIT-B's hire 10,000.
    assert kit_a["gross_revenue_cents"] == 53001
    assert kit_a["credits_cents"] == 1001
    assert kit_a["net_revenue_cents"] == 52000
    assert kit_a["rental_cents"] == 47000
    assert kit_a["damage_cents"] == 5000
    assert kit_a["late_cents"] == 0  # at the window end: outside
    assert kit_a["whole_kit_net_cents"] == 34000
    assert kit_a["partial_net_cents"] == 18000
    assert kit_a["whole_kit_share_percent"] == 65.38
    assert kit_a["maintenance_cents"] == 9000
    assert kit_a["maintenance_orders"] == 2
    assert kit_a["depreciation_cents"] == 20400
    assert kit_a["writeoff_cents"] == 2001
    assert kit_a["direct_costs_cents"] == 31401
    assert kit_a["profit_cents"] == 20599
    assert kit_a["margin_percent"] == 39.61
    assert kit_a["return_on_replacement_percent"] == 2.02
    assert kit_a["revenue_per_kit_day_cents"] == 712.33
    assert kit_a["profit_per_kit_day_cents"] == 282.18
    assert kit_a["payback_years"] == 9.9
    assert kit_a["band"] == "profitable"
    assert kit_a["flags"] == ["writeoff_present"]
    components = {row["asset_code"]: row for row in kit_a["components"]}
    # Remainder cents land on GEN-1, first line by depot then asset.
    assert components["GEN-1"]["net_revenue_cents"] == 17000
    assert components["GEN-1"]["maintenance_cents"] == 6000
    assert components["GEN-1"]["depreciation_cents"] == 18000
    assert components["GEN-1"]["writeoff_cents"] == 1001
    assert components["GEN-1"]["profit_cents"] == -8001
    assert components["DRILL-1"]["net_revenue_cents"] == 35000
    assert components["DRILL-1"]["profit_cents"] == 28600
    assert sum(row["profit_cents"] for row in kit_a["components"]) == kit_a["profit_cents"]

    # The drill's shares count in KIT-B too, including rental 1
    # where it went out as part of KIT-A: partial revenue there.
    assert kit_b["rank"] == 2
    assert kit_b["rental_count"] == 3
    assert kit_b["gross_revenue_cents"] == 45500
    assert kit_b["credits_cents"] == 500
    assert kit_b["net_revenue_cents"] == 45000
    assert kit_b["rental_cents"] == 42500
    assert kit_b["damage_cents"] == 2500
    assert kit_b["whole_kit_net_cents"] == 20000
    assert kit_b["partial_net_cents"] == 25000
    assert kit_b["whole_kit_share_percent"] == 44.44
    assert kit_b["maintenance_cents"] == 3000  # drill only; GEN-2 scheduled excluded
    assert kit_b["depreciation_cents"] == 30400
    assert kit_b["writeoff_cents"] == 1000  # drill share of rental 1
    assert kit_b["profit_cents"] == 10600
    assert kit_b["margin_percent"] == 23.56
    assert kit_b["return_on_replacement_percent"] == 0.7
    assert kit_b["payback_years"] == 28.68
    assert kit_b["band"] == "profitable"
    assert kit_b["flags"] == ["writeoff_present"]

    assert empty["rank"] is None
    assert empty["band"] == "empty"
    assert empty["flags"] == ["empty"]
    assert empty["net_revenue_cents"] == 0
    assert empty["profit_cents"] == 0
    assert empty["margin_percent"] is None
    assert empty["revenue_per_kit_day_cents"] is None

    totals = report["totals"]
    assert totals["kit_count"] == 3
    assert totals["empty_kit_count"] == 1
    assert totals["component_slots"] == 4
    assert totals["profitable_count"] == 2
    assert totals["loss_making_count"] == 0
    # Kit-attributed: the drill counts in both kits, so kit net
    # exceeds the window fleet net reported beside it.
    assert totals["gross_revenue_cents"] == 98501
    assert totals["credits_cents"] == 1501
    assert totals["net_revenue_cents"] == 97000
    assert totals["whole_kit_net_cents"] == 54000
    assert totals["partial_net_cents"] == 43000
    assert totals["whole_kit_share_percent"] == 55.67
    assert totals["maintenance_cents"] == 12000
    assert totals["depreciation_cents"] == 50800
    assert totals["writeoff_cents"] == 3001
    assert totals["profit_cents"] == 31199
    assert totals["margin_percent"] == 32.16
    assert totals["rental_cents"] == 89500
    assert totals["damage_cents"] == 7500
    assert totals["window_gross_cents"] == 71000
    assert totals["window_credits_cents"] == 1001
    assert totals["window_net_revenue_cents"] == 69999
    assert totals["window_writeoff_cents"] == 2001  # linked only
    assert totals["unattributed_net_cents"] == 999


def test_limit_filter_single_and_rows(store: Store) -> None:
    _seed_world(store)
    limited = kit_profitability.kit_profitability_report(store, START, END, limit=1)
    assert [kit["kit_code"] for kit in limited["kits"]] == ["KIT-A"]
    assert limited["totals"]["kit_count"] == 3  # totals cover all
    assert limited["totals"]["net_revenue_cents"] == 97000

    only_b = kit_profitability.kit_profitability_report(store, START, END, kit_code="KIT-B")
    assert [kit["kit_code"] for kit in only_b["kits"]] == ["KIT-B"]
    assert only_b["totals"]["kit_count"] == 1
    assert only_b["totals"]["net_revenue_cents"] == 45000

    single = kit_profitability.kit_profitability(store, "KIT-B", START, END)
    assert single["rank"] == 2  # fleet rank kept
    assert single["profit_cents"] == 10600
    assert single["starts_at"] == stamp(START)
    with raises_code(NotFoundError, "kit_not_found"):
        kit_profitability.kit_profitability(store, "KIT-NOPE", START, END)
    with raises_code(NotFoundError, "kit_not_found"):
        kit_profitability.kit_profitability_report(store, START, END, kit_code="KIT-NOPE")

    rows = kit_profitability.kit_profitability_rows(
        kit_profitability.kit_profitability_report(store, START, END)
    )
    assert [row["kit_code"] for row in rows] == ["KIT-A", "KIT-B", "KIT-EMPTY"]
    assert rows[0]["profit_cents"] == 20599
    assert rows[0]["rental_cents"] == 47000
    assert rows[0]["flags"] == "writeoff_present"
    assert "components" not in rows[0]
    with raises_code(ValidationError, "bad_report"):
        kit_profitability.kit_profitability_rows({"kits": [{"kit_code": "KIT-A"}]})
    with raises_code(ValidationError, "bad_report"):
        kit_profitability.kit_profitability_rows({})


def test_quiet_kits_and_empty_store(store: Store) -> None:
    report = kit_profitability.kit_profitability_report(store, START, END)
    assert report["kits"] == []
    assert report["totals"]["kit_count"] == 0
    assert report["totals"]["net_revenue_cents"] == 0
    assert report["totals"]["margin_percent"] is None
    assert report["totals"]["window_net_revenue_cents"] == 0

    seed_fleet(store, kits=True)
    quiet = kit_profitability.kit_profitability_report(store, START, END)
    kit_a = quiet["kits"][0]
    # No revenue but depreciation still runs: loss-making, honest.
    assert kit_a["kit_code"] == "KIT-A"  # -20,400 ranks above KIT-B -30,400
    by_code = {kit["kit_code"]: kit for kit in quiet["kits"]}
    assert by_code["KIT-A"]["net_revenue_cents"] == 0
    assert by_code["KIT-A"]["profit_cents"] == -20400
    assert by_code["KIT-A"]["band"] == "loss_making"
    assert by_code["KIT-A"]["flags"] == ["loss_making", "no_revenue"]
    assert by_code["KIT-A"]["margin_percent"] is None
    assert by_code["KIT-A"]["whole_kit_share_percent"] is None


def test_validation_and_offset_equivalence(store: Store) -> None:
    _seed_world(store)
    with raises_code(ValidationError, "bad_window"):
        kit_profitability.kit_profitability_report(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        kit_profitability.kit_profitability_report(store, START, START + timedelta(days=3661))
    with raises_code(ValidationError, "bad_time"):
        kit_profitability.kit_profitability_report(store, "2026-02-02T09:00:00.5Z", END)
    with raises_code(ValidationError, "bad_time"):
        kit_profitability.kit_profitability_report(
            store,
            datetime(2026, 2, 2, 9, 0),
            END,  # naive
        )

    class OffsetLess(tzinfo):
        def utcoffset(self, dt: datetime | None) -> None:
            return None

    with raises_code(ValidationError, "bad_time"):
        kit_profitability.kit_profitability_report(
            store, datetime(2026, 2, 2, 9, 0, tzinfo=OffsetLess()), END
        )
    with raises_code(ValidationError, "bad_int"):
        kit_profitability.kit_profitability_report(store, START, END, limit=0)
    with raises_code(ValidationError, "bad_int"):
        kit_profitability.kit_profitability_report(store, START, END, limit=10**5000)
    with raises_code(ValidationError, "bad_int"):
        kit_profitability.kit_profitability_report(store, START, END, life_years=True)
    with raises_code(ValidationError, "bad_int"):
        kit_profitability.kit_profitability_report(store, START, END, life_years=101)

    # The same window written with a +02:00 offset answers identically.
    offset = timezone(timedelta(hours=2))
    shifted = kit_profitability.kit_profitability_report(
        store, START.astimezone(offset), END.astimezone(offset)
    )
    plain = kit_profitability.kit_profitability_report(store, START, END)
    assert shifted["totals"] == plain["totals"]
    assert shifted["starts_at"] == plain["starts_at"]
