"""Kit booking trend: are bookings for each kit rising or fading?

Over calendar months, are reservations created for each kit
trending up, holding, or falling away, how many convert, and is
the kit gaining or losing share of kit bookings?

The cohort is reservations **created** in the half-open window,
whatever happened later, so conversion denominators are honest and
re-running later can only move a booking further along. A booking
touches a kit when any line names a component; it is whole-kit when
its lines include every component, partial otherwise. Membership is
the current register, so an asset in two kits counts in both; fleet
bookings are therefore kit-attributed and shares sum to one hundred,
while ``distinct_bookings`` counts each reservation touching any kit
once, beside it. Quoted cents split evenly across a booking's
lines, truncating toward zero with the remainder on the first line
by depot then asset code, and a kit collects its components' shares;
deposits are custody and never appear. Lead time is start less
creation, signed, so a same-day or backdated booking reads honestly.

Trend is read on the monthly **rate** -- bookings per thirty days
of exposure -- so February and partial edge months are not
punished. The slope is an exact least-squares fit; direction
compares it with the exposure-weighted mean rate (``strong_growth``
at five percent of the mean per month, ``growing`` at one percent,
declines mirrored, ``stable`` between; under three months
``insufficient_data``, none ``no_bookings``). Halves, recent
momentum, volatility, peak and trough follow the house trend
reading; a change against a zero rate is ``None``. Window capped
at ten years; ``kit_code`` filters at fleet rank, ``limit`` caps
the ranked list only. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.category_demand_trend import (
    _checked_limit,
    _percent,
    _rounded,
)
from kitward.kit_booking_trend_cohort import STATUSES as _STATUSES
from kitward.kit_booking_trend_cohort import load as _load
from kitward.kit_booking_trend_reading import DIRECTIONS, MONTH_SECONDS
from kitward.kit_booking_trend_reading import reasons as _reasons
from kitward.kit_booking_trend_reading import trend as _trend
from kitward.scoped_trend_support import complete_flags as _complete_flags
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import finish_exact as _finish_exact
from kitward.scoped_trend_support import month_head as _month_head
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import rate_window as _rate_window
from kitward.scoped_trend_support import scoped_rate_single_fn as _rate_single_fn
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import select_entries as _select_entries
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code

Instant = datetime | str
_MONTH_SECONDS = MONTH_SECONDS
_UNRENTABLE = ("retired", "lost")

__all__ = [
    "DIRECTIONS",
    "Instant",
    "kit_booking_trend",
    "kit_booking_trend_report",
    "kit_booking_trend_rows",
]


def kit_booking_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    kit_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Booking trend per kit over a window of calendar months.

    Read-only; every kit zero-filled, ranked by bookings then code.
    ``kit_code`` lists only that kit at its fleet rank; totals and
    fleet months always cover every kit.
    """
    starts, ends, segments, month_index, exposure, labels = _rate_window(starts_at, ends_at)
    cap = _checked_limit(limit)
    wanted = require_code(kit_code, field="kit_code") if kit_code is not None else None
    count = len(segments)

    cohort = _load(store, starts, ends, month_index, count, wanted)
    kits, components = cohort.kits, cohort.components
    tallies, distinct, fleet_counts = cohort.tallies, cohort.distinct, cohort.fleet_counts
    fleet_total = sum(fleet_counts)
    entries: list[dict[str, Any]] = []
    for kit in kits:
        kit_id = int(kit["id"])
        kit_members = components[kit_id]
        series = [tallies[kit_id][pos]["bookings"] for pos in range(count)]
        trend = _trend(series, exposure, fleet_counts, labels)
        month_rows: list[dict[str, Any]] = []
        for pos in range(count):
            tally = tallies[kit_id][pos]
            confirmed_count = tally["confirmed"] + tally["fulfilled"]
            month_rows.append(
                {
                    "label": labels[pos],
                    "bookings": tally["bookings"],
                    "rate_per_month": _rounded(
                        Fraction(tally["bookings"] * _MONTH_SECONDS, exposure[pos]), "0.0001"
                    ),
                    "share_percent": _percent(tally["bookings"], fleet_counts[pos]),
                    "whole_kit_bookings": tally["whole"],
                    "partial_bookings": tally["bookings"] - tally["whole"],
                    **{status: tally[status] for status in _STATUSES},
                    "conversion_percent": _percent(confirmed_count, tally["bookings"]),
                    "cancellation_percent": _percent(tally["cancelled"], tally["bookings"]),
                    "quoted_cents": tally["quoted_cents"],
                    "confirmed_quoted_cents": tally["confirmed_quoted_cents"],
                    "mean_lead_seconds": (
                        _rounded(Fraction(tally["lead_seconds"], tally["bookings"]))
                        if tally["bookings"]
                        else None
                    ),
                }
            )
        totals = {
            key: sum(tallies[kit_id][pos][key] for pos in range(count))
            for key in (
                "whole",
                "quoted_cents",
                "confirmed_quoted_cents",
                "lead_seconds",
                *_STATUSES,
            )
        }
        confirmed_total = totals["confirmed"] + totals["fulfilled"]
        entry: dict[str, Any] = {
            "kit_code": str(kit["code"]),
            "kit_name": str(kit["name"]),
            "component_count": len(kit_members),
            "empty": not kit_members,
            "has_unrentable_component": any(
                str(member["status"]) in _UNRENTABLE for member in kit_members
            ),
            "months_touched": count,
            "share_percent": _percent(trend["bookings"], fleet_total),
            "whole_kit_bookings": totals["whole"],
            "partial_bookings": trend["bookings"] - totals["whole"],
            "whole_share_percent": _percent(totals["whole"], trend["bookings"]),
            **{status: totals[status] for status in _STATUSES},
            "conversion_percent": _percent(confirmed_total, trend["bookings"]),
            "cancellation_percent": _percent(totals["cancelled"], trend["bookings"]),
            "quoted_cents": totals["quoted_cents"],
            "confirmed_quoted_cents": totals["confirmed_quoted_cents"],
            "mean_quoted_cents": (
                _rounded(Fraction(totals["quoted_cents"], trend["bookings"]))
                if trend["bookings"]
                else None
            ),
            "mean_lead_seconds": (
                _rounded(Fraction(totals["lead_seconds"], trend["bookings"]))
                if trend["bookings"]
                else None
            ),
            **trend,
            "months": month_rows,
        }
        entry["reasons"] = _reasons(entry)
        entries.append(entry)
    entries = _rank_entries(
        entries, lambda entry: (-int(entry["bookings"]), str(entry["kit_code"]))
    )
    fastest, steepest = _finish_exact(
        entries,
        slope_key="_exact_slope_share",
        eligible=lambda e: count >= 3,
        drop_keys=("_exact_share_shift",),
    )
    direction_counts = _direction_counts(entries, DIRECTIONS)
    fleet_trend = _trend(fleet_counts, exposure, fleet_counts, labels)
    shown, _truncated = _select_entries(entries, code_key="kit_code", wanted=wanted, limit=cap)
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "months": [
            {
                **_month_head(year, month, labels, exposure, pos),
                "bookings": fleet_counts[pos],
                "distinct_bookings": distinct[pos],
                "rate_per_month": _rounded(
                    Fraction(fleet_counts[pos] * _MONTH_SECONDS, exposure[pos]), "0.0001"
                ),
                "active_kits": sum(1 for e in entries if e["months"][pos]["bookings"] > 0),
            }
            for pos, (year, month, _) in enumerate(segments)
        ],
        "kits": shown,
        "totals": {
            "bookings": fleet_total,
            "distinct_bookings": sum(distinct),
            "months_touched": count,
            "complete_months": sum(_complete_flags(segments)),
            "kits": len(entries),
            "kits_with_bookings": sum(1 for e in entries if int(e["bookings"]) > 0),
            "empty_kits": sum(1 for e in entries if e["empty"]),
            "fleet_direction": fleet_trend["direction"],
            "fleet_slope_rate_per_month": fleet_trend["slope_rate_per_month"],
            "fleet_slope_percent_of_mean": fleet_trend["slope_percent_of_mean"],
            "direction_counts": direction_counts,
            "fastest_growing_kit": str(fastest["kit_code"]) if fastest else None,
            "steepest_declining_kit": str(steepest["kit_code"]) if steepest else None,
        },
    }


kit_booking_trend = _rate_single_fn(
    kit_booking_trend_report,
    {"fleet_bookings": "bookings", "distinct_bookings": "distinct_bookings"},
)


kit_booking_trend_rows = _scoped_rows_fn(
    "kit",
    "report is not a kit booking trend report",
    (
        "label",
        "bookings",
        "rate_per_month",
        "share_percent",
        "whole_kit_bookings",
        "partial_bookings",
        *_STATUSES,
        "conversion_percent",
        "cancellation_percent",
        "quoted_cents",
        "confirmed_quoted_cents",
        "mean_lead_seconds",
    ),
)
