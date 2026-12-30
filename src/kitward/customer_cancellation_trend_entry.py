"""Customer cancellation trend entries: one shaped row per customer.

The report module validates the window and filters, loads the
created-in-window cohort, and aggregates the fleet; this layer turns
that cohort into per-customer monthly series and shapes each
customer's ranked entry -- share of fleet cancellations, quoted and
cancelled-quoted value, released asset time, notice figures, the
trend reading spread in, per-month rows, and deterministic reasons.
Ranking is by cancellations, then exact cancellation rate, then
cancelled quoted value, then code. Exact slope/share-shift figures
ride along under private keys for the report's fastest-worsening and
most-improving picks, and are stripped before the report returns.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from kitward.category_demand_trend_reading import percent as _percent
from kitward.category_demand_trend_reading import rounded as _rounded
from kitward.customer_cancellation_trend_reading import reasons as _reasons
from kitward.customer_cancellation_trend_reading import trend as _trend
from kitward.scoped_trend_support import blank_series_fn

DAY_SECONDS = 86400

SERIES_KEYS = (
    "bookings",
    "cancelled",
    "quoted",
    "cancelled_quoted",
    "released",
    "short_notice",
    "unknown_notice",
    "notice_seconds",
    "known_notice",
)


blank = blank_series_fn(SERIES_KEYS)


def accumulate(
    entries: list[dict[str, Any]],
    month_index: dict[tuple[int, int], int],
    count: int,
) -> dict[str, dict[str, list[int]]]:
    """Created cohort into per-customer monthly series."""
    by_customer: dict[str, dict[str, list[int]]] = {}
    for booking in entries:
        created = booking["created_at"]
        pos = month_index[(created.year, created.month)]
        series = by_customer.setdefault(str(booking["customer_code"]), blank(count))
        series["bookings"][pos] += 1
        series["quoted"][pos] += int(booking["quoted_cents"])
        if booking["cancelled"]:
            series["cancelled"][pos] += 1
            series["cancelled_quoted"][pos] += int(booking["quoted_cents"])
            series["released"][pos] += int(booking["released_asset_seconds"])
            if booking["notice_seconds"] is None:
                series["unknown_notice"][pos] += 1
            else:
                series["known_notice"][pos] += 1
                series["notice_seconds"][pos] += int(booking["notice_seconds"])
                if int(booking["notice_seconds"]) < DAY_SECONDS:
                    series["short_notice"][pos] += 1
    return by_customer


def customer_entry(
    code: str,
    blocked: bool,
    series: dict[str, list[int]],
    fleet_cancelled: list[int],
    labels: list[str],
    fleet_total_cancelled: int,
) -> dict[str, Any]:
    """One customer's shaped entry, trend reading and reasons in."""
    count = len(labels)
    trend = _trend(series["bookings"], series["cancelled"], fleet_cancelled, labels)
    quoted = sum(series["quoted"])
    cancelled_quoted = sum(series["cancelled_quoted"])
    released = sum(series["released"])
    known = sum(series["known_notice"])
    entry: dict[str, Any] = dict(
        customer_code=code,
        blocked=blocked,
        months_touched=count,
        share_percent=_percent(trend["cancelled"], fleet_total_cancelled),
        quoted_cents=quoted,
        cancelled_quoted_cents=cancelled_quoted,
        cancelled_quoted_share_percent=_percent(cancelled_quoted, quoted),
        released_asset_seconds=released,
        released_asset_days=_rounded(Fraction(released, DAY_SECONDS)),
        short_notice_count=sum(series["short_notice"]),
        unknown_notice_count=sum(series["unknown_notice"]),
        mean_notice_days=(
            _rounded(Fraction(sum(series["notice_seconds"]), known * DAY_SECONDS))
            if known
            else None
        ),
        **trend,
        months=[
            dict(
                label=labels[pos],
                bookings=series["bookings"][pos],
                cancelled=series["cancelled"][pos],
                kept=series["bookings"][pos] - series["cancelled"][pos],
                cancellation_rate_percent=_percent(
                    series["cancelled"][pos], series["bookings"][pos]
                ),
                share_percent=_percent(series["cancelled"][pos], fleet_cancelled[pos]),
                quoted_cents=series["quoted"][pos],
                cancelled_quoted_cents=series["cancelled_quoted"][pos],
                released_asset_seconds=series["released"][pos],
                short_notice_count=series["short_notice"][pos],
                unknown_notice_count=series["unknown_notice"][pos],
            )
            for pos in range(count)
        ],
    )
    entry["reasons"] = _reasons(entry)
    return entry


def rank_key(entry: dict[str, Any]) -> tuple[int, Fraction, int, str]:
    rate = (
        Fraction(int(entry["cancelled"]), int(entry["bookings"]))
        if int(entry["bookings"])
        else Fraction(-1)
    )
    return (
        -int(entry["cancelled"]),
        -rate,
        -int(entry["cancelled_quoted_cents"]),
        str(entry["customer_code"]),
    )
