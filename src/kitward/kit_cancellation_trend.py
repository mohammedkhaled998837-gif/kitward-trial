"""Kit cancellation trend: are whole kits losing more of their bookings?

The kit booking trend counts how often each kit is booked, and the
asset cancellation trend reads the lost share per machine. This joins
the two per kit: over calendar months, what share of each kit's
bookings -- counted in the UTC month the reservation was created,
whenever the hire falls -- ended cancelled or expired, and is that
share rising or falling, with released component time and quoted
value beside the rate. A booking touches a kit when any line names a
component; it is whole when its lines include every component and
partial otherwise, so a kit that is only ever broken up reads apart
from one hired whole and then lost. Membership is the current
register, so a shared component counts in every kit containing it:
fleet bookings are kit-attributed and ``distinct_bookings`` counts
each reservation touching any kit once, beside them. Lost quoted
cents split evenly across lines, remainder on the first by depot
then asset code, the house split rule, and the kit collects its
component shares. Released seconds are the full hire length per
component line the kit holds in a lost booking.

Notice comes from the earliest ``reservation.cancelled`` audit row,
counted once per kit the booking touches: hire start less that
instant, negative after the start; no audit row is
``unknown_notice``, never an invented instant, and expired bookings
are not judged for notice. Short notice is under forty-eight hours.
Trend reads the monthly rate in percentage points over booked months
only -- a month with no bookings has no rate, never zero percent --
with an exact least-squares slope against calendar month index, so
gaps count: ``strong_worsening`` at five points a month,
``worsening`` at one, improvements mirrored, ``stable`` between,
under three booked months ``insufficient_data``, never booked
``no_bookings``. Halves and momentum pool lost over bookings. Every
kit appears zero-filled, empty kits included; ``kit_code`` lists
only that kit at its fleet rank while totals cover every kit.
Ten-year cap; ``limit`` caps the ranked list only. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_cancellation_trend import _LOST, DIRECTIONS, _total, _trend
from kitward.category_demand_trend import (
    _checked_limit,
    _percent,
)
from kitward.kit_cancellation_trend_cohort import blank_month as _blank_month
from kitward.kit_cancellation_trend_cohort import cohort as _cohort
from kitward.kit_cancellation_trend_entry import kit_entries as _kit_entries
from kitward.scoped_trend_support import checked_kit_components as _checked_kit_components
from kitward.scoped_trend_support import cohort_fleet_months as _cohort_fleet_months
from kitward.scoped_trend_support import complete_flags as _complete_flags
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import finish_exact as _finish_exact
from kitward.scoped_trend_support import month_head as _month_head
from kitward.scoped_trend_support import month_ints as _month_ints
from kitward.scoped_trend_support import rank_entries as _rank_entries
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
    "kit_cancellation_trend",
    "kit_cancellation_trend_report",
    "kit_cancellation_trend_rows",
]


def kit_cancellation_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    kit_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Cancellation trend per kit; read-only, zero-filled, ranked by lost."""
    starts, ends, segments, month_index, exposure, labels = _rate_window(starts_at, ends_at)
    cap = _checked_limit(limit)
    wanted = require_code(kit_code, field="kit_code") if kit_code is not None else None
    kits, components, kits_of_asset = _checked_kit_components(store, wanted)
    tallies, distinct, distinct_lost = _cohort(
        store, starts, ends, month_index, components, kits_of_asset
    )
    fleet_months = _cohort_fleet_months(
        _blank_month, tallies.values(), segments, union_keys=("customers",)
    )
    fleet_trend = _trend(fleet_months, labels)
    entries = _kit_entries(kits, components, tallies, labels, int(fleet_trend["lost"]))
    entries = _rank_entries(
        entries, lambda entry: (-int(entry["lost"]), -int(entry["bookings"]), entry["kit_code"])
    )
    fastest, worst = _finish_exact(
        entries, slope_key="_exact_slope", rate_key="_exact_rate", event_key="lost"
    )
    direction_counts = _direction_counts(entries, DIRECTIONS)
    shown, _truncated = _select_entries(entries, code_key="kit_code", wanted=wanted, limit=cap)
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "kit_code": wanted,
        "months": [
            {
                **_month_head(year, month, labels, exposure, pos),
                "bookings": int(fleet_months[pos]["bookings"]),
                "distinct_bookings": distinct[pos],
                "lost": sum(int(fleet_months[pos][s]) for s in _LOST),
                "distinct_lost": distinct_lost[pos],
                "cancellation_rate_percent": _percent(
                    sum(int(fleet_months[pos][s]) for s in _LOST),
                    int(fleet_months[pos]["bookings"]),
                ),
                **_month_ints(fleet_months[pos], ("released_seconds", "quoted_lost_cents")),
                "active_kits": sum(1 for e in entries if int(e["months"][pos]["bookings"]) > 0),
            }
            for pos, (year, month, _) in enumerate(segments)
        ],
        "kits": shown,
        "totals": {
            "bookings": fleet_trend["bookings"],
            "distinct_bookings": sum(distinct),
            "lost": fleet_trend["lost"],
            "distinct_lost": sum(distinct_lost),
            "cancelled": _total(entries, "cancelled"),
            "expired": _total(entries, "expired"),
            "cancellation_rate_percent": fleet_trend["cancellation_rate_percent"],
            "released_seconds": _total(entries, "released_seconds"),
            "quoted_lost_cents": _total(entries, "quoted_lost_cents"),
            "unknown_notice": _total(entries, "unknown_notice"),
            "months_touched": len(segments),
            "complete_months": sum(_complete_flags(segments)),
            "kits": len(entries),
            "kits_with_cancellations": sum(1 for e in entries if int(e["lost"]) > 0),
            "empty_kits": sum(1 for e in entries if e["empty"]),
            "fleet_direction": fleet_trend["direction"],
            "fleet_slope_points_per_month": fleet_trend["slope_points_per_month"],
            "direction_counts": direction_counts,
            "fastest_worsening_kit": str(fastest["kit_code"]) if fastest else None,
            "highest_rate_kit": str(worst["kit_code"]) if worst else None,
        },
    }


kit_cancellation_trend = _rate_single_fn(
    kit_cancellation_trend_report, {"fleet_lost": "lost"}, exists=True
)


kit_cancellation_trend_rows = _scoped_rows_fn(
    "kit",
    "report is not a kit cancellation trend report",
    (
        "label",
        "customers",
        "bookings",
        "cancelled",
        "expired",
        "lost",
        "cancellation_rate_percent",
        "whole",
        "partial",
        "released_days",
        "quoted_lost_cents",
        "short_notice",
        "unknown_notice",
    ),
    entry_fields=("components", "empty", "rank", "kit_code", "direction"),
)
