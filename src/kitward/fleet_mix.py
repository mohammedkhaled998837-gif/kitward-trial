"""Fleet mix optimisation: the right number of assets per category.

Demand is measured over a half-open window from confirmed and
fulfilled reservation lines, clipped to the window. Two demand
figures are kept apart: gross demand seconds count every line, so
two overlapping hires of one asset are two units of demand, while
booked seconds merge each rentable asset's lines and measure how
busy the fleet that exists actually was. Capacity likewise counts
only rentable assets (``available`` and ``maintenance``), each from
the later of the window start and its registration instant, so an
asset registered mid-window does not inflate the denominator.

The recommendation is exact, not a heuristic score: the smallest
fleet that both keeps gross demand at or under the caller's target
utilisation and covers the peak concurrent demand observed in the
window. A category with no demand therefore recommends zero, which
reads as a retirement candidate rather than being silently floored
at one. Scenarios beside the recommendation show what one asset
fewer, the current fleet, one more and the recommended fleet would
each do to utilisation and peak coverage, so the trade-off behind
the number is visible instead of asserted.

Revenue is charges created in the window, split evenly across each
rental's lines with the sign-carrying remainder to the first line
by depot then asset code, matching the revenue breakdown. Category
and depot are current register values, so reclassification moves
past demand and revenue; that limit is stated, not repaired.
Capital delta values the change at the category's average rentable
replacement cost and is ``None`` when there is no rentable fleet to
average. Read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import scoped_assets as _scoped_assets
from kitward.errors import NotFoundError, ValidationError
from kitward.fleet_mix_support import DAY_SECONDS as _DAY_SECONDS
from kitward.fleet_mix_support import MAX_LIMIT as _MAX_LIMIT
from kitward.fleet_mix_support import RENTABLE as _RENTABLE
from kitward.fleet_mix_support import Instant
from kitward.fleet_mix_support import capital_delta as _capital_delta
from kitward.fleet_mix_support import ceil as _ceil
from kitward.fleet_mix_support import checked_int as _checked_int
from kitward.fleet_mix_support import merged_seconds as _merged_seconds
from kitward.fleet_mix_support import moment as _moment
from kitward.fleet_mix_support import peak as _peak
from kitward.fleet_mix_support import percent as _percent
from kitward.fleet_mix_support import rounded as _rounded
from kitward.fleet_mix_support import scenario as _scenario
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import checked_window
from kitward.validation import require_code

__all__ = ["Instant", "category_mix", "fleet_mix_report", "mix_rows"]


def _require_depot(store: Store, code: str) -> str:
    cleaned = require_code(code, field="depot_code")
    found = store.fetch_one("SELECT code FROM depots WHERE code = ?", (cleaned,))
    if found is None:
        raise NotFoundError(f"no depot with code {cleaned!r}", code="depot_not_found")
    return cleaned


def fleet_mix_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    target_utilization_percent: int = 70,
    limit: int | None = None,
) -> dict[str, Any]:
    """Recommended fleet size per category for the demand window.

    ``target_utilization_percent`` is the utilisation ceiling the
    recommended fleet must respect; peak concurrent demand must also
    be covered. ``depot_code`` narrows assets, demand and revenue to
    one depot. ``limit`` caps the category list after code ordering;
    totals always cover every category in scope.
    """
    start, end, _ = checked_window(starts_at, ends_at, moment_fn=_moment)
    window = int((end - start).total_seconds())
    target = _checked_int(
        target_utilization_percent, field="target_utilization_percent", maximum=100
    )
    capped = None if limit is None else _checked_int(limit, field="limit", maximum=_MAX_LIMIT)
    depot = None if depot_code is None else _require_depot(store, depot_code)
    start_text, end_text = format_instant(start), format_instant(end)

    assets = _scoped_assets(
        store,
        "a.id, a.code, a.status, a.replacement_cents, "
        "a.created_at, c.code AS category_code, d.code AS depot_code",
        depot,
    )
    lines = store.fetch_all(
        "SELECT rl.asset_id, r.starts_at, r.ends_at FROM reservation_lines rl "
        "JOIN reservations r ON r.id = rl.reservation_id "
        "JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id "
        "WHERE r.status IN ('confirmed', 'fulfilled') "
        "AND r.starts_at < ? AND r.ends_at > ? AND (? IS NULL OR d.code = ?)",
        (end_text, start_text, depot, depot),
    )
    intervals_by_asset: dict[int, list[tuple[datetime, datetime]]] = {}
    for line in lines:
        line_start = max(start, parse_instant(str(line["starts_at"]), field="starts_at"))
        line_end = min(end, parse_instant(str(line["ends_at"]), field="ends_at"))
        if line_end > line_start:
            intervals_by_asset.setdefault(int(line["asset_id"]), []).append((line_start, line_end))

    revenue_by_category: dict[str, int] = {}
    charge_lines = store.fetch_all(
        "SELECT ch.id AS charge_id, ch.amount_cents, c.code AS category_code, "
        "d.code AS depot_code, a.code AS asset_code FROM charges ch "
        "JOIN rentals rn ON rn.id = ch.rental_id "
        "JOIN reservation_lines rl ON rl.reservation_id = rn.reservation_id "
        "JOIN assets a ON a.id = rl.asset_id "
        "JOIN categories c ON c.id = a.category_id JOIN depots d ON d.id = a.depot_id "
        "WHERE ch.created_at >= ? AND ch.created_at < ? "
        "ORDER BY ch.id, d.code, a.code",
        (start_text, end_text),
    )
    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in charge_lines:
        grouped.setdefault(int(row["charge_id"]), []).append(row)
    for rows in grouped.values():
        amount = int(rows[0]["amount_cents"])
        share, remainder = (
            divmod(amount, len(rows))
            if amount >= 0
            else (
                -((-amount) // len(rows)),
                -((-amount) % len(rows)),
            )
        )
        for index, row in enumerate(rows):
            if depot is not None and row["depot_code"] != depot:
                continue
            cents = share + (remainder if index == 0 else 0)
            code = str(row["category_code"])
            revenue_by_category[code] = revenue_by_category.get(code, 0) + cents

    categories = store.fetch_all("SELECT code FROM categories ORDER BY code")
    entries: list[dict[str, Any]] = []
    for category_row in categories:
        code = str(category_row["code"])
        group = [asset for asset in assets if asset["category_code"] == code]
        rentable = [asset for asset in group if asset["status"] in _RENTABLE]
        fleet = len(rentable)
        capacity = 0
        for asset in rentable:
            in_service = parse_instant(str(asset["created_at"]), field="created_at")
            capacity += max(0, int((end - max(start, in_service)).total_seconds()))
        demand_intervals: list[tuple[datetime, datetime]] = []
        booked = 0
        for asset in group:
            asset_intervals = intervals_by_asset.get(int(asset["id"]), [])
            demand_intervals.extend(asset_intervals)
            if asset["status"] in _RENTABLE:
                booked += _merged_seconds(asset_intervals)
        demand = sum(int((b - a).total_seconds()) for a, b in demand_intervals)
        peak = _peak(demand_intervals)
        required_target = _ceil(Fraction(demand * 100, window * target)) if demand else 0
        recommended = max(required_target, peak)
        delta = recommended - fleet
        replacement = sum(int(asset["replacement_cents"]) for asset in rentable)
        revenue = revenue_by_category.get(code, 0)
        sizes = sorted({max(0, fleet - 1), fleet, fleet + 1, recommended})
        entries.append(
            {
                "category_code": code,
                "rentable_fleet": fleet,
                "retired_count": sum(1 for a in group if a["status"] == "retired"),
                "lost_count": sum(1 for a in group if a["status"] == "lost"),
                "capacity_seconds": capacity,
                "booked_seconds": booked,
                "demand_seconds": demand,
                "demand_asset_days": _rounded(Fraction(demand, _DAY_SECONDS)),
                "average_concurrent_demand": _rounded(Fraction(demand, window)),
                "peak_concurrent_demand": peak,
                "utilisation_percent": _percent(Fraction(booked), Fraction(capacity)),
                "required_for_target": required_target,
                "required_for_peak": peak,
                "recommended_fleet": recommended,
                "delta": delta,
                "action": "expand" if delta > 0 else "reduce" if delta < 0 else "hold",
                "projected_utilisation_percent": (
                    None
                    if recommended == 0
                    else _percent(Fraction(demand), Fraction(recommended * window))
                ),
                "revenue_cents": revenue,
                "revenue_per_rentable_asset_cents": (
                    None if fleet == 0 else _rounded(Fraction(revenue, fleet))
                ),
                "revenue_per_booked_day_cents": (
                    None if booked == 0 else _rounded(Fraction(revenue * _DAY_SECONDS, booked))
                ),
                "replacement_cents": replacement,
                "capital_delta_cents": (
                    None if fleet == 0 else _capital_delta(delta, replacement, fleet)
                ),
                "scenarios": [_scenario(size, demand, peak, window, target) for size in sizes],
            }
        )

    totals: dict[str, Any] = {
        "category_count": len(entries),
        "rentable_fleet": sum(int(e["rentable_fleet"]) for e in entries),
        "recommended_fleet": sum(int(e["recommended_fleet"]) for e in entries),
        "delta": sum(int(e["delta"]) for e in entries),
        "expand_categories": sum(1 for e in entries if e["action"] == "expand"),
        "reduce_categories": sum(1 for e in entries if e["action"] == "reduce"),
        "hold_categories": sum(1 for e in entries if e["action"] == "hold"),
        "capacity_seconds": sum(int(e["capacity_seconds"]) for e in entries),
        "booked_seconds": sum(int(e["booked_seconds"]) for e in entries),
        "demand_seconds": sum(int(e["demand_seconds"]) for e in entries),
        "revenue_cents": sum(int(e["revenue_cents"]) for e in entries),
        "replacement_cents": sum(int(e["replacement_cents"]) for e in entries),
    }
    totals["utilisation_percent"] = _percent(
        Fraction(int(totals["booked_seconds"])), Fraction(int(totals["capacity_seconds"]))
    )
    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "window_seconds": window,
        "depot_code": depot,
        "target_utilization_percent": target,
        "categories": entries if capped is None else entries[:capped],
        "categories_truncated": capped is not None and len(entries) > capped,
        "totals": totals,
    }


def category_mix(
    store: Store,
    category_code: str,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    target_utilization_percent: int = 70,
) -> dict[str, Any]:
    """One category's mix entry; unknown codes are never zero rows."""
    code = require_code(category_code, field="category_code")
    found = store.fetch_one("SELECT code FROM categories WHERE code = ?", (code,))
    if found is None:
        raise NotFoundError(f"no category with code {code!r}", code="category_not_found")
    report = fleet_mix_report(
        store,
        starts_at,
        ends_at,
        depot_code=depot_code,
        target_utilization_percent=target_utilization_percent,
    )
    entry = next(e for e in report["categories"] if e["category_code"] == code)
    return {
        **entry,
        "starts_at": report["starts_at"],
        "ends_at": report["ends_at"],
        "depot_code": report["depot_code"],
        "target_utilization_percent": report["target_utilization_percent"],
    }


def mix_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a mix report to one scalar row per category."""
    categories = report.get("categories") if isinstance(report, Mapping) else None
    if not isinstance(categories, list) or any(
        not isinstance(entry, Mapping) or "category_code" not in entry for entry in categories
    ):
        raise ValidationError("report is not a fleet mix report", code="bad_report")
    keys = (
        "category_code",
        "rentable_fleet",
        "recommended_fleet",
        "delta",
        "action",
        "utilisation_percent",
        "projected_utilisation_percent",
        "peak_concurrent_demand",
        "demand_asset_days",
        "revenue_cents",
        "capital_delta_cents",
    )
    return [{key: entry[key] for key in keys} for entry in categories]
