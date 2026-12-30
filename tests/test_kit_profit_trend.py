"""Kit profit trend: monthly profit after upkeep, wear and write-offs."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

from conftest import CREATED, audit_count, raises_code, seed_fleet, set_asset_status, stamp
from kitward import kit_profit_trend
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
START = datetime(2026, 1, 1, tzinfo=UTC)
END = datetime(2026, 5, 1, tzinfo=UTC)  # four complete months, 120 days


def _month(month: int, day: int = 15) -> datetime:
    return datetime(2026, month, day, 9, tzinfo=UTC)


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
            (reservation_id, stamp(_month(1, 2)), stamp(_month(1, 4)), CREATED),
        )
        conn.executemany(
            "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (?, ?, 10000, 50000)",
            [(reservation_id, asset_id) for asset_id in asset_ids],
        )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
            "status, created_at) VALUES (?, ?, ?, ?, ?, 'returned', ?)",
            (reservation_id, reservation_id, stamp(_month(1, 2)), stamp(_month(1, 4)),
             stamp(_month(1, 4)), CREATED),
        )  # fmt: skip
        conn.executemany(
            "INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, ?, ?, ?)",
            [(reservation_id, kind, amount, stamp(created)) for kind, amount, created in charges],
        )


def _seed_world(store: Store) -> None:
    """Revenue world plus maintenance and write-offs, all exact.

    KIT-A net by month 20,001 / 8,000 / 15,000 / 41,000; KIT-B
    10,000 / 8,000 / 30,000 / 20,500 (the drill counts in both).
    Maintenance done: GEN-1 Jan 6,000 and Apr 5,000, DRILL-1 Feb
    3,000 (both kits), SAW-1 Mar 4,000 (no kit), GEN-2 Apr scheduled
    9,999 (excluded). Write-offs: rental 1 Jan 2,001 (KIT-A whole,
    drill share 1,000 to KIT-B), unlinked Feb 500, rental 3 Mar
    3,000 (KIT-B whole, drill share 1,500 to KIT-A). Depreciation
    at life 10: KIT-A replacement 1,020,000 gives 8,663 / 7,825 /
    8,663 / 8,384; KIT-B replacement 1,520,000 gives 12,910 /
    11,660 / 12,910 / 12,493.
    """
    seed_fleet(store, kits=True)
    _hire(store, 1, [1, 3], [("rental", 555, datetime(2025, 12, 31, tzinfo=UTC)),
                             ("rental", 20001, _month(1)), ("late", 777, END)])  # fmt: skip
    _hire(store, 2, [3], [("rental", 8000, _month(2))])
    _hire(store, 3, [2, 3], [("rental", 30000, _month(3))])
    _hire(store, 4, [1, 3], [("rental", 40000, _month(4)), ("damage", 2000, _month(4)),
                             ("rental", -1000, _month(4))])  # fmt: skip
    _hire(store, 5, [4], [("rental", 7000, _month(2))])
    _hire(store, 6, [], [("other", 999, _month(3))])
    with store.transaction() as conn:
        conn.executemany(
            "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
            "cost_cents, created_at) VALUES (?, 'service', ?, ?, ?, ?, ?)",
            [(1, stamp(_month(1)), stamp(_month(1, 16)), "done", 6000, CREATED),
             (3, stamp(_month(2)), stamp(_month(2, 16)), "done", 3000, CREATED),
             (4, stamp(_month(3)), stamp(_month(3, 16)), "done", 4000, CREATED),
             (1, stamp(_month(4)), stamp(_month(4, 16)), "done", 5000, CREATED),
             (2, stamp(_month(4)), stamp(_month(4, 16)), "scheduled", 9999, CREATED)],
        )  # fmt: skip
        conn.executemany(
            "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, created_at) "
            "VALUES (1, ?, 'writeoff', ?, ?)",
            [(1, 2001, stamp(_month(1))), (None, 500, stamp(_month(2))),
             (3, 3000, stamp(_month(3)))],
        )  # fmt: skip


def test_exact_monthly_profit_trend(store: Store) -> None:
    _seed_world(store)
    before = audit_count(store)
    report = kit_profit_trend.kit_profit_trend_report(store, START, END)
    assert audit_count(store) == before  # read-only
    assert report["life_years"] == 10
    assert report["window_seconds"] == 120 * 86400
    assert [kit["kit_code"] for kit in report["kits"]] == ["KIT-A", "KIT-B", "KIT-EMPTY"]

    kit_a, kit_b, empty = report["kits"]
    assert kit_a["rank"] == 1
    assert [m["month"] for m in kit_a["months"]] == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(m["complete"] for m in kit_a["months"])
    assert [m["net_cents"] for m in kit_a["months"]] == [20001, 8000, 15000, 41000]
    assert [m["maintenance_cents"] for m in kit_a["months"]] == [6000, 3000, 0, 5000]
    assert [m["depreciation_cents"] for m in kit_a["months"]] == [8663, 7825, 8663, 8384]
    assert [m["writeoff_cents"] for m in kit_a["months"]] == [2001, 0, 1500, 0]
    assert [m["direct_costs_cents"] for m in kit_a["months"]] == [16664, 10825, 10163, 13384]
    assert [m["profit_cents"] for m in kit_a["months"]] == [3337, -2825, 4837, 27616]
    assert [m["margin_percent"] for m in kit_a["months"]] == [16.68, -35.31, 32.25, 67.36]
    assert [m["cumulative_profit_cents"] for m in kit_a["months"]] == [3337, 512, 5349, 32965]
    assert [m["change_cents"] for m in kit_a["months"]] == [None, -6162, 7662, 22779]
    assert [m["change_percent"] for m in kit_a["months"]] == [None, -184.66, None, 470.93]
    assert kit_a["replacement_value_cents"] == 1020000
    assert kit_a["net_revenue_cents"] == 84001
    assert kit_a["maintenance_cents"] == 14000
    assert kit_a["maintenance_orders"] == 3
    assert kit_a["depreciation_cents"] == 33535
    assert kit_a["writeoff_cents"] == 3501
    assert kit_a["direct_costs_cents"] == 51036
    assert kit_a["profit_cents"] == 32965
    assert kit_a["margin_percent"] == 39.24
    assert kit_a["return_on_replacement_percent"] == 3.23
    assert kit_a["revenue_per_kit_day_cents"] == 700.01
    assert kit_a["profit_per_kit_day_cents"] == 274.71
    assert kit_a["band"] == "profitable"
    assert kit_a["active_month_count"] == 4
    assert kit_a["profitable_month_count"] == 3
    assert kit_a["loss_month_count"] == 1
    assert kit_a["mean_monthly_profit_cents"] == 8241.25
    assert kit_a["slope_cents_per_month"] == 8049.9
    assert kit_a["intercept_cents"] == -3833.6
    assert kit_a["direction"] == "improving"
    assert kit_a["first_half_profit_cents"] == 512
    assert kit_a["second_half_profit_cents"] == 32453
    assert kit_a["momentum_cents"] == 31941
    assert kit_a["momentum_percent"] == 6238.48
    assert kit_a["volatility_cents"] == 11548.63
    assert kit_a["peak_month"] == "2026-04"
    assert kit_a["peak_profit_cents"] == 27616
    assert kit_a["trough_month"] == "2026-02"
    assert kit_a["trough_profit_cents"] == -2825
    assert kit_a["growth_streak_months"] == 2
    assert kit_a["decline_streak_months"] == 1
    assert kit_a["flags"] == ["writeoff_present"]

    assert kit_b["rank"] == 2
    assert [m["net_cents"] for m in kit_b["months"]] == [10000, 8000, 30000, 20500]
    assert [m["maintenance_cents"] for m in kit_b["months"]] == [0, 3000, 0, 0]
    assert [m["depreciation_cents"] for m in kit_b["months"]] == [12910, 11660, 12910, 12493]
    assert [m["writeoff_cents"] for m in kit_b["months"]] == [1000, 0, 3000, 0]
    assert [m["profit_cents"] for m in kit_b["months"]] == [-3910, -6660, 14090, 8007]
    assert [m["cumulative_profit_cents"] for m in kit_b["months"]] == [-3910, -10570, 3520, 11527]
    assert [m["change_percent"] for m in kit_b["months"]] == [None, None, None, -43.17]
    assert kit_b["net_revenue_cents"] == 68500
    assert kit_b["direct_costs_cents"] == 56973
    assert kit_b["profit_cents"] == 11527
    assert kit_b["margin_percent"] == 16.83
    assert kit_b["return_on_replacement_percent"] == 0.76
    assert kit_b["profit_per_kit_day_cents"] == 96.06
    assert kit_b["slope_cents_per_month"] == 5650.1
    assert kit_b["intercept_cents"] == -5593.4
    assert kit_b["direction"] == "improving"
    assert kit_b["momentum_cents"] == 32667
    assert kit_b["momentum_percent"] is None  # first half lost money
    assert kit_b["volatility_cents"] == 8500.97
    assert kit_b["flags"] == ["writeoff_present", "mostly_partial"]

    assert empty["rank"] is None
    assert empty["empty"] is True
    assert empty["profit_cents"] == 0
    assert empty["margin_percent"] is None
    assert empty["direction"] == "insufficient_data"
    assert empty["peak_month"] is None
    assert empty["flags"] == ["empty"]
    assert all(m["profit_cents"] == 0 for m in empty["months"])

    fleet = report["fleet_months"]
    assert [m["net_cents"] for m in fleet] == [20001, 15000, 30999, 41000]
    assert [m["unattributed_net_cents"] for m in fleet] == [0, 0, 999, 0]
    assert [m["kit_attributed_net_cents"] for m in fleet] == [30001, 16000, 45000, 61500]
    assert [m["kit_maintenance_cents"] for m in fleet] == [6000, 6000, 0, 5000]
    assert [m["kit_depreciation_cents"] for m in fleet] == [21573, 19485, 21573, 20877]
    assert [m["kit_writeoff_cents"] for m in fleet] == [3001, 0, 4500, 0]
    assert [m["kit_profit_cents"] for m in fleet] == [-573, -9485, 18927, 35623]
    assert [m["cumulative_profit_cents"] for m in fleet] == [-573, -10058, 8869, 44492]
    assert [m["maintenance_cents"] for m in fleet] == [6000, 3000, 4000, 5000]
    assert [m["writeoff_cents"] for m in fleet] == [2001, 500, 3000, 0]
    assert [m["active_kits"] for m in fleet] == [2, 2, 2, 2]

    totals = report["totals"]
    assert totals["kit_count"] == 3
    assert totals["profitable_count"] == 2
    assert totals["improving_count"] == 2
    assert totals["insufficient_data_count"] == 1
    assert totals["window_gross_cents"] == 108000
    assert totals["window_net_cents"] == 107000
    assert totals["unattributed_net_cents"] == 999
    # Overlap: the drill counts in both kits, so attributed exceeds
    # the window net even though SAW-1 reaches no kit.
    assert totals["kit_attributed_net_cents"] == 152501
    assert totals["kit_maintenance_cents"] == 17000
    assert totals["kit_depreciation_cents"] == 83508
    assert totals["kit_writeoff_cents"] == 7501
    assert totals["kit_direct_costs_cents"] == 108009
    assert totals["kit_profit_cents"] == 44492
    assert totals["margin_percent"] == 29.17
    assert totals["window_maintenance_cents"] == 18000
    assert totals["window_writeoff_cents"] == 5501
    assert totals["unlinked_writeoff_cents"] == 500
    assert totals["fleet_slope_cents_per_month"] == 13700.0
    assert totals["fleet_direction"] == "improving"
    assert totals["fleet_mean_monthly_profit_cents"] == 11123.0
    assert totals["fleet_momentum_cents"] == 64608
    assert totals["fleet_volatility_cents"] == 17483.12
    assert totals["fleet_peak_month"] == "2026-04"
    assert totals["fleet_trough_month"] == "2026-02"


def test_partial_months_silent_loss_and_life_years(store: Store) -> None:
    seed_fleet(store, kits=True)
    # KIT-A whole in January only; silent months still bear wear.
    _hire(store, 1, [1, 3], [("rental", 20000, _month(1, 20))])
    report = kit_profit_trend.kit_profit_trend_report(
        store, datetime(2026, 1, 15, tzinfo=UTC), datetime(2026, 3, 15, tzinfo=UTC)
    )
    kit_a = report["kits"][0]
    assert [m["complete"] for m in kit_a["months"]] == [False, True, False]
    assert [m["depreciation_cents"] for m in kit_a["months"]] == [4751, 7825, 3912]
    assert [m["profit_cents"] for m in kit_a["months"]] == [15249, -7825, -3912]
    assert kit_a["active_month_count"] == 1
    assert kit_a["direction"] == "insufficient_data"
    assert kit_a["slope_cents_per_month"] == -9580.5
    assert "silent_latest_month" in kit_a["flags"]
    kit_b = report["kits"][1]
    assert [m["profit_cents"] for m in kit_b["months"]] == [2921, -11660, -5830]

    # Halving the life doubles January wear for KIT-A, to the cent.
    short = kit_profit_trend.kit_profit_trend_report(store, START, END, life_years=5)
    assert short["kits"][0]["months"][0]["depreciation_cents"] == 17326
    assert short["life_years"] == 5


def test_filter_limit_single_rows_and_retired(store: Store) -> None:
    _seed_world(store)
    only_b = kit_profit_trend.kit_profit_trend_report(store, START, END, kit_code="KIT-B")
    assert [kit["kit_code"] for kit in only_b["kits"]] == ["KIT-B"]
    assert only_b["totals"]["kit_count"] == 1
    assert only_b["totals"]["kit_profit_cents"] == 11527
    assert only_b["totals"]["window_net_cents"] == 107000

    limited = kit_profit_trend.kit_profit_trend_report(store, START, END, limit=1)
    assert [kit["kit_code"] for kit in limited["kits"]] == ["KIT-A"]
    assert limited["totals"]["kit_count"] == 3
    assert limited["totals"]["kit_profit_cents"] == 44492
    assert len(limited["fleet_months"]) == 4

    single = kit_profit_trend.kit_profit_trend(store, "KIT-B", START, END)
    assert single["rank"] == 2
    assert single["profit_cents"] == 11527
    assert single["starts_at"] == "2026-01-01T00:00:00Z"
    assert single["life_years"] == 10

    report = kit_profit_trend.kit_profit_trend_report(store, START, END)
    rows = kit_profit_trend.kit_profit_trend_rows(report)
    assert len(rows) == 12
    assert rows[0]["kit_code"] == "KIT-A"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["profit_cents"] == 3337
    assert rows[0]["cumulative_profit_cents"] == 3337
    assert rows[0]["change_cents"] is None
    assert [row["kit_code"] for row in rows] == ["KIT-A"] * 4 + ["KIT-B"] * 4 + ["KIT-EMPTY"] * 4
    assert sum(row["profit_cents"] for row in rows) == 44492
    with raises_code(ValidationError, "bad_report"):
        kit_profit_trend.kit_profit_trend_rows({"kits": [{"kit_code": "KIT-A"}]})
    with raises_code(ValidationError, "bad_report"):
        kit_profit_trend.kit_profit_trend_rows({})

    set_asset_status(store, "GEN-2", "retired")
    kit_b = kit_profit_trend.kit_profit_trend(store, "KIT-B", START, END)
    assert kit_b["has_unrentable_component"] is True
    assert "has_unrentable_component" in kit_b["flags"]
    assert kit_b["profit_cents"] == 11527


def test_empty_store_and_offset_equivalence(store: Store) -> None:
    report = kit_profit_trend.kit_profit_trend_report(store, START, END)
    assert report["kits"] == []
    assert report["totals"]["kit_count"] == 0
    assert report["totals"]["kit_profit_cents"] == 0
    assert report["totals"]["margin_percent"] is None
    assert report["totals"]["fleet_direction"] == "insufficient_data"
    assert all(m["profit_cents"] == 0 for m in report["fleet_months"])

    _seed_world(store)
    offset = kit_profit_trend.kit_profit_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00"
    )
    plain = kit_profit_trend.kit_profit_trend_report(store, START, END)
    assert offset["starts_at"] == plain["starts_at"] == "2026-01-01T00:00:00Z"
    assert offset["totals"] == plain["totals"]


class _Offsetless(tzinfo):
    """A tzinfo whose offset is unknown: naive in effect."""

    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None


def test_validation_matrix(store: Store) -> None:
    seed_fleet(store, kits=True)
    with raises_code(ValidationError, "bad_time"):
        kit_profit_trend.kit_profit_trend_report(store, datetime(2026, 1, 1), END)
    with raises_code(ValidationError, "bad_time"):
        kit_profit_trend.kit_profit_trend_report(
            store, datetime(2026, 1, 1, tzinfo=_Offsetless()), END
        )
    with raises_code(ValidationError, "bad_time"):
        kit_profit_trend.kit_profit_trend_report(store, "2026-01-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_window"):
        kit_profit_trend.kit_profit_trend_report(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        kit_profit_trend.kit_profit_trend_report(store, START, START)
    with raises_code(ValidationError, "bad_window"):
        kit_profit_trend.kit_profit_trend_report(store, START, START + timedelta(days=3661))
    for bad_limit in (0, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            kit_profit_trend.kit_profit_trend_report(store, START, END, limit=bad_limit)
    for bad_life in (0, 101, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            kit_profit_trend.kit_profit_trend_report(store, START, END, life_years=bad_life)
    with raises_code(NotFoundError, "kit_not_found"):
        kit_profit_trend.kit_profit_trend_report(store, START, END, kit_code="KIT-Z")
    with raises_code(NotFoundError, "kit_not_found"):
        kit_profit_trend.kit_profit_trend(store, "KIT-Z", START, END)
    with raises_code(ValidationError, "bad_code"):
        kit_profit_trend.kit_profit_trend(store, "not a kit!", START, END)
