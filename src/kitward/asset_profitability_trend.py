"""Asset profitability trend: monthly profit per asset over time.

Read-only, half-open window ``[starts_at, ends_at)``. A charge belongs to
the UTC month it was created in and is split evenly across its rental's
lines, the sign-carrying remainder to the first line by depot then asset
code, matching the revenue breakdown; positive shares are gross, negative
shares credits. Charges on rentals with no lines are unattributed, so
assets plus unattributed reconcile to every charge in the window; deposit
custody never appears. Monthly profit is net revenue less ``done``
maintenance starting that month (scheduled/cancelled orders are not a cost
yet). Depot/category are current register values; every asset appears,
retired/lost included, since their historical profit is real.

Months are zero-filled UTC calendar months; a partly covered month is
``complete: False``, never scaled up, and silent months are real zeros: an
asset that stopped earning is declining, not missing. The trend is a
least-squares fit of monthly profit, exact fractions at two decimals.
Direction compares slope with mean absolute profit (beyond 5% of that
scale per month is ``improving``/``declining``, inside it ``stable``);
fewer than two active months is ``insufficient_data``. Momentum compares
the second half of the months with the first. Rows rank by profit, then
net revenue, then code; ``limit`` caps that list only. Exact cents.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_profitability_trend_cohort import KINDS as _KINDS
from kitward.asset_profitability_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.asset_profitability_trend_cohort import aggregates as _aggregates
from kitward.asset_profitability_trend_cohort import blank_month as _blank_month
from kitward.asset_profitability_trend_support import Instant
from kitward.asset_profitability_trend_support import moment as _moment
from kitward.asset_profitability_trend_support import month_segments as _month_segments
from kitward.asset_profitability_trend_support import percent as _percent
from kitward.asset_profitability_trend_support import trend as _trend
from kitward.asset_report_support import scoped_assets as _scoped_assets
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import asset_trend_rows_fn as _rows_fn
from kitward.trend_support import asset_trend_single_fn as _single_fn
from kitward.trend_support import checked_window as _checked_window
from kitward.trend_support import cumulative_change_walk as _walk
from kitward.trend_support import direction_counts as _direction_counts
from kitward.trend_support import month_sums as _month_sums
from kitward.trend_support import rank_entries as _rank_entries

__all__ = [
    "Instant",
    "asset_profitability_trend",
    "asset_profitability_trend_report",
    "asset_profitability_trend_rows",
]

_DIRECTIONS = ("improving", "stable", "declining", "insufficient_data")


def asset_profitability_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly profitability trend per asset; read-only. Bad instants,
    reversed/empty or >10-year windows refused; ``limit`` caps the list."""
    start, end, checked_limit = _checked_window(starts_at, ends_at, limit, moment_fn=_moment)
    start_text, end_text = format_instant(start), format_instant(end)
    segments = _month_segments(start, end)
    monthly, unattributed, kinds, monthly_rentals, charge_count, rental_count = _aggregates(
        store, start_text, end_text, segments
    )

    assets = _scoped_assets(
        store,
        "a.id, a.code, a.name, a.status, "
        "a.replacement_cents, d.code AS depot_code, "
        "c.code AS category_code",
    )
    entries: list[dict[str, Any]] = []
    for asset in assets:
        asset_id = int(asset["id"])
        months: list[dict[str, Any]] = []
        for segment in segments:
            cell = monthly.get((asset_id, str(segment["month"])))
            month = _blank_month(segment) if cell is None else dict(cell)
            month["profit_cents"] = int(month["net_revenue_cents"]) - int(
                month["maintenance_cents"]
            )
            months.append(month)
        asset_kinds = kinds.get(asset_id, {kind: 0 for kind in _KINDS})
        entries.append(
            {
                "asset_code": str(asset["code"]),
                "name": str(asset["name"]),
                "status": str(asset["status"]),
                "depot_code": str(asset["depot_code"]),
                "category_code": str(asset["category_code"]),
                "replacement_cents": int(asset["replacement_cents"]),
                "months": months,
                **_month_sums(months, _SUM_KEYS),
                **{f"{kind}_cents": asset_kinds[kind] for kind in _KINDS},
            }
        )

    fleet_months: list[dict[str, Any]] = []
    for index, segment in enumerate(segments):
        fleet = _blank_month(segment)
        for entry in entries:
            month = entry["months"][index]
            for key in _SUM_KEYS:
                fleet[key] += int(month[key])
        # Distinct rentals billed that month, not asset incidences:
        # a shared hire is one rental however many lines it carries.
        fleet["rental_count"] = monthly_rentals[str(segment["month"])]
        stray = unattributed[str(segment["month"])]
        for key in ("gross_revenue_cents", "credits_cents", "net_revenue_cents"):
            fleet[f"unattributed_{key}"] = int(stray[key])
            fleet[key] += int(stray[key])
        fleet["charge_count"] += int(stray["charge_count"])
        fleet["profit_cents"] = int(fleet["net_revenue_cents"]) - int(fleet["maintenance_cents"])
        fleet["active_asset_count"] = sum(
            1
            for e in entries
            if e["months"][index]["charge_count"] or e["months"][index]["maintenance_order_count"]
        )
        fleet_months.append(fleet)

    total_profit = sum(int(fleet["profit_cents"]) for fleet in fleet_months)
    for entry in entries:
        _walk(
            entry["months"],
            value_key="profit_cents",
            cumulative_key="cumulative_profit_cents",
            tail=lambda index, month, profit: {
                "share_of_fleet_profit_percent": _percent(
                    profit, int(fleet_months[index]["profit_cents"])
                ),
                "margin_percent": _percent(profit, int(month["net_revenue_cents"])),
            },
        )
        entry.update(_trend(entry["months"]))
        profit = int(entry["profit_cents"])
        entry["profit_share_percent"] = _percent(profit, total_profit)
        entry["margin_percent"] = _percent(profit, int(entry["net_revenue_cents"]))
        entry["return_on_replacement_percent"] = _percent(profit, int(entry["replacement_cents"]))

    _walk(
        fleet_months,
        value_key="profit_cents",
        cumulative_key="cumulative_profit_cents",
        tail=lambda index, fleet, profit: {
            "margin_percent": _percent(profit, int(fleet["net_revenue_cents"])),
        },
    )

    ranked = _rank_entries(
        entries,
        lambda e: (-int(e["profit_cents"]), -int(e["net_revenue_cents"]), str(e["asset_code"])),
    )

    direction_counts = _direction_counts(entries, _DIRECTIONS)
    totals = {
        "asset_count": len(entries),
        "active_asset_count": sum(
            1 for entry in entries if entry["charge_count"] or entry["maintenance_order_count"]
        ),
        "month_count": len(segments),
        **_month_sums(fleet_months, _SUM_KEYS),
        "charge_count": charge_count,
        "rental_count": rental_count,
        **_month_sums(
            fleet_months,
            [
                f"unattributed_{key}"
                for key in ("gross_revenue_cents", "credits_cents", "net_revenue_cents")
            ],
        ),
        "direction_counts": direction_counts,
    }

    truncated = checked_limit is not None and len(ranked) > checked_limit
    selected = ranked[:checked_limit] if truncated else ranked
    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "months": segments,
        "fleet_months": fleet_months,
        "assets": selected,
        "asset_count": len(selected),
        "truncated": truncated,
        "totals": totals,
    }


asset_profitability_trend = _single_fn(asset_profitability_trend_report)


asset_profitability_trend_rows = _rows_fn("profit_cents", "asset_profitability_trend_report")
