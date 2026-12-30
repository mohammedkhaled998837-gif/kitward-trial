"""Asset late trend: is each machine coming back late more often?

The late-return report reads one returned cohort in aggregate, ranked
by customer. This joins it per machine over calendar months: of the
rentals returned in each UTC month, what share came back billably
late for each asset, and is that share rising or falling, with late
days, raw overrun and money beside the rate. The cohort is rentals
whose ``returned_at`` falls in the half-open window, whenever they
were checked out or due; every reservation line counts once for its
asset, so a two-asset hire is one return for each machine. Two
lateness figures stay apart, as in the aggregate report:
``late_seconds`` is the raw overrun past due, floored at zero;
``late_days`` is the billable figure the return path computes, whole
days past due plus the two-hour grace, rounded up. A return is
``late`` at one billable day or more, ``within_grace`` after due but
inside grace, ``early`` before due, ``on_time`` at or before due.
Expected cents are billable days times the line's snapshotted daily
rate; charged cents are the ledger's ``late`` charges split evenly
across lines, remainder on the first by asset code, the house split
rule, so variance (charged less expected) is reported, never
explained away. Rentals still out past due at the window end are
counted per asset beside the trend -- the live chase list, not
history -- and never enter the rate. Trend reads the monthly late
rate in percentage points over returned months only -- a month with
no returns has no rate, never zero percent -- with an exact
least-squares slope against calendar month index, so gaps count:
``strong_worsening`` at five points a month, ``worsening`` at one,
improvements mirrored, ``stable`` between, under three returned
months ``insufficient_data``, never returned ``no_returns``. Halves
and momentum pool late over returns. Every asset appears
zero-filled, retired and lost included; depot/category are current
register values and the filters narrow the fleet itself. Ten-year
cap; ``limit`` caps the ranked list only. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.asset_late_trend_cohort import blank_month as _blank_month
from kitward.asset_late_trend_cohort import cohort as _cohort
from kitward.asset_late_trend_cohort import still_out as _still_out
from kitward.asset_late_trend_reading import DIRECTIONS
from kitward.asset_late_trend_reading import reasons as _reasons
from kitward.asset_late_trend_reading import trend as _trend
from kitward.category_demand_trend import (
    _moment,
    _month_segments,
    _percent,
)
from kitward.rentals import LATE_GRACE
from kitward.store import Store
from kitward.timeparse import require_window
from kitward.trend_support import finish_rate_report as _finish
from kitward.trend_support import month_customers as _month_customers
from kitward.trend_support import month_ints as _month_ints
from kitward.trend_support import month_max as _month_max
from kitward.trend_support import month_sums as _month_sums
from kitward.trend_support import per_count as _per_count
from kitward.trend_support import rate_asset_single_fn as _single_fn
from kitward.trend_support import rate_entries as _rate_entries
from kitward.trend_support import rate_extremes as _extremes
from kitward.trend_support import rate_flat_rows_fn as _flat_rows_fn
from kitward.trend_support import rate_month_head as _month_head
from kitward.trend_support import rate_scaffold_fn as _scaffold_fn
from kitward.trend_support import rate_totals_tail as _totals_tail

Instant = datetime | str

__all__ = [
    "DIRECTIONS",
    "Instant",
    "_blank_month",
    "_trend",
    "asset_late_trend",
    "asset_late_trend_report",
    "asset_late_trend_rows",
]


_scaffold = _scaffold_fn(
    lambda store, s: _cohort(store, s.starts, s.ends, s.month_index),
    _blank_month,
    _trend,
    moment_fn=_moment,
    require_window_fn=require_window,
    month_segments_fn=_month_segments,
    extra_fn=lambda store, s: _still_out(store, s.ends),
    max_key="max_late_days",
)


def asset_late_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Late trend per asset; read-only, zero-filled, ranked by late."""
    scope, assets, cohort, fleet_months, fleet_trend, still_out = _scaffold(
        store, starts_at, ends_at, depot_code, category_code, limit
    )
    segments, labels = scope.segments, scope.labels

    def build(asset: dict[str, Any], code: str, months: list[dict[str, Any]]) -> dict[str, Any]:
        trend = _trend(months, labels)
        late = int(trend["late"])
        expected = _total(months, "expected_cents")
        charged = _total(months, "charged_cents")
        entry: dict[str, Any] = {**asset, "months_touched": len(segments)}
        entry.update(
            within_grace=_total(months, "within_grace"),
            early=_total(months, "early"),
            on_time=_total(months, "on_time"),
            share_of_late_percent=_percent(late, int(fleet_trend["late"])),
            late_days=_total(months, "late_days"),
            late_seconds=_total(months, "late_seconds"),
            average_late_days=_per_count(_total(months, "late_days"), late),
            max_late_days=_month_max(months, "max_late_days"),
            expected_cents=expected,
            charged_cents=charged,
            variance_cents=charged - expected,
            customers=_month_customers(months),
            **still_out.get(
                code,
                {"still_out_overdue": 0, "still_out_billable": 0, "still_out_max_days": 0},
            ),
            **trend,
        )
        entry["months"] = [
            {
                "label": labels[pos],
                **_month_ints(months[pos], "returns late within_grace early on_time"),
                "late_rate_percent": _percent(
                    int(months[pos]["late"]), int(months[pos]["returns"])
                ),
                **_month_ints(
                    months[pos],
                    "late_days late_seconds max_late_days expected_cents charged_cents",
                ),
                "customers": len(months[pos]["customers"]),
            }
            for pos in range(len(segments))
        ]
        return entry

    entries = _rate_entries(
        assets,
        cohort,
        segments,
        _blank_month,
        build,
        _reasons,
        lambda entry: (-int(entry["late"]), -int(entry["late_days"]), entry["asset_code"]),
    )
    extremes = _extremes(entries, DIRECTIONS, "late")
    months = [
        {
            **_month_head(scope, pos),
            **_month_ints(fleet_months[pos], "returns late"),
            "late_rate_percent": _percent(
                int(fleet_months[pos]["late"]), int(fleet_months[pos]["returns"])
            ),
            **_month_ints(fleet_months[pos], "late_days expected_cents charged_cents"),
        }
        for pos in range(len(segments))
    ]
    return _finish(
        scope,
        months,
        entries,
        {
            "returns": fleet_trend["returns"],
            "late": fleet_trend["late"],
            **_month_sums(entries, ("within_grace", "early", "on_time")),
            "late_rate_percent": fleet_trend["late_rate_percent"],
            **_month_sums(
                entries,
                (
                    "late_days",
                    "late_seconds",
                    "expected_cents",
                    "charged_cents",
                    "variance_cents",
                    "still_out_overdue",
                    "still_out_billable",
                ),
            ),
            **_totals_tail(
                scope,
                assets,
                entries,
                fleet_trend,
                extremes,
                "late",
                "assets_with_late",
            ),
        },
        grace_seconds=int(LATE_GRACE.total_seconds()),
    )


asset_late_trend = _single_fn(asset_late_trend_report, "fleet_late", "late")


asset_late_trend_rows = _flat_rows_fn(
    "late",
    "returns late within_grace early on_time late_rate_percent late_days "
    "late_seconds max_late_days expected_cents charged_cents",
)
