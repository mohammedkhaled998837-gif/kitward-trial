"""Asset profit trend: monthly economic profit per asset over time.

Read-only, half-open window ``[starts_at, ends_at)``. The economic
companion to the operating profitability trend: monthly
``profit_cents`` is net billed revenue less ``done`` maintenance
starting that month, less write-offs recorded that month, less
modelled depreciation; ``operating_profit_cents`` stops before
depreciation, so the two views reconcile line by line. Charges and
write-offs belong to the UTC month created in and split evenly
across their rental's lines, sign-carrying remainder to the first
line by depot then asset code (revenue-breakdown rule); positive
charge shares are gross, negative shares credits. No-line rentals
(or write-offs with no rental) are unattributed, never guessed onto
an asset, so scope plus unattributed plus out-of-scope (shares
outside a depot/category filter) equals every charge and write-off
in the window. Deposit custody never appears.

Depreciation is the one modelled figure: rentable assets
(``available``/``maintenance``) wear replacement value straight-line
over ``life_years`` 365-day years for the part of each month from
registration; retired/lost wear nothing and are counted excluded.
Monthly cents are largest-remainder allocated to sum exactly to the
rounded window wear. Depot/category are current register values and
may filter scope; every asset in scope appears, retired/lost
included. No payroll, rent or fuel is invented. Months are
zero-filled UTC calendar months, partly covered ones
``complete: False`` and never scaled up. Trend is a least-squares
fit of monthly profit, exact fractions at two decimals; direction
compares slope with mean absolute profit (beyond 5% of that scale
per month ``improving``/``declining``, inside it ``stable``); fewer
than two active months (charge, maintenance or write-off) is
``insufficient_data`` -- depreciation alone does not make an idle
asset active. Momentum compares second half with first. Rows rank
by profit, then operating profit, then code; ``limit`` caps that
list only. Exact cents throughout.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_profit_trend_cohort import STRAY_KEYS as _STRAY_KEYS
from kitward.asset_profit_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.asset_profit_trend_cohort import aggregates as _aggregates
from kitward.asset_profit_trend_cohort import blank_month as _blank_month
from kitward.asset_profit_trend_reading import RENTABLE as _RENTABLE
from kitward.asset_profit_trend_reading import depreciation as _depreciation
from kitward.asset_profit_trend_reading import finish_months as _finish_months
from kitward.asset_profit_trend_reading import percent as _percent
from kitward.asset_profit_trend_reading import trend as _trend
from kitward.asset_report_support import scoped_assets as _scoped_assets
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import asset_trend_rows_fn as _rows_fn
from kitward.trend_support import asset_trend_single_fn as _single_fn
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import direction_counts as _direction_counts
from kitward.trend_support import moment as _moment
from kitward.trend_support import month_segments as _month_segments
from kitward.trend_support import month_sums as _month_sums
from kitward.trend_support import rank_entries as _rank_entries
from kitward.trend_support import require_filter as _require_filter
from kitward.trend_support import require_window_cap

Instant = datetime | str
_MAX_LIFE_YEARS = 100
_DIRECTIONS = ("improving", "stable", "declining", "insufficient_data")

__all__ = [
    "Instant",
    "asset_profit_trend",
    "asset_profit_trend_report",
    "asset_profit_trend_rows",
]


def _checked_int(value: int, *, field: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValidationError(f"{field} must be {low} to {high}", code="bad_int")
    return value


def asset_profit_trend_report(
    store: Store, starts_at: Instant, ends_at: Instant, *, life_years: int = 10,
    depot_code: str | None = None, category_code: str | None = None, limit: int | None = None,
) -> dict[str, Any]:  # fmt: skip
    """Monthly economic profit trend per asset; read-only. Bad instants,
    reversed/empty or >10-year windows, out-of-range ``life_years``/
    ``limit`` and unknown filters refused; ``limit`` caps the list."""
    start, end = _moment(starts_at, field="starts_at"), _moment(ends_at, field="ends_at")
    if end <= start:
        raise ValidationError("ends_at must be after starts_at", code="bad_window")
    require_window_cap(start, end)
    life = _checked_int(life_years, field="life_years", low=1, high=_MAX_LIFE_YEARS)
    checked_limit = _checked_limit(limit)
    depot = _require_filter(store, depot_code, field="depot")
    category = _require_filter(store, category_code, field="category")
    start_text, end_text = format_instant(start), format_instant(end)
    segments = _month_segments(start, end, bounds=True)
    monthly, unattributed, monthly_rentals = _aggregates(store, start_text, end_text, segments)

    entries: list[dict[str, Any]] = []
    for asset in _scoped_assets(
        store,
        "a.id, a.code, a.name, a.status, "
        "a.replacement_cents, a.created_at, d.code AS depot_code, "
        "c.code AS category_code",
    ):
        wear = _depreciation(asset, segments, life)
        months: list[dict[str, Any]] = []
        for index, segment in enumerate(segments):
            cell = monthly.get((int(asset["id"]), str(segment["month"])))
            month = _blank_month(segment) if cell is None else dict(cell)
            month["depreciation_cents"] = wear[index]
            month["operating_profit_cents"] = (int(month["net_revenue_cents"])
                - int(month["maintenance_cents"]) - int(month["writeoff_cents"]))  # fmt: skip
            month["profit_cents"] = int(month["operating_profit_cents"]) - wear[index]
            months.append(month)
        entries.append({
            "asset_code": str(asset["code"]), "name": str(asset["name"]),
            "status": str(asset["status"]), "depot_code": str(asset["depot_code"]),
            "category_code": str(asset["category_code"]),
            "replacement_cents": int(asset["replacement_cents"]),
            "depreciation_excluded": str(asset["status"]) not in _RENTABLE,
            "_in_scope": (depot is None or str(asset["depot_code"]) == depot)
            and (category is None or str(asset["category_code"]) == category),
            "months": months,
            **_month_sums(months, _SUM_KEYS),
        })  # fmt: skip

    scope = [e for e in entries if e["_in_scope"]]
    outside = [e for e in entries if not e["_in_scope"]]
    fleet_months: list[dict[str, Any]] = []
    for index, segment in enumerate(segments):
        fleet = _blank_month(segment)
        for entry in scope:
            for key in _SUM_KEYS:
                fleet[key] += int(entry["months"][index][key])
        stray = unattributed[str(segment["month"])]
        for key in _STRAY_KEYS:
            fleet[f"unattributed_{key}"] = int(stray[key])
            fleet[key] += int(stray[key])
        for key in _SUM_KEYS:
            fleet[f"out_of_scope_{key}"] = sum(int(e["months"][index][key]) for e in outside)
        fleet["operating_profit_cents"] = (int(fleet["net_revenue_cents"])
            - int(fleet["maintenance_cents"]) - int(fleet["writeoff_cents"]))  # fmt: skip
        fleet["profit_cents"] = (int(fleet["operating_profit_cents"])
                                 - int(fleet["depreciation_cents"]))  # fmt: skip
        fleet["rental_count"] = monthly_rentals[str(segment["month"])]
        fleet["active_asset_count"] = sum(
            1 for e in scope if e["months"][index]["charge_count"]
            or e["months"][index]["maintenance_order_count"]
            or e["months"][index]["writeoff_count"])  # fmt: skip
        fleet_months.append(fleet)
    _finish_months(fleet_months, None)

    total_profit = sum(int(f["profit_cents"]) for f in fleet_months)
    for entry in entries:
        _finish_months(entry["months"], fleet_months)
        entry.update(_trend(entry["months"]))
        profit, net = int(entry["profit_cents"]), int(entry["net_revenue_cents"])
        entry["profit_share_percent"] = _percent(profit, total_profit)
        entry["margin_percent"] = _percent(profit, net)
        entry["operating_margin_percent"] = _percent(int(entry["operating_profit_cents"]), net)
        entry["return_on_replacement_percent"] = _percent(profit, int(entry["replacement_cents"]))
        entry["band"] = (
            "no_revenue" if int(entry["gross_revenue_cents"]) == 0 and net == 0
            else "profitable" if profit > 0 else "break_even" if profit == 0 else "loss_making"
        )  # fmt: skip
        entry["reasons"] = [name for name, hit in (
            ("no_revenue", entry["band"] == "no_revenue"),
            ("loss_making", profit < 0),
            ("depreciation_heavy", net > 0 and int(entry["depreciation_cents"]) > net),
            ("maintenance_heavy", net > 0 and int(entry["maintenance_cents"]) * 4 > net),
            ("writeoffs_present", int(entry["writeoff_cents"]) > 0),
            ("declining", entry["direction"] == "declining"),
            ("idle_capital", int(entry["replacement_cents"]) > 0
             and int(entry["charge_count"]) == 0),
        ) if hit]  # fmt: skip

    ranked = _rank_entries(
        scope,
        lambda e: (
            -int(e["profit_cents"]),
            -int(e["operating_profit_cents"]),
            str(e["asset_code"]),
        ),
    )
    for entry in entries:
        entry.pop("_in_scope")

    direction_counts = _direction_counts(scope, _DIRECTIONS)
    totals: dict[str, Any] = {
        "asset_count": len(scope), "month_count": len(segments),
        "active_asset_count": sum(1 for e in scope if e["charge_count"]
            or e["maintenance_order_count"] or e["writeoff_count"]),
        "depreciation_excluded_count": sum(1 for e in scope if e["depreciation_excluded"]),
        **_month_sums(fleet_months, _SUM_KEYS),
        "rental_count": sum(int(f["rental_count"]) for f in fleet_months),
        **_month_sums(fleet_months, [f"unattributed_{k}" for k in _STRAY_KEYS]),
        **_month_sums(fleet_months, [f"out_of_scope_{k}" for k in _SUM_KEYS]),
        "direction_counts": direction_counts,
    }  # fmt: skip
    truncated = checked_limit is not None and len(ranked) > checked_limit
    selected = ranked[:checked_limit] if truncated else ranked
    return {
        "starts_at": start_text, "ends_at": end_text, "life_years": life,
        "depot_code": depot, "category_code": category,
        "months": [{k: s[k] for k in ("month", "starts_at", "ends_at", "complete")}
                   for s in segments],
        "fleet_months": fleet_months, "assets": selected,
        "asset_count": len(selected), "truncated": truncated, "totals": totals,
    }  # fmt: skip


asset_profit_trend = _single_fn(asset_profit_trend_report, ("life_years", 10))


asset_profit_trend_rows = _rows_fn("profit_cents", "asset_profit_trend_report", ("band",))
