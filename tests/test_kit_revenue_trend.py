"""Kit revenue trend: monthly attributed cents, whole/partial, slopes."""

from __future__ import annotations

from datetime import datetime, timezone

from conftest import (
    assert_rows_sum,
    assert_trend_rows_refuse_foreign,
    assert_trend_validation,
    raises_code,
    read_only,
    seed_fleet,
    set_asset_status,
)
from kitward import kit_revenue_trend
from kitward.errors import ValidationError
from kitward.store import Store
from trend_seeders import assert_trend_offset_exact, assert_trend_unknown
from trend_seeders import kit_trend_hire as _hire

UTC = timezone.utc
START = datetime(2026, 1, 1, tzinfo=UTC)
END = datetime(2026, 5, 1, tzinfo=UTC)  # four complete months


def _month(month: int, day: int = 15) -> datetime:
    return datetime(2026, month, day, 9, tzinfo=UTC)


def _seed_world(store: Store) -> None:
    """KIT-A whole, drill alone, KIT-B whole, KIT-A whole again.

    Jan KIT-A whole 20,001 (GEN-1 10,001 with the remainder cent,
    DRILL-1 10,000); Feb drill alone 8,000 and SAW-1 7,000 (no kit);
    Mar KIT-B whole 30,000 and a line-less 999; Apr KIT-A whole
    40,000 + 2,000 damage - 1,000 credit. Charges before the window
    and at its end are outside.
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


def test_exact_monthly_trend(store: Store) -> None:
    _seed_world(store)
    with read_only(store):
        report = kit_revenue_trend.kit_revenue_trend_report(store, START, END)
    assert [kit["kit_code"] for kit in report["kits"]] == ["KIT-A", "KIT-B", "KIT-EMPTY"]

    kit_a, kit_b, empty = report["kits"]
    assert kit_a["rank"] == 1
    assert [m["month"] for m in kit_a["months"]] == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(m["complete"] for m in kit_a["months"])
    assert [m["net_cents"] for m in kit_a["months"]] == [20001, 8000, 15000, 41000]
    assert [m["gross_cents"] for m in kit_a["months"]] == [20001, 8000, 15000, 42000]
    assert [m["credits_cents"] for m in kit_a["months"]] == [0, 0, 0, 1000]
    assert [m["whole_kit_net_cents"] for m in kit_a["months"]] == [20001, 0, 0, 41000]
    assert [m["partial_net_cents"] for m in kit_a["months"]] == [0, 8000, 15000, 0]
    assert [m["cumulative_net_cents"] for m in kit_a["months"]] == [20001, 28001, 43001, 84001]
    assert [m["change_cents"] for m in kit_a["months"]] == [None, -12001, 7000, 26000]
    assert [m["change_percent"] for m in kit_a["months"]] == [None, -60.0, 87.5, 173.33]
    assert [m["charge_count"] for m in kit_a["months"]] == [1, 1, 1, 3]
    assert [m["whole_kit_rentals"] for m in kit_a["months"]] == [1, 0, 0, 1]
    assert kit_a["months"][3]["rental_cents"] == 39000
    assert kit_a["months"][3]["damage_cents"] == 2000
    assert kit_a["gross_revenue_cents"] == 85001
    assert kit_a["credits_cents"] == 1000
    assert kit_a["net_revenue_cents"] == 84001
    assert kit_a["whole_kit_net_cents"] == 61001
    assert kit_a["partial_net_cents"] == 23000
    assert kit_a["whole_kit_share_percent"] == 72.62
    assert kit_a["rental_cents"] == 82001
    assert kit_a["damage_cents"] == 2000
    assert kit_a["late_cents"] == 0  # at the window end: outside
    assert kit_a["rental_count"] == 4
    assert kit_a["whole_kit_rentals"] == 2
    assert kit_a["partial_rentals"] == 2
    assert kit_a["active_month_count"] == 4
    assert kit_a["first_active_month"] == "2026-01"
    assert kit_a["last_active_month"] == "2026-04"
    assert kit_a["mean_monthly_net_cents"] == 21000.25
    assert kit_a["slope_cents_per_month"] == 6999.7
    assert kit_a["intercept_cents"] == 10500.7
    assert kit_a["direction"] == "improving"
    assert kit_a["first_half_net_cents"] == 28001
    assert kit_a["second_half_net_cents"] == 56000
    assert kit_a["momentum_cents"] == 27999
    assert kit_a["momentum_percent"] == 99.99
    assert kit_a["volatility_cents"] == 12308.51
    assert kit_a["peak_month"] == "2026-04"
    assert kit_a["peak_net_cents"] == 41000
    assert kit_a["trough_month"] == "2026-02"
    assert kit_a["trough_net_cents"] == 8000
    assert kit_a["growth_streak_months"] == 2
    assert kit_a["decline_streak_months"] == 1
    assert kit_a["flags"] == []

    # The drill counts again in KIT-B; only March is whole.
    assert kit_b["rank"] == 2
    assert [m["net_cents"] for m in kit_b["months"]] == [10000, 8000, 30000, 20500]
    assert kit_b["gross_revenue_cents"] == 69000
    assert kit_b["credits_cents"] == 500
    assert kit_b["net_revenue_cents"] == 68500
    assert kit_b["whole_kit_net_cents"] == 30000
    assert kit_b["partial_net_cents"] == 38500
    assert kit_b["whole_kit_share_percent"] == 43.8
    assert kit_b["slope_cents_per_month"] == 5350.0
    assert kit_b["intercept_cents"] == 9100.0
    assert kit_b["direction"] == "improving"
    assert kit_b["momentum_cents"] == 32500
    assert kit_b["volatility_cents"] == 8820.25
    assert kit_b["peak_month"] == "2026-03"
    assert kit_b["flags"] == ["mostly_partial"]

    assert empty["rank"] is None
    assert empty["empty"] is True
    assert empty["net_revenue_cents"] == 0
    assert empty["whole_kit_share_percent"] is None
    assert empty["direction"] == "insufficient_data"
    assert empty["peak_month"] is None
    assert empty["flags"] == ["empty"]
    assert all(m["net_cents"] == 0 for m in empty["months"])

    fleet = report["fleet_months"]
    assert [m["net_cents"] for m in fleet] == [20001, 15000, 30999, 41000]
    assert [m["gross_cents"] for m in fleet] == [20001, 15000, 30999, 42000]
    assert [m["unattributed_net_cents"] for m in fleet] == [0, 0, 999, 0]
    assert [m["kit_attributed_net_cents"] for m in fleet] == [30001, 16000, 45000, 61500]
    assert [m["whole_kit_net_cents"] for m in fleet] == [20001, 0, 30000, 41000]
    assert [m["active_kits"] for m in fleet] == [2, 2, 2, 2]
    assert [m["cumulative_net_cents"] for m in fleet] == [20001, 35001, 66000, 107000]

    totals = report["totals"]
    assert totals["kit_count"] == 3
    assert totals["empty_kit_count"] == 1
    assert totals["component_slots"] == 4
    assert totals["improving_count"] == 2
    assert totals["insufficient_data_count"] == 1
    assert totals["window_gross_cents"] == 108000
    assert totals["window_credits_cents"] == 1000
    assert totals["window_net_cents"] == 107000
    assert totals["unattributed_net_cents"] == 999
    # Overlap: the drill's shares count in both kits, so attributed
    # exceeds the window net even though SAW-1 reaches no kit.
    assert totals["kit_attributed_net_cents"] == 152501
    assert totals["kit_gross_cents"] == 154001
    assert totals["kit_credits_cents"] == 1500
    assert totals["whole_kit_net_cents"] == 91001
    assert totals["partial_net_cents"] == 61500
    assert totals["whole_kit_share_percent"] == 59.67
    assert totals["fleet_slope_cents_per_month"] == 7899.6
    assert totals["fleet_direction"] == "improving"
    assert totals["fleet_mean_monthly_net_cents"] == 26750.0
    assert totals["fleet_momentum_cents"] == 36998
    assert totals["fleet_peak_month"] == "2026-04"
    assert totals["fleet_trough_month"] == "2026-02"


def test_partial_months_declining_and_silent(store: Store) -> None:
    seed_fleet(store, kits=True)
    # KIT-A whole in January only, then silence; window clips both
    # January and March, February is complete and silent.
    _hire(store, 1, [1, 3], [("rental", 20000, _month(1, 20))])
    report = kit_revenue_trend.kit_revenue_trend_report(
        store, datetime(2026, 1, 15, tzinfo=UTC), datetime(2026, 3, 15, tzinfo=UTC)
    )
    kit_a = report["kits"][0]
    assert kit_a["kit_code"] == "KIT-A"
    assert [m["month"] for m in kit_a["months"]] == ["2026-01", "2026-02", "2026-03"]
    assert [m["complete"] for m in kit_a["months"]] == [False, True, False]
    assert kit_a["months"][0]["month_start"] == "2026-01-15T00:00:00Z"
    assert kit_a["months"][2]["month_end"] == "2026-03-15T00:00:00Z"
    assert [m["net_cents"] for m in kit_a["months"]] == [20000, 0, 0]
    assert kit_a["active_month_count"] == 1
    assert kit_a["direction"] == "insufficient_data"
    assert kit_a["slope_cents_per_month"] == -10000.0
    assert "silent_latest_month" in kit_a["flags"]
    kit_b = report["kits"][1]
    assert [m["net_cents"] for m in kit_b["months"]] == [10000, 0, 0]
    assert kit_b["flags"] == ["never_hired_whole", "mostly_partial", "silent_latest_month"]


def test_filter_limit_single_rows_and_retired(store: Store) -> None:
    _seed_world(store)
    only_b = kit_revenue_trend.kit_revenue_trend_report(store, START, END, kit_code="KIT-B")
    assert [kit["kit_code"] for kit in only_b["kits"]] == ["KIT-B"]
    assert only_b["totals"]["kit_count"] == 1
    assert only_b["totals"]["kit_attributed_net_cents"] == 68500
    assert only_b["totals"]["window_net_cents"] == 107000

    limited = kit_revenue_trend.kit_revenue_trend_report(store, START, END, limit=1)
    assert [kit["kit_code"] for kit in limited["kits"]] == ["KIT-A"]
    assert limited["totals"]["kit_count"] == 3
    assert limited["totals"]["kit_attributed_net_cents"] == 152501
    assert len(limited["fleet_months"]) == 4

    single = kit_revenue_trend.kit_revenue_trend(store, "KIT-B", START, END)
    assert single["rank"] == 2
    assert single["net_revenue_cents"] == 68500
    assert single["starts_at"] == "2026-01-01T00:00:00Z"

    report = kit_revenue_trend.kit_revenue_trend_report(store, START, END)
    rows = kit_revenue_trend.kit_revenue_trend_rows(report)
    assert len(rows) == 12
    assert rows[0]["kit_code"] == "KIT-A"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["net_cents"] == 20001
    assert rows[0]["cumulative_net_cents"] == 20001
    assert rows[0]["change_cents"] is None
    assert [row["kit_code"] for row in rows] == ["KIT-A"] * 4 + ["KIT-B"] * 4 + ["KIT-EMPTY"] * 4
    assert_rows_sum(rows, "net_cents", 152501)
    assert_trend_rows_refuse_foreign(
        kit_revenue_trend.kit_revenue_trend_rows, "kits", "kit_code", "KIT-A"
    )

    set_asset_status(store, "GEN-2", "retired")
    kit_b = kit_revenue_trend.kit_revenue_trend(store, "KIT-B", START, END)
    assert kit_b["has_unrentable_component"] is True
    assert "has_unrentable_component" in kit_b["flags"]
    assert kit_b["net_revenue_cents"] == 68500


def test_empty_store_and_offset_equivalence(store: Store) -> None:
    report = kit_revenue_trend.kit_revenue_trend_report(store, START, END)
    assert report["kits"] == []
    assert report["totals"]["kit_count"] == 0
    assert report["totals"]["window_net_cents"] == 0
    assert report["totals"]["whole_kit_share_percent"] is None
    assert report["totals"]["fleet_direction"] == "insufficient_data"
    assert all(m["net_cents"] == 0 for m in report["fleet_months"])

    _seed_world(store)
    assert_trend_offset_exact(
        kit_revenue_trend.kit_revenue_trend_report,
        store,
        START,
        END,
        "2026-01-01T02:00:00+02:00",
        "2026-05-01T02:00:00+02:00",
        "2026-01-01T00:00:00Z",
    )


def test_validation_matrix(store: Store) -> None:
    seed_fleet(store, kits=True)
    assert_trend_validation(
        kit_revenue_trend.kit_revenue_trend_report,
        store,
        "2026-01-01T00:00:00Z",
        "2026-05-01T00:00:00Z",
    )
    assert_trend_unknown(
        store,
        START,
        END,
        "KIT-Z",
        single=kit_revenue_trend.kit_revenue_trend,
        entity="kit",
        report=kit_revenue_trend.kit_revenue_trend_report,
        filters=("kit",),
    )
    with raises_code(ValidationError, "bad_code"):
        kit_revenue_trend.kit_revenue_trend(store, "not a kit!", START, END)
