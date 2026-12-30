"""Category profitability: revenue against maintenance and capital wear.

Read-only. The window is half-open ``[starts_at, ends_at)`` and a
charge belongs to the window in which it was created. Revenue is
composed from :func:`kitward.revenue_by_category.revenue_breakdown`,
so gross, credits and net per category reconcile cent-for-cent with
that report, including its split rule for multi-category rentals
(even split across reservation lines, sign-carrying remainder to the
first line by depot then asset code) and its ``unattributed`` row
for rentals with no lines.

Profit is exact integer cents::

    profit = net revenue - maintenance - depreciation - write-offs

Maintenance is done orders starting in the window, attributed to the
asset's category, matching the profit waterfall's recognition.
Depreciation is modelled, not booked: each rentable asset's
replacement value straight-line over ``life_years`` 365-day years
for its exposure inside the window (from the later of in-service
and the window start), exact rational arithmetic rounded half-up
once per category. Salvage is zero, as in rental profitability.
Write-offs name a customer, not a category, so they sit on the
``unattributed`` row; category rows plus unattributed therefore
reconcile to the fleet total, and fleet profit equals the profit
waterfall's operating profit less depreciation. Deposits are
custody and procurement is capital: neither is revenue or cost here.

Capital is the replacement value of rentable assets (available or
maintenance) registered before the window ends; retired and lost
assets are excluded from capital, exposure and depreciation and
counted beside the totals, as are assets registered after the
window. Time-weighted capital weights each asset by its exposure
share of the window, and the annualised return on capital is
window profit annualised over that weighted capital, so a category
that only held its fleet for half the window is not judged as if it
held it throughout. Booked time is confirmed/fulfilled reservation
lines clipped to the window and merged per asset; utilisation is
booked over exposure. Category is the register's current value:
the schema keeps no category history, so reclassifying an asset
moves its past revenue and costs in this report.

Every registered category appears zero-filled. Rows rank by profit
descending, then net revenue descending, then code; ``limit`` caps
the ranked list only, never the totals. Percentages are exact
fractions at two decimals, half away from zero, and ``None`` over a
non-positive denominator rather than an invented zero.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward import revenue_by_category
from kitward.category_profitability_cohort import (
    DAY_SECONDS as _DAY_SECONDS,
)
from kitward.category_profitability_cohort import (
    MAX_LIFE_YEARS as _MAX_LIFE_YEARS,
)
from kitward.category_profitability_cohort import (
    MAX_LIMIT as _MAX_LIMIT,
)
from kitward.category_profitability_cohort import (
    UNATTRIBUTED as _UNATTRIBUTED,
)
from kitward.category_profitability_cohort import (
    Instant,
    checked,
    load_buckets,
    moment,
    two_decimals,
)
from kitward.category_profitability_entry import ranked_rows as _ranked_rows
from kitward.category_profitability_entry import totals as _totals
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, require_window
from kitward.trend_support import MAX_WINDOW_DAYS as _MAX_WINDOW_DAYS
from kitward.validation import require_code

__all__ = [
    "Instant",
    "category_profitability",
    "category_profitability_report",
    "category_profitability_rows",
]

_checked = checked
_moment = moment
_two_decimals = two_decimals


def category_profitability_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    life_years: int = 10,
    limit: int | None = None,
) -> dict[str, Any]:
    """Ranked category profitability for the window. Read-only.

    ``limit`` caps the ranked category list only; totals cover every
    category plus the unattributed row. Fractional seconds,
    offset-less tzinfo, reversed/empty windows and windows over
    3,660 days are refused.
    """
    life = _checked(life_years, field="life_years", low=1, high=_MAX_LIFE_YEARS)
    checked_limit = (
        None if limit is None else _checked(limit, field="limit", low=1, high=_MAX_LIMIT)
    )
    start, end = _moment(starts_at, field="starts_at"), _moment(ends_at, field="ends_at")
    require_window(start, end)
    window_seconds = int((end - start).total_seconds())
    if window_seconds > _MAX_WINDOW_DAYS * _DAY_SECONDS:
        raise ValidationError(f"window spans more than {_MAX_WINDOW_DAYS} days", code="bad_window")
    start_text, end_text = format_instant(start), format_instant(end)

    breakdown = revenue_by_category.revenue_breakdown(store, start, end)
    revenue = {str(row["category_code"]): row for row in breakdown["by_category"]}
    names = {str(row["category_code"]): str(row["name"]) for row in breakdown["by_category"]}

    buckets, excluded, writeoffs, writeoff_count = load_buckets(
        store,
        start,
        end,
        start_text,
        end_text,
        life=life,
        window_seconds=window_seconds,
        codes=revenue,
    )
    if _UNATTRIBUTED in buckets:
        names.setdefault(_UNATTRIBUTED, "Unattributed")

    ranked = _ranked_rows(
        buckets, revenue, names, writeoffs=writeoffs, window_seconds=window_seconds
    )
    totals = _totals(
        ranked,
        buckets,
        charge_count=int(breakdown["totals"]["charge_count"]),
        rental_count=int(breakdown["totals"]["rental_count"]),
        excluded=excluded,
        writeoffs=writeoffs,
        writeoff_count=writeoff_count,
        window_seconds=window_seconds,
    )
    for row in ranked:
        del row["_weighted_capital"], row["_exposure_seconds"], row["_booked_seconds"]

    shown = ranked if checked_limit is None else ranked[:checked_limit]
    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "window_days": _two_decimals(Fraction(window_seconds, _DAY_SECONDS)),
        "life_years": life,
        "categories": shown,
        "category_count": len(shown),
        "truncated": len(shown) < len(ranked),
        "totals": totals,
    }


def category_profitability(
    store: Store,
    category_code: str,
    starts_at: Instant,
    ends_at: Instant,
    *,
    life_years: int = 10,
) -> dict[str, Any]:
    """One category's profitability row, keeping its fleet rank.

    Unknown code is ``category_not_found``; ``unattributed`` answers
    only when it holds revenue or the window's write-offs.
    """
    code = require_code(category_code, field="category_code")
    report = category_profitability_report(store, starts_at, ends_at, life_years=life_years)
    for row in report["categories"]:
        if row["category_code"] == code:
            return {
                "starts_at": report["starts_at"],
                "ends_at": report["ends_at"],
                "life_years": report["life_years"],
                "fleet_profit_cents": report["totals"]["profit_cents"],
                "fleet_margin_percent": report["totals"]["margin_percent"],
                **row,
            }
    raise NotFoundError(f"no category with code {code!r}", code="category_not_found")


def category_profitability_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a report to one row per category, refusing mappings
    that did not come from :func:`category_profitability_report`."""
    rows = report.get("categories") if isinstance(report, Mapping) else None
    if not isinstance(rows, list) or not all(
        isinstance(row, Mapping) and "category_code" in row and "profit_cents" in row
        for row in rows
    ):
        raise ValidationError("report is not category profitability", code="bad_report")
    return [dict(row) for row in rows]
