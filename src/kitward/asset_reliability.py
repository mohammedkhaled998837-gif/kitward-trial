"""Asset reliability: failure frequency, repair time and availability.

One read-only report over a half-open window ``[starts_at, ends_at)``.
A **failure** is a ``done``/``in_progress`` maintenance order
overlapping the asset's effective window; ``scheduled`` and
``cancelled`` orders are only counted beside the figures. The
register does not separate planned servicing from breakdowns, so
every intervention counts -- stated, not guessed around.

Exact seconds throughout: exposure is the window clipped at
registration, repair time the merged clipped failure windows, uptime
the rest. **MTBF** is uptime per failure, **MTTR** repair time per
failure; both ``None`` with no failure, never fabricated. Hire time
gives failures per 100 hire-days; successive failure starts give gap
statistics and repeats within thirty days; the window halves give an
improving/stable/worsening direction. Bands judge exact availability:
``excellent`` 99%+, ``good`` 97%+, ``watch`` 90%+, ``poor`` 75%+,
``critical`` below, ``insufficient_data`` under seven exposure days.
Fleet and rollup figures pool seconds and failures before dividing.
Retired/lost assets are excluded and counted (the single-asset call
still answers); percents/days are exact rationals, half-up 2dp.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.asset_reliability_cohort import assets as _assets
from kitward.asset_reliability_cohort import hire as _hire
from kitward.asset_reliability_cohort import inspections as _inspections
from kitward.asset_reliability_cohort import orders as _orders
from kitward.asset_reliability_scoring import BANDS
from kitward.asset_reliability_scoring import DAY_SECONDS as _DAY
from kitward.asset_reliability_scoring import entry as _entry
from kitward.asset_reliability_scoring import pooled as _pooled
from kitward.asset_reliability_scoring import rollups as _rollups
from kitward.asset_report_support import band_counts as _band_counts
from kitward.asset_report_support import projected_rows_fn as _projected_rows_fn
from kitward.asset_report_support import single_window_asset as _single_window_asset
from kitward.asset_report_support import two_decimals as _two_decimals
from kitward.asset_report_support import window_asset_entries as _window_asset_entries
from kitward.asset_report_support import window_report_envelope as _window_report_envelope
from kitward.store import Store
from kitward.timeparse import aware_instant, require_window
from kitward.trend_support import Instant as Instant
from kitward.trend_support import TrendCall, require_window_cap, trend_report
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import median_fraction as _median_fraction

__all__ = [
    "BANDS",
    "Instant",
    "asset_reliability",
    "reliability_report",
    "reliability_rows",
]


def _instant(value: Instant, *, field: str) -> datetime:
    """An aware instant; fractional seconds refused, never truncated."""
    return aware_instant(value, field=field, fractional="refuse")


def _report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    asset_code: str | None,
    depot_code: str | None,
    category_code: str | None,
    limit: int | None,
    include_excluded_statuses: bool,
) -> dict[str, Any]:
    start = _instant(starts_at, field="starts_at")
    end = _instant(ends_at, field="ends_at")
    require_window(start, end)
    require_window_cap(start, end)
    cap = _checked_limit(limit)
    rows = _assets(store, asset_code, depot_code, category_code)
    orders = _orders(store, start, end)
    inspections = _inspections(store, start, end)
    hire = _hire(store, start, end)
    entries, excluded_assets, excluded_not_in_service = _window_asset_entries(
        rows,
        end,
        include_excluded_statuses,
        lambda row: _entry(
            row,
            orders.get(int(row["id"]), []),
            inspections.get(int(row["id"]), {"pass": 0, "fail": 0, "damage_cents": 0}),
            hire.get(int(row["id"]), {"intervals": [], "started": 0, "completed": 0}),
            start,
            end,
        ),
    )
    entries.sort(
        key=lambda entry: (
            Fraction(int(entry["uptime_seconds"]), int(entry["exposure_seconds"])),
            -int(entry["failure_count"]),
            str(entry["asset_code"]),
        )
    )
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank
    totals = _pooled(entries)
    band_counts = _band_counts(entries, BANDS)
    mtbfs = [
        Fraction(int(entry["uptime_seconds"]), int(entry["failure_count"]) * _DAY)
        for entry in entries
        if int(entry["failure_count"]) > 0
    ]
    median = _median_fraction(mtbfs)
    median_mtbf = _two_decimals(median) if median is not None else None
    totals.update(
        {
            "excluded_assets": excluded_assets,
            "excluded_not_in_service": excluded_not_in_service,
            "assets_with_failures": sum(1 for e in entries if int(e["failure_count"]) > 0),
            "assets_without_failures": sum(1 for e in entries if int(e["failure_count"]) == 0),
            "repeat_failure_assets": sum(
                1 for e in entries if int(e["repeat_failures_within_30_days"]) > 0
            ),
            "hire_seconds": sum(int(e["hire_seconds"]) for e in entries),
            "inspections_pass": sum(int(e["inspections_pass"]) for e in entries),
            "inspections_fail": sum(int(e["inspections_fail"]) for e in entries),
            "band_counts": band_counts,
            "median_mtbf_days": median_mtbf,
            "worst_asset_code": entries[0]["asset_code"] if entries else None,
        }
    )
    return _window_report_envelope(
        start,
        end,
        entries[:cap] if cap is not None else entries,
        totals,
        {
            "by_depot": _rollups(entries, "depot_code", "depot_code"),
            "by_category": _rollups(entries, "category_code", "category_code"),
        },
    )


@trend_report("depot_code", "category_code", "limit")
def reliability_report(call: TrendCall) -> dict[str, Any]:
    """Fleet reliability over the window, worst availability first."""
    store, starts_at, ends_at = call.store, call.starts_at, call.ends_at
    return _report(
        store, starts_at, ends_at, None, call.depot_code, call.category_code, call.limit, False
    )


def asset_reliability(
    store: Store, asset_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One asset's entry; retired/lost still answer, unborn refuse."""
    return _single_window_asset(
        store,
        asset_code,
        lambda code: _report(store, starts_at, ends_at, code, None, None, None, True),
    )


reliability_rows = _projected_rows_fn(
    "a reliability report",
    "rank asset_code depot_code category_code status exposure_days "
    "availability_percent failure_count mtbf_days mttr_days "
    "failure_rate_per_1000_days failures_per_100_hire_days "
    "maintenance_cost_cents trend band",
    ("asset_code", "band"),
)
