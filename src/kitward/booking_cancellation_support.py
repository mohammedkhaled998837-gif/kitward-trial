"""Support layer for booking cancellation analytics.

Window/filter validation, exact half-up ratios, notice statistics,
entry summarising/grouping and public entry shaping live here; the
report module keeps cohort filtering and report assembly.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.booking_cancellation_cohort import DAY as _DAY
from kitward.timeparse import format_instant
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import guarded_moment
from kitward.trend_support import percent as percent
from kitward.trend_support import ratio as ratio

Instant = datetime | str

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


moment = guarded_moment


def stats(values: list[int]) -> dict[str, Any]:
    if not values:
        keys = ["min_seconds", "max_seconds", "mean_seconds", "mean_days"]
        keys += ["median_seconds", "p90_seconds"]
        return dict.fromkeys(keys, None) | {"count": 0, "total_seconds": 0}
    ordered, count, total = sorted(values), len(values), sum(values)
    middle = count // 2
    median = (
        float(ordered[middle])
        if count % 2
        else float(Fraction(ordered[middle - 1] + ordered[middle], 2))
    )
    rank = -(-9 * count // 10)  # nearest-rank ceil(0.9 * count)
    result: dict[str, Any] = dict(count=count, total_seconds=total, min_seconds=ordered[0])
    result.update(max_seconds=ordered[-1], mean_seconds=ratio(total, count))
    result.update(mean_days=ratio(total, count * _DAY), median_seconds=median)
    result["p90_seconds"] = ordered[rank - 1]
    return result


def summarise(entries: list[dict[str, Any]]) -> dict[str, Any]:
    cancelled = [entry for entry in entries if entry["cancelled"]]
    quoted = sum(entry["quoted_cents"] for entry in entries)
    cancelled_quoted = sum(entry["quoted_cents"] for entry in cancelled)
    released = sum(entry["released_asset_seconds"] for entry in cancelled)
    notices = [x["notice_seconds"] for x in cancelled if x["notice_seconds"] is not None]
    result: dict[str, Any] = dict(reservation_count=len(entries), cancelled_count=len(cancelled))
    result.update(cancellation_rate_percent=percent(len(cancelled), len(entries)))
    result.update(quoted_cents=quoted, cancelled_quoted_cents=cancelled_quoted)
    result.update(cancelled_quoted_share_percent=percent(cancelled_quoted, quoted))
    result.update(cancelled_deposit_cents=sum(x["deposit_cents"] for x in cancelled))
    result.update(cancelled_asset_line_count=sum(x["asset_count"] for x in cancelled))
    result.update(released_asset_seconds=released, released_asset_days=ratio(released, _DAY))
    result["cancelled_quoted_per_released_asset_day_cents"] = ratio(
        cancelled_quoted * _DAY, released
    )
    result.update(notice=stats(notices))
    return result


def count(entries: list[dict[str, Any]], key: str, value: Any) -> int:
    return sum(1 for entry in entries if entry[key] == value)


def values(entries: list[dict[str, Any]], key: str) -> list[int]:
    return [entry[key] for entry in entries if entry[key] is not None]


def cancelled_slice(
    label_key: str, label: str, members: list[dict[str, Any]], total: int
) -> dict[str, Any]:
    result: dict[str, Any] = {label_key: label, "cancelled_count": len(members)}
    result.update(share_percent=percent(len(members), total))
    result.update(cancelled_quoted_cents=sum(x["quoted_cents"] for x in members))
    result.update(released_asset_seconds=sum(x["released_asset_seconds"] for x in members))
    return result


def grouped(entries: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        name = entry[key] if entry[key] is not None else "unattributed"
        groups.setdefault(str(name), []).append(entry)
    return [{key: name, **summarise(groups[name])} for name in sorted(groups)]


def public(entry: dict[str, Any]) -> dict[str, Any]:
    keys = ["reservation_id", "customer_code", "status", "lead_seconds", "hire_seconds"]
    keys += ["asset_codes", "depot_code", "category_code", "quoted_cents", "deposit_cents"]
    keys += ["released_asset_seconds", "cancelled_from", "notice_seconds", "notice_bucket"]
    keys += ["age_at_cancellation_seconds", "confirmed_age_at_cancellation_seconds"]
    result = {key: entry[key] for key in keys}
    for key in ["created_at", "starts_at", "ends_at", "cancelled_at", "confirmed_at"]:
        result[key] = format_instant(entry[key]) if entry[key] else None
    return result
