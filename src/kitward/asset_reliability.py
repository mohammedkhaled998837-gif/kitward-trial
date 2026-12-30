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
from kitward.asset_reliability_scoring import round2 as _round2
from kitward.asset_report_support import projected_rows_fn as _projected_rows_fn
from kitward.asset_report_support import report_asset_entry as _report_asset_entry
from kitward.store import Store
from kitward.timeparse import aware_instant, format_instant, parse_instant, require_window
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import require_window_cap
from kitward.validation import require_code

Instant = datetime | str

__all__ = [
    "BANDS",
    "Instant",
    "asset_reliability",
    "reliability_report",
    "reliability_rows",
]

_EXCLUDED_STATUSES = ("retired", "lost")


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
    entries: list[dict[str, Any]] = []
    excluded_assets = 0
    excluded_not_in_service = 0
    for row in rows:
        if parse_instant(str(row["created_at"]), field="created_at") >= end:
            excluded_not_in_service += 1
            continue
        if not include_excluded_statuses and row["status"] in _EXCLUDED_STATUSES:
            excluded_assets += 1
            continue
        asset_id = int(row["id"])
        entries.append(
            _entry(
                row,
                orders.get(asset_id, []),
                inspections.get(asset_id, {"pass": 0, "fail": 0, "damage_cents": 0}),
                hire.get(asset_id, {"intervals": [], "started": 0, "completed": 0}),
                start,
                end,
            )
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
    band_counts = {band: 0 for band in BANDS}
    for entry in entries:
        band_counts[str(entry["band"])] += 1
    mtbfs = sorted(
        Fraction(int(entry["uptime_seconds"]), int(entry["failure_count"]) * _DAY)
        for entry in entries
        if int(entry["failure_count"]) > 0
    )
    median_mtbf = None
    if mtbfs:
        middle = len(mtbfs) // 2
        median_mtbf = _round2(
            mtbfs[middle] if len(mtbfs) % 2 else (mtbfs[middle - 1] + mtbfs[middle]) / 2
        )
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
    return {
        "starts_at": format_instant(start),
        "ends_at": format_instant(end),
        "window_seconds": int((end - start).total_seconds()),
        "assets": entries[:cap] if cap is not None else entries,
        "totals": totals,
        "by_depot": _rollups(entries, "depot_code", "depot_code"),
        "by_category": _rollups(entries, "category_code", "category_code"),
    }


def reliability_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Fleet reliability over the window, worst availability first."""
    return _report(store, starts_at, ends_at, None, depot_code, category_code, limit, False)


def asset_reliability(
    store: Store, asset_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One asset's entry; retired/lost still answer, unborn refuse."""
    code = require_code(asset_code, field="asset_code")
    report = _report(store, starts_at, ends_at, code, None, None, None, True)
    return _report_asset_entry(
        store,
        report,
        code,
        ("starts_at", "ends_at"),
        missing_message=f"asset {code!r} entered service at or after {report['ends_at']}",
        check_registered=False,
    )


reliability_rows = _projected_rows_fn(
    "a reliability report",
    "rank asset_code depot_code category_code status exposure_days "
    "availability_percent failure_count mtbf_days mttr_days "
    "failure_rate_per_1000_days failures_per_100_hire_days "
    "maintenance_cost_cents trend band",
    ("asset_code", "band"),
)
