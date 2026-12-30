"""Fleet valuation over time, sampled from the depreciation model.

Read-only. Each sample point is exactly
:func:`kitward.depreciation.fleet_valuation` at that instant under one
method/life/salvage policy, so a series point can never disagree with
the fleet valuation report for the same instant. The model limits of
that module apply unchanged: cost basis is ``replacement_cents``,
in-service is ``created_at``, only completed monthly periods count,
and editing the register restates history rather than recording it.

Sampling: points start at ``starts``, advance by ``step_days``, and
the final point is always ``ends`` itself, appended even when the
step does not land on it, so the delta summary covers the whole
window asked for. Assets entering service between points join the
fleet at the first point on or after their in-service instant; that
is why book value can rise over a window even though every asset in
it is depreciating. The summary keeps the identity exact:
``book_delta == cost_delta - accumulated_delta``, where the cost
delta is the replacement cost of assets that joined (or, if the
register was edited between calls, whatever restated it).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from kitward import depreciation
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import aware_instant, format_instant, require_window
from kitward.validation import require_int

Instant = datetime | str

MAX_STEP_DAYS = 3650
MAX_POINTS = 1000


def _instant(value: Instant, *, field: str) -> datetime:
    """Normalise an aware datetime or ISO text to a whole-second UTC instant.

    Stored instants are whole seconds; truncating a sample point
    would silently value the fleet at a different instant.
    """
    return aware_instant(value, field=field, fractional="whole_datetime")


def _sample_points(start: datetime, end: datetime, step_days: int) -> list[datetime]:
    points = [start]
    cursor = start
    while cursor + timedelta(days=step_days) < end:
        cursor = cursor + timedelta(days=step_days)
        points.append(cursor)
        if len(points) > MAX_POINTS:
            raise ValidationError(
                f"series would exceed {MAX_POINTS} points; widen step_days",
                code="bad_window",
            )
    points.append(end)
    return points


def valuation_series(
    store: Store,
    method: str,
    life_years: int,
    salvage_percent: int,
    starts: Instant,
    ends: Instant,
    step_days: int,
) -> dict[str, Any]:
    """Fleet book value sampled from ``starts`` to ``ends``.

    Each point carries the fleet totals at that instant plus deltas
    against the previous point (``None`` on the first). The summary
    compares the first and last points: book/cost/accumulated deltas
    (exact cents, identity above), percentage book change (``None``
    when the opening book value is zero, rather than a fabricated
    figure), and the lowest/highest book value sampled with the first
    instant each was seen.
    """
    step = require_int(step_days, field="step_days", minimum=1, maximum=MAX_STEP_DAYS)
    start = _instant(starts, field="starts")
    end = _instant(ends, field="ends")
    require_window(start, end, field="valuation window")
    moments = _sample_points(start, end, step)

    points: list[dict[str, Any]] = []
    previous: dict[str, Any] | None = None
    for moment in moments:
        # fleet_valuation validates the policy terms on every call;
        # the first point therefore refuses bad terms before any
        # sampling work is reported.
        totals = depreciation.fleet_valuation(
            store, method, life_years, salvage_percent, as_of=moment
        )["totals"]
        point = {
            "as_of": format_instant(moment),
            "asset_count": totals["asset_count"],
            "cost_cents": totals["cost_cents"],
            "salvage_cents": totals["salvage_cents"],
            "accumulated_cents": totals["accumulated_cents"],
            "book_value_cents": totals["book_value_cents"],
            "fully_depreciated_count": totals["fully_depreciated_count"],
            "excluded_not_in_service": totals["excluded_not_in_service"],
            "delta_asset_count": (
                None if previous is None else totals["asset_count"] - previous["asset_count"]
            ),
            "delta_cost_cents": (
                None if previous is None else totals["cost_cents"] - previous["cost_cents"]
            ),
            "delta_accumulated_cents": (
                None
                if previous is None
                else totals["accumulated_cents"] - previous["accumulated_cents"]
            ),
            "delta_book_value_cents": (
                None
                if previous is None
                else totals["book_value_cents"] - previous["book_value_cents"]
            ),
        }
        points.append(point)
        previous = point

    first, last = points[0], points[-1]
    book_delta = last["book_value_cents"] - first["book_value_cents"]
    if first["book_value_cents"]:
        percent = float(
            (Decimal(book_delta) * 100 / Decimal(first["book_value_cents"])).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        )
    else:
        percent = None
    lowest = min(points, key=lambda point: point["book_value_cents"])
    highest = max(points, key=lambda point: point["book_value_cents"])
    return {
        "method": method,
        "life_years": life_years,
        "salvage_percent": salvage_percent,
        "starts_at": format_instant(start),
        "ends_at": format_instant(end),
        "step_days": step,
        "points": points,
        "summary": {
            "point_count": len(points),
            "opening_book_value_cents": first["book_value_cents"],
            "closing_book_value_cents": last["book_value_cents"],
            "book_delta_cents": book_delta,
            "book_change_percent": percent,
            "cost_delta_cents": last["cost_cents"] - first["cost_cents"],
            "accumulated_delta_cents": last["accumulated_cents"] - first["accumulated_cents"],
            "asset_count_delta": last["asset_count"] - first["asset_count"],
            "lowest_book_value_cents": lowest["book_value_cents"],
            "lowest_at": lowest["as_of"],
            "highest_book_value_cents": highest["book_value_cents"],
            "highest_at": highest["as_of"],
        },
    }
