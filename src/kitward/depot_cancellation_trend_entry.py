"""Per-depot entry shaping for the depot cancellation trend report."""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.asset_cancellation_trend import _LOST, _STATUSES, _total, _trend
from kitward.category_demand_trend import _percent, _rounded
from kitward.depot_cancellation_trend_cohort import blank as _blank
from kitward.scoped_trend_support import cancellation_reason_flags as _cancellation_reason_flags
from kitward.scoped_trend_support import month_ints as _month_ints
from kitward.scoped_trend_support import rank_entries as _rank_entries


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside one depot's cancellation figures."""
    direction = str(entry["direction"])
    flags: list[str] = []
    if not entry["active"]:
        flags.append("inactive_depot")
    if direction == "no_bookings":
        flags.append("no_bookings")
        if int(entry["rentable_assets"]) == 0:
            flags.append("no_rentable_assets")
        return flags
    return flags + _cancellation_reason_flags(
        entry, (int(entry["rentable_assets"]) == 0, "no_rentable_assets")
    )


def depot_entries(
    shapes: list[dict[str, Any]],
    cohort: dict[str, list[dict[str, Any]]],
    labels: list[str],
    fleet_lost: int,
) -> list[dict[str, Any]]:
    """One shaped entry per depot shape, sorted by lost, rank assigned."""
    entries: list[dict[str, Any]] = []
    for shape in shapes:
        code = str(shape["depot_code"])
        months = cohort.get(code, [_blank() for _ in labels])
        trend = _trend(months, labels)
        released, known = _total(months, "released_seconds"), _total(months, "notice_known")
        entry: dict[str, Any] = {**shape, "months_touched": len(labels)}
        entry.update({status: _total(months, status) for status in _STATUSES})
        entry.update(
            share_of_lost_percent=_percent(trend["lost"], fleet_lost),
            released_seconds=released,
            released_days=_rounded(Fraction(released, 86400), "0.0001"),
            quoted_lost_cents=_total(months, "quoted_lost_cents"),
            notice_known=known,
            short_notice=_total(months, "short_notice"),
            unknown_notice=_total(months, "unknown_notice"),
            average_notice_days=(
                _rounded(Fraction(_total(months, "notice_seconds"), known * 86400), "0.0001")
                if known
                else None
            ),
            customers=len(set().union(*(month["customers"] for month in months))),
            assets=len(set().union(*(month["assets"] for month in months))),
            lines=_total(months, "lines"),
            **trend,
        )
        entry["months"] = [
            {
                "label": labels[pos],
                "bookings": int(months[pos]["bookings"]),
                **_month_ints(months[pos], _STATUSES),
                "lost": sum(int(months[pos][s]) for s in _LOST),
                "cancellation_rate_percent": _percent(
                    sum(int(months[pos][s]) for s in _LOST), int(months[pos]["bookings"])
                ),
                "released_days": _rounded(
                    Fraction(int(months[pos]["released_seconds"]), 86400), "0.0001"
                ),
                **_month_ints(months[pos], ("quoted_lost_cents", "short_notice", "unknown_notice")),
                "customers": len(months[pos]["customers"]),
                "assets": len(months[pos]["assets"]),
                "lines": int(months[pos]["lines"]),
            }
            for pos in range(len(labels))
        ]
        entry["reasons"] = reasons(entry)
        entries.append(entry)
    return _rank_entries(
        entries, lambda entry: (-int(entry["lost"]), -int(entry["bookings"]), entry["depot_code"])
    )
