"""Kit late trend: are whole kits coming back late more often?

The asset late trend reads billable lateness per machine, and the
kit booking trend counts how often each kit goes out. This joins
the two per kit: of the rentals returned in each UTC month that
touched a kit, what share came back billably late, and is that
share rising or falling, with late component-days, raw overrun and
money beside the rate. A rental touches a kit when any line names
a component; it is whole when its lines include every component
and partial otherwise, so a kit only ever broken up reads apart
from one hired whole and returned late. Membership is the current
register, so a shared component counts in every kit containing
it: fleet returns are kit-attributed and ``distinct_returns``
counts each rental touching any kit once, beside them.

Two lateness figures stay apart, as in the asset report:
``late_seconds`` is raw overrun past due, floored at zero, summed
per component line the kit holds; ``late_days`` is the billable
figure the return path computes, whole days past due plus the
two-hour grace rounded up, likewise per component line. A return
is ``late`` at one billable day or more, ``within_grace`` after
due but inside grace, ``early`` before due, ``on_time`` at or
before due; the return itself counts once per kit however many
components it held. Expected cents are billable days times the
held lines' snapshotted daily rates; charged cents are the
ledger's ``late`` charges split evenly across lines, remainder on
the first by depot then asset code, the house split rule, and the
kit collects its component shares, so variance (charged less
expected) is reported, never explained away. Rentals still out
past due at the window end are counted per kit beside the trend
-- the live chase list, not history -- and never enter the rate.

Trend reads the monthly late rate in percentage points over
returned months only -- a month with no returns has no rate,
never zero percent -- with an exact least-squares slope against
calendar month index, so gaps count: ``strong_worsening`` at five
points a month, ``worsening`` at one, improvements mirrored,
``stable`` between, under three returned months
``insufficient_data``, never returned ``no_returns``. Halves and
momentum pool late over returns. Every kit appears zero-filled,
empty kits included; ``kit_code`` lists only that kit at its
fleet rank while totals cover every kit. Ten-year cap; ``limit``
caps the ranked list only. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.asset_late_trend import DIRECTIONS, _trend
from kitward.category_demand_trend import (
    _checked_limit,
    _percent,
)
from kitward.kit_late_trend_cohort import blank_month as _blank_month
from kitward.kit_late_trend_cohort import cohort as _cohort
from kitward.kit_late_trend_cohort import still_out as _still_out
from kitward.kit_late_trend_entry import kit_entries as _kit_entries
from kitward.rentals import LATE_GRACE
from kitward.scoped_trend_support import checked_kit_components as _checked_kit_components
from kitward.scoped_trend_support import cohort_fleet_months as _cohort_fleet_months
from kitward.scoped_trend_support import complete_flags as _complete_flags
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import finish_exact as _finish_exact
from kitward.scoped_trend_support import month_head as _month_head
from kitward.scoped_trend_support import month_ints as _month_ints
from kitward.scoped_trend_support import rate_window as _rate_window
from kitward.scoped_trend_support import scoped_rate_single_fn as _rate_single_fn
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import select_entries as _select_entries
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code

Instant = datetime | str

__all__ = [
    "Instant",
    "kit_late_trend",
    "kit_late_trend_report",
    "kit_late_trend_rows",
]


def kit_late_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    kit_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Late trend per kit; read-only, zero-filled, ranked by late."""
    starts, ends, segments, month_index, exposure, labels = _rate_window(starts_at, ends_at)
    cap = _checked_limit(limit)
    wanted = require_code(kit_code, field="kit_code") if kit_code is not None else None
    kits, components, kits_of_asset = _checked_kit_components(store, wanted)
    tallies, distinct, distinct_late = _cohort(
        store, starts, ends, month_index, components, kits_of_asset
    )
    still_out, distinct_out, distinct_out_billable = _still_out(
        store, ends, components, kits_of_asset
    )
    fleet_months = _cohort_fleet_months(
        _blank_month,
        tallies.values(),
        segments,
        union_keys=("customers",),
        max_keys=("max_late_days",),
    )
    fleet_trend = _trend(fleet_months, labels)
    entries = _kit_entries(kits, components, tallies, still_out, labels, int(fleet_trend["late"]))
    fastest, worst = _finish_exact(
        entries, slope_key="_exact_slope", rate_key="_exact_rate", event_key="late"
    )
    direction_counts = _direction_counts(entries, DIRECTIONS)
    shown, _truncated = _select_entries(entries, code_key="kit_code", wanted=wanted, limit=cap)
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "kit_code": wanted,
        "grace_seconds": int(LATE_GRACE.total_seconds()),
        "months": [
            {
                **_month_head(year, month, labels, exposure, pos),
                "returns": int(fleet_months[pos]["returns"]),
                "distinct_returns": distinct[pos],
                "late": int(fleet_months[pos]["late"]),
                "distinct_late": distinct_late[pos],
                "late_rate_percent": _percent(
                    int(fleet_months[pos]["late"]), int(fleet_months[pos]["returns"])
                ),
                **_month_ints(fleet_months[pos], ("late_days", "expected_cents", "charged_cents")),
                "active_kits": sum(1 for e in entries if int(e["months"][pos]["returns"]) > 0),
            }
            for pos, (year, month, _) in enumerate(segments)
        ],
        "kits": shown,
        "totals": {
            "returns": fleet_trend["returns"],
            "distinct_returns": sum(distinct),
            "late": fleet_trend["late"],
            "distinct_late": sum(distinct_late),
            "within_grace": _total(entries, "within_grace"),
            "early": _total(entries, "early"),
            "on_time": _total(entries, "on_time"),
            "late_rate_percent": fleet_trend["late_rate_percent"],
            "late_days": _total(entries, "late_days"),
            "late_seconds": _total(entries, "late_seconds"),
            "expected_cents": _total(entries, "expected_cents"),
            "charged_cents": _total(entries, "charged_cents"),
            "variance_cents": _total(entries, "variance_cents"),
            "still_out_overdue": _total(entries, "still_out_overdue"),
            "distinct_still_out_overdue": distinct_out,
            "still_out_billable": _total(entries, "still_out_billable"),
            "distinct_still_out_billable": distinct_out_billable,
            "months_touched": len(segments),
            "complete_months": sum(_complete_flags(segments)),
            "kits": len(entries),
            "kits_with_late": sum(1 for e in entries if int(e["late"]) > 0),
            "empty_kits": sum(1 for e in entries if e["empty"]),
            "fleet_direction": fleet_trend["direction"],
            "fleet_slope_points_per_month": fleet_trend["slope_points_per_month"],
            "direction_counts": direction_counts,
            "fastest_worsening_kit": str(fastest["kit_code"]) if fastest else None,
            "highest_rate_kit": str(worst["kit_code"]) if worst else None,
        },
    }


kit_late_trend = _rate_single_fn(kit_late_trend_report, {"fleet_late": "late"}, exists=True)


kit_late_trend_rows = _scoped_rows_fn(
    "kit",
    "report is not a kit late trend report",
    (
        "label",
        "customers",
        "returns",
        "whole",
        "partial",
        "late",
        "whole_late",
        "within_grace",
        "early",
        "on_time",
        "late_rate_percent",
        "late_days",
        "late_seconds",
        "max_late_days",
        "expected_cents",
        "charged_cents",
    ),
    entry_fields=("components", "empty", "rank", "kit_code", "direction"),
)
