"""Category profit trend: monthly profit per category over a window.

Read-only, half-open window ``[starts_at, ends_at)`` split into UTC
calendar months, partly covered ones ``complete: False`` and never
scaled up; silent months are real zeros. Each month is composed from
:func:`kitward.category_profitability.category_profitability_report`
over that month's segment, so a month's profit is exactly that
report's definition for the segment::

    profit = net revenue - maintenance - depreciation - write-offs

Charges belong to the month they were created in and split across a
rental's lines by the house rule (even split, sign-carrying remainder
to the first line by depot then asset code); maintenance is done
orders starting in the month; depreciation is modelled straight-line
replacement wear for the asset's exposure inside the segment, rounded
half-up once per category per month, so monthly depreciation can
differ by a cent from the whole-window figure, which rounds once for
the window. Write-offs name a customer, not a category, so they sit
on the ``unattributed`` row beside no-line rental revenue, shown only
when it holds either in some month. Category is the asset's current
register value; with no register history, a reclassified asset's past
profit follows it. Deposits are custody and payments are cash:
neither is revenue or cost here.

Every registered category appears zero-filled in every month. The
trend line is a least-squares fit of monthly profit, exact fractions
at two decimals; direction compares slope with mean absolute monthly
profit (beyond five percent per month ``improving``/``declining``,
inside ``stable``, fewer than two active months
``insufficient_data``). An active month carries revenue, maintenance,
depreciation or a write-off. Momentum compares the second half of
the months with the first; volatility is the population standard
deviation, its coefficient shown only against a positive mean.
Rows rank by total profit, then net revenue, then code; ``limit``
caps that list only and a category filter keeps the fleet rank.
Exact integer cents throughout; percentages are exact fractions at
two decimals, ``None`` over a non-positive denominator.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from kitward import category_profitability
from kitward.category_profit_trend_reading import DIRECTIONS as _DIRECTIONS
from kitward.category_profit_trend_reading import SUM_KEYS as _SUM_KEYS
from kitward.category_profit_trend_reading import UNATTRIBUTED as _UNATTRIBUTED
from kitward.category_profit_trend_reading import Instant
from kitward.category_profit_trend_reading import band as _band
from kitward.category_profit_trend_reading import blank_month as _blank_month
from kitward.category_profit_trend_reading import change_percent as _change_percent
from kitward.category_profit_trend_reading import checked as _checked
from kitward.category_profit_trend_reading import is_active as _is_active
from kitward.category_profit_trend_reading import moment as _moment
from kitward.category_profit_trend_reading import month_segments as _month_segments
from kitward.category_profit_trend_reading import percent as _percent
from kitward.category_profit_trend_reading import reasons as _reasons
from kitward.category_profit_trend_reading import trend as _trend
from kitward.errors import NotFoundError, ValidationError
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import scoped_report as _scoped_report
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code

__all__ = [
    "Instant",
    "category_profit_trend",
    "category_profit_trend_report",
    "category_profit_trend_rows",
]


def category_profit_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    life_years: int = 10,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly profit trend per category; read-only. Fractional, naive
    or offset-less instants and reversed/empty/over-ten-year windows
    are refused. ``category_code`` lists only that category (unknown
    is ``category_not_found``; ``unattributed`` names the write-off /
    no-line row when it exists) at its fleet rank; totals cover every
    category."""
    life = _checked(life_years, field="life_years", low=1, high=50)
    checked_limit = None if limit is None else _checked(limit, field="limit", low=1, high=1000)
    start, end = _moment(starts_at, field="starts_at"), _moment(ends_at, field="ends_at")
    if end <= start or end - start > timedelta(days=3660):
        raise ValidationError("window must be positive and within ten years", code="bad_window")
    wanted = None if category_code is None else require_code(category_code, field="category_code")
    segments = _month_segments(start, end)

    # One profitability report per month segment; the roster is the
    # union of its rows, so a category registered mid-window and the
    # unattributed row are zero-filled in the months they miss.
    monthly_rows: list[dict[str, dict[str, Any]]] = []
    names: dict[str, str] = {}
    for segment in segments:
        report = category_profitability.category_profitability_report(
            store, segment["_start"], segment["_end"], life_years=life
        )
        rows = {str(row["category_code"]): row for row in report["categories"]}
        monthly_rows.append(rows)
        for code, row in rows.items():
            names.setdefault(code, str(row["name"]))
    registered = {
        str(row["code"]) for row in store.fetch_all("SELECT code FROM categories ORDER BY code", ())
    }
    if wanted is not None and wanted not in registered and wanted not in names:
        raise NotFoundError(f"category {wanted!r} does not exist", code="category_not_found")

    codes = sorted(registered | set(names) - {_UNATTRIBUTED})
    if _UNATTRIBUTED in names:
        codes.append(_UNATTRIBUTED)

    entries: list[dict[str, Any]] = []
    for code in codes:
        months: list[dict[str, Any]] = []
        asset_count = 0
        capital_cents = 0
        for segment, rows in zip(segments, monthly_rows, strict=True):
            month = _blank_month(segment)
            row = rows.get(code)
            if row is not None:
                for key in _SUM_KEYS:
                    month[key] = int(row[key])
                asset_count = int(row["asset_count"])
                capital_cents = int(row["capital_cents"])
            month["margin_percent"] = _percent(
                int(month["profit_cents"]), int(month["net_revenue_cents"])
            )
            month["band"] = _band(int(month["net_revenue_cents"]), int(month["profit_cents"]))
            months.append(month)
        entry: dict[str, Any] = {
            "category_code": code,
            "name": names.get(code, "Unattributed"),
            "asset_count": asset_count,
            "capital_cents": capital_cents,
            "months": months,
            **_month_sums(months, _SUM_KEYS),
        }
        entry["margin_percent"] = _percent(
            int(entry["profit_cents"]), int(entry["net_revenue_cents"])
        )
        entry["band"] = _band(int(entry["net_revenue_cents"]), int(entry["profit_cents"]))
        entries.append(entry)

    fleet_months: list[dict[str, Any]] = []
    for index, segment in enumerate(segments):
        fleet_month = _blank_month(segment)
        for key in _SUM_KEYS:
            fleet_month[key] = sum(int(entry["months"][index][key]) for entry in entries)
        fleet_month["margin_percent"] = _percent(
            int(fleet_month["profit_cents"]), int(fleet_month["net_revenue_cents"])
        )
        fleet_month["band"] = _band(
            int(fleet_month["net_revenue_cents"]), int(fleet_month["profit_cents"])
        )
        fleet_month["active_category_count"] = sum(
            1
            for entry in entries
            if entry["category_code"] != _UNATTRIBUTED and _is_active(entry["months"][index])
        )
        fleet_months.append(fleet_month)

    total_profit = sum(int(entry["profit_cents"]) for entry in entries)
    total_net = sum(int(entry["net_revenue_cents"]) for entry in entries)
    for entry in entries:
        cumulative, previous = 0, None
        for index, month in enumerate(entry["months"]):
            profit = int(month["profit_cents"])
            cumulative += profit
            month["cumulative_profit_cents"] = cumulative
            month["change_cents"] = None if previous is None else profit - previous
            month["change_percent"] = (
                None if previous is None else _change_percent(profit - previous, previous)
            )
            month["share_of_fleet_profit_percent"] = _percent(
                profit, int(fleet_months[index]["profit_cents"])
            )
            previous = profit
        entry.update(_trend(entry["months"]))
        entry["profit_share_percent"] = _percent(int(entry["profit_cents"]), total_profit)
        entry["net_share_percent"] = _percent(int(entry["net_revenue_cents"]), total_net)
        entry["reasons"] = _reasons(entry)

    cumulative, previous = 0, None
    for fleet_month in fleet_months:
        profit = int(fleet_month["profit_cents"])
        cumulative += profit
        fleet_month["cumulative_profit_cents"] = cumulative
        fleet_month["change_cents"] = None if previous is None else profit - previous
        fleet_month["change_percent"] = (
            None if previous is None else _change_percent(profit - previous, previous)
        )
        previous = profit

    ranked = _rank_entries(
        entries,
        key=lambda e: (
            -int(e["profit_cents"]),
            -int(e["net_revenue_cents"]),
            str(e["category_code"]),
        ),
    )
    direction_counts = _direction_counts(entries, _DIRECTIONS)
    totals = {
        "category_count": len(registered),
        "entry_count": len(entries),
        "month_count": len(segments),
        **_month_sums(fleet_months, _SUM_KEYS),
        "margin_percent": _percent(total_profit, total_net),
        "band": _band(total_net, total_profit),
        "capital_cents": sum(int(entry["capital_cents"]) for entry in entries),
        "profitable_category_count": sum(
            1
            for entry in entries
            if entry["category_code"] != _UNATTRIBUTED and int(entry["profit_cents"]) > 0
        ),
        "loss_making_category_count": sum(
            1
            for entry in entries
            if entry["category_code"] != _UNATTRIBUTED and int(entry["profit_cents"]) < 0
        ),
        "unattributed_profit_cents": sum(
            int(entry["profit_cents"])
            for entry in entries
            if entry["category_code"] == _UNATTRIBUTED
        ),
        "direction_counts": direction_counts,
        "top_category": ranked[0]["category_code"] if ranked else None,
    }
    return _scoped_report(
        ranked,
        code_key="category_code",
        wanted=wanted,
        limit=checked_limit,
        window=(format_instant(start), format_instant(end)),
        months=(
            [
                {key: segment[key] for key in ("month", "starts_at", "ends_at", "complete")}
                for segment in segments
            ],
            fleet_months,
        ),
        totals=totals,
        head=dict(life_years=life),
        entries_key="categories",
    )


category_profit_trend = _scoped_single_fn(
    category_profit_trend_report,
    "category",
    "category_code",
    entries_key="categories",
    extra_keys=("life_years",),
)


category_profit_trend_rows = _scoped_rows_fn(
    "category",
    "report did not come from category_profit_trend_report",
    entries_key="categories",
    required_entry_keys=("category_code",),
    required_period_keys=("month", "profit_cents"),
)
