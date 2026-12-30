"""Depot efficiency: output per unit of capacity, capital and upkeep.

Where the scorecard (:mod:`kitward.depot_performance`) states what
each depot did, this report divides output by input: revenue and
profit per capacity day (one homed asset for one window day) and per
booked day beside idle time, revenue and profit against replacement
capital homed at the depot, and maintenance cost as a share of
revenue and per booked day. Throughput counts counter work —
distinct rentals checked out and returned, done maintenance orders,
received transfers, completed deliveries — attributed to every
depot a rental touched, so depot counts can sum above the fleet's.

Booked seconds, revenue, maintenance, profit, overdue and survey
figures are the scorecard's unchanged, including its even split of
cross-depot charges. Capacity counts every homed asset, retired and
lost included, exactly as scorecard utilization does: dead assets
dilute efficiency on purpose, with ``rentable_asset_count`` showing
how much they explain. Home depot is the current register value; a
transfer counts as throughput but moves no capacity or capital.

Every depot appears zero-filled, inactive flagged. No homed assets
means no capacity to divide by: ``unrated``, ranked last, ``rank``
``None``, never a fabricated zero. Unattributed money sits beside
the totals, never inside a depot's ratios, and depots plus
unattributed reconcile to the scorecard exactly. Ratios are exact
fractions presented half-up at two decimals; ranking and banding
use the exact values, and a ratio over a non-positive denominator
is ``None``. The index is revenue per capacity day against the
fleet's (100 is the fleet); with no fleet revenue it is ``None``
and every depot bands ``unrated``, though ranking still holds.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward import depot_performance
from kitward.depot_efficiency_data import WORK_KEYS as _WORK_KEYS
from kitward.depot_efficiency_data import capital as _capital
from kitward.depot_efficiency_data import throughput as _throughput
from kitward.depot_efficiency_support import COUNT_KEYS as _COUNT_KEYS
from kitward.depot_efficiency_support import METRIC_KEYS as _METRIC_KEYS
from kitward.depot_efficiency_support import MONEY_KEYS as _MONEY_KEYS
from kitward.depot_efficiency_support import SECONDS_PER_DAY, Instant
from kitward.depot_efficiency_support import band as _band
from kitward.depot_efficiency_support import checked_limit as _checked_limit
from kitward.depot_efficiency_support import metrics as _metrics
from kitward.depot_efficiency_support import moment as _moment
from kitward.depot_efficiency_support import percent as _percent
from kitward.depot_efficiency_support import two_decimals as _two_decimals
from kitward.errors import NotFoundError, ValidationError
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code

__all__ = [
    "Instant",
    "depot_efficiency",
    "efficiency_report",
    "efficiency_rows",
]


def efficiency_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    limit: int | None = None,
) -> dict[str, Any]:
    """Ranked depot efficiency for the half-open window. Read-only.

    Fractional seconds are refused; ``limit`` caps the ranked list
    after ranking, while totals cover every depot.
    """
    checked_limit = _checked_limit(limit)
    start, end = _ordered_window(starts_at, ends_at, _moment)
    start_text, end_text = format_instant(start), format_instant(end)
    window_seconds = int((end - start).total_seconds())

    scorecard = depot_performance.depot_scorecard(store, start, end)
    rows = [row for row in scorecard["depots"] if row["depot_code"] != "unattributed"]
    unattributed = next(
        (row for row in scorecard["depots"] if row["depot_code"] == "unattributed"),
        None,
    )
    capital = _capital(store)
    throughput = _throughput(store, start_text, end_text)

    sum_keys = (
        "asset_count",
        "booked_seconds",
        "capacity_seconds",
        "revenue_cents",
        "maintenance_cost_cents",
        "profit_cents",
        "due_lines",
        "overdue_lines",
    )
    fleet = {key: sum(int(row[key]) for row in rows) for key in sum_keys}
    fleet["replacement_cents"] = sum(
        capital[row["depot_code"]]["replacement_cents"] for row in rows
    )

    def fleet_fraction(part: int, whole: int) -> Fraction | None:
        return Fraction(part, whole) if whole > 0 and part > 0 else None

    fleet_rate = fleet_fraction(fleet["revenue_cents"], fleet["capacity_seconds"])
    fleet_maintenance_ratio = fleet_fraction(
        fleet["maintenance_cost_cents"] * 100, fleet["revenue_cents"]
    )
    # A zero fleet ratio still judges depots, so only the base is guarded.
    if fleet["revenue_cents"] > 0 and fleet["maintenance_cost_cents"] == 0:
        fleet_maintenance_ratio = Fraction(0)
    fleet_overdue_rate = (
        Fraction(fleet["overdue_lines"] * 100, fleet["due_lines"])
        if fleet["due_lines"] > 0
        else None
    )

    fleet_rates = (fleet_rate, fleet_maintenance_ratio, fleet_overdue_rate)
    depots = [
        _efficiency_row(
            row,
            capital=capital[str(row["depot_code"])],
            throughput=throughput.get(str(row["depot_code"])),
            fleet=fleet,
            fleet_rates=fleet_rates,
        )
        for row in rows
    ]

    rated = [row for row in depots if row["asset_count"] > 0]
    rated.sort(
        key=lambda row: (
            -Fraction(int(row["revenue_cents"]), int(row["capacity_seconds"])),
            -Fraction(int(row["profit_cents"]), int(row["asset_count"])),
            str(row["depot_code"]),
        )
    )
    for position, row in enumerate(rated, start=1):
        row["rank"] = position
    unrated = sorted(
        (row for row in depots if row["asset_count"] == 0),
        key=lambda row: str(row["depot_code"]),
    )
    ranked = rated + unrated
    if checked_limit is not None:
        ranked = ranked[:checked_limit]

    totals = _totals(fleet, depots, window_seconds)
    money_keys = ("revenue_cents", "maintenance_cost_cents", "profit_cents")
    unattributed_money = {key: int(unattributed[key]) if unattributed else 0 for key in money_keys}
    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "window_seconds": window_seconds,
        "depots": ranked,
        "depot_count": len(depots),
        "rated_count": len(rated),
        "unrated_count": len(unrated),
        "totals": totals,
        "unattributed": unattributed_money,
        "reconciled_totals": {key: totals[key] + unattributed_money[key] for key in money_keys},
    }


def _efficiency_row(
    row: dict[str, Any],
    *,
    capital: dict[str, int],
    throughput: dict[str, int] | None,
    fleet: dict[str, int],
    fleet_rates: tuple[Fraction | None, Fraction | None, Fraction | None],
) -> dict[str, Any]:
    fleet_rate, fleet_maintenance_ratio, fleet_overdue_rate = fleet_rates
    asset_count, booked, capacity = (int(row[k]) for k in _COUNT_KEYS)
    revenue, maintenance, profit = (int(row[k]) for k in _MONEY_KEYS)
    replacement = capital["replacement_cents"]
    idle = capacity - booked
    index = (
        Fraction(revenue, capacity) / fleet_rate * 100
        if fleet_rate is not None and capacity > 0
        else None
    )
    maintenance_ratio = Fraction(maintenance * 100, revenue) if revenue > 0 else None
    due, overdue = int(row["due_lines"]), int(row["overdue_lines"])
    overdue_rate = Fraction(overdue * 100, due) if due > 0 else None

    flags = (
        (not row["active"], "inactive"),
        (asset_count == 0, "no_assets"),
        (capacity > 0 and booked == 0, "no_bookings"),
        (capacity > 0 and idle * 2 > capacity, "idle_majority"),
        (capital["unrentable_asset_count"] > 0, "unrentable_assets"),
        (profit < 0, "loss_making"),
        (index is not None and index >= 110, "revenue_efficiency_above_fleet"),
        (index is not None and index < 90, "revenue_efficiency_below_fleet"),
        (
            maintenance_ratio is not None
            and fleet_maintenance_ratio is not None
            and maintenance_ratio > fleet_maintenance_ratio,
            "maintenance_heavy",
        ),
        (
            overdue_rate is not None
            and fleet_overdue_rate is not None
            and overdue_rate > fleet_overdue_rate,
            "overdue_above_fleet",
        ),
    )
    work = throughput or {}
    result: dict[str, Any] = {
        "depot_code": row["depot_code"],
        "name": row["name"],
        "active": bool(row["active"]),
        "rank": None,
        "band": _band(index, rated=asset_count > 0),
        "efficiency_index": _two_decimals(index) if index is not None else None,
        "asset_count": asset_count,
        "rentable_asset_count": capital["rentable_asset_count"],
        "unrentable_asset_count": capital["unrentable_asset_count"],
        "replacement_cents": replacement,
    }
    result.update(
        _metrics(asset_count, booked, capacity, revenue, maintenance, profit, replacement)
    )
    shares = (
        ("asset_share_percent", asset_count, "asset_count"),
        ("booked_share_percent", booked, "booked_seconds"),
        ("capital_share_percent", replacement, "replacement_cents"),
        ("revenue_share_percent", revenue, "revenue_cents"),
        ("profit_share_percent", profit, "profit_cents"),
    )
    result.update({name: _percent(part, fleet[key]) for name, part, key in shares})
    result.update(
        {
            "due_lines": due,
            "overdue_lines": overdue,
            "overdue_rate_percent": row["overdue_rate_percent"],
            "survey_count": int(row["survey_count"]),
            "survey_average_score": row["survey_average_score"],
            "survey_low_score_count": int(row["survey_low_score_count"]),
            "reasons": [name for flagged, name in flags if flagged],
        }
    )
    result.update({key: int(work.get(key, 0)) for key in _WORK_KEYS})
    return result


def _totals(
    fleet: dict[str, int], depots: list[dict[str, Any]], window_seconds: int
) -> dict[str, Any]:
    """Fleet figures over real depots only; unattributed stays beside."""
    totals: dict[str, Any] = {
        "asset_count": fleet["asset_count"],
        "rentable_asset_count": sum(int(row["rentable_asset_count"]) for row in depots),
        "unrentable_asset_count": sum(int(row["unrentable_asset_count"]) for row in depots),
        "replacement_cents": fleet["replacement_cents"],
        "window_days": _two_decimals(Fraction(window_seconds, SECONDS_PER_DAY)),
        "due_lines": fleet["due_lines"],
        "overdue_lines": fleet["overdue_lines"],
        "overdue_rate_percent": _percent(fleet["overdue_lines"], fleet["due_lines"]),
    }
    totals.update(_metrics(*(fleet[key] for key in _METRIC_KEYS)))
    totals.update({key: sum(int(row[key]) for row in depots) for key in _WORK_KEYS})
    return totals


def depot_efficiency(
    store: Store, depot_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One depot's efficiency row, keeping its fleet rank and index.

    Unknown codes (including ``unattributed``) are ``depot_not_found``.
    """
    code = require_code(depot_code, field="depot_code")
    report = efficiency_report(store, starts_at, ends_at)
    for row in report["depots"]:
        if row["depot_code"] == code:
            return {
                "starts_at": report["starts_at"],
                "ends_at": report["ends_at"],
                "window_seconds": report["window_seconds"],
                "depot": row,
                "totals": report["totals"],
            }
    raise NotFoundError(f"no depot with code {code!r}", code="depot_not_found")


def efficiency_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten to one scalar row per depot; reasons join into one cell."""
    depots = report.get("depots")
    if not isinstance(depots, list) or not all(
        isinstance(row, Mapping) and "depot_code" in row and "reasons" in row for row in depots
    ):
        raise ValidationError(
            "efficiency_rows needs an efficiency_report result", code="bad_report"
        )
    rows: list[dict[str, Any]] = []
    for row in depots:
        flat = dict(row)
        reasons = flat.pop("reasons")
        flat["reasons"] = ";".join(str(reason) for reason in reasons)
        rows.append(flat)
    return rows
