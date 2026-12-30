"""Per-kit entry shaping for the kit cancellation trend.

One shaped entry per registered kit -- status totals, whole/partial
split, share of fleet lost, released component time, notice figures,
distinct customers, trend fit spread in, per-month rows and
deterministic reasons beside -- zero-filled, empty kits included,
unranked; the report module sorts and ranks. Read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.asset_cancellation_trend import _LOST, _STATUSES, _total, _trend
from kitward.category_demand_trend import _percent, _rounded
from kitward.scoped_trend_support import cancellation_reason_flags as _cancellation_reason_flags
from kitward.scoped_trend_support import kit_entry_head as _kit_entry_head
from kitward.scoped_trend_support import month_ints as _month_ints


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside one kit's cancellation figures."""
    flags = _cancellation_reason_flags(entry, (int(entry["whole_bookings"]) == 0, "never_whole"))
    if entry["empty"]:
        flags.append("empty")
    if int(entry["unrentable_components"]) > 0:
        flags.append("unrentable_component")
    return flags


def kit_entries(
    kits: list[dict[str, Any]],
    components: dict[int, list[dict[str, Any]]],
    tallies: dict[int, list[dict[str, Any]]],
    labels: list[str],
    fleet_lost: int,
) -> list[dict[str, Any]]:
    """One shaped entry per registered kit, zero-filled and unranked."""
    entries: list[dict[str, Any]] = []
    for kit in kits:
        kit_id = int(kit["id"])
        members = components[kit_id]
        months = tallies[kit_id]
        trend = _trend(months, labels)
        released, known = _total(months, "released_seconds"), _total(months, "notice_known")
        whole = _total(months, "whole")
        entry: dict[str, Any] = {
            **_kit_entry_head(kit, members),
            "months_touched": len(labels),
        }
        entry.update({status: _total(months, status) for status in _STATUSES})
        entry.update(
            whole_bookings=whole,
            partial_bookings=int(trend["bookings"]) - whole,
            whole_lost=_total(months, "whole_lost"),
            partial_lost=int(trend["lost"]) - _total(months, "whole_lost"),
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
                "whole": int(months[pos]["whole"]),
                "partial": int(months[pos]["bookings"]) - int(months[pos]["whole"]),
                "released_days": _rounded(
                    Fraction(int(months[pos]["released_seconds"]), 86400), "0.0001"
                ),
                **_month_ints(months[pos], ("quoted_lost_cents", "short_notice", "unknown_notice")),
                "customers": len(months[pos]["customers"]),
            }
            for pos in range(len(labels))
        ]
        entry["reasons"] = reasons(entry)
        entries.append(entry)
    return entries
