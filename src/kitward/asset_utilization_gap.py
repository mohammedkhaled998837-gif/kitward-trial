"""Asset utilisation gap: how far each asset is from its target.

For a half-open window every rentable asset's exposure — from the
later of the window start and registration — is split exactly into
booked, maintenance, transfer and idle seconds summing to the
exposure. Booked is merged confirmed/fulfilled lines; maintenance
is ``done``/``in_progress`` orders and transfer is
``received``/``in_transit`` transfers, matching the downtime
report; scheduled/planned records are counted beside the figures.
Overlaps attribute booked first, then maintenance, then transfer.

Against a caller target: target booked seconds (target share of
exposure, rounded up), shortfall or surplus, and gap percentage
points. Group gaps sum per-asset shortfalls without netting
surpluses — a busy generator does not hire out an idle drill. The
gap share maintenance/transfer could explain is shown apart from
plain idle, so "no demand" and "in the workshop" differ. Lost
revenue is a labelled estimate (gap days at current rate, never
posted); actual revenue splits window charges evenly across lines,
remainder to the first by depot then asset, reconciling with
out-of-scope and line-less charges. Retired/lost assets are
excluded and counted; single lookup still answers. Read-only.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from kitward.asset_report_support import checked_int as _checked_int
from kitward.asset_report_support import checked_moment as _moment
from kitward.asset_report_support import projected_rows_fn as _projected_rows_fn
from kitward.asset_report_support import registered_filter as _optional_require
from kitward.asset_utilization_gap_loading import load as _load
from kitward.asset_utilization_gap_support import DAY_SECONDS as _DAY_SECONDS
from kitward.asset_utilization_gap_support import MAX_LIMIT as _MAX_LIMIT
from kitward.asset_utilization_gap_support import MIN_EXPOSURE_DAYS as _MIN_EXPOSURE_DAYS
from kitward.asset_utilization_gap_support import Instant
from kitward.asset_utilization_gap_support import ceil as _ceil
from kitward.asset_utilization_gap_support import merged as _merged
from kitward.asset_utilization_gap_support import percent as _percent
from kitward.asset_utilization_gap_support import rollup as _rollup
from kitward.asset_utilization_gap_support import rounded as _rounded
from kitward.asset_utilization_gap_support import seconds as _seconds
from kitward.asset_utilization_gap_support import subtract as _subtract
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import checked_window
from kitward.trend_support import per_day as _per_day
from kitward.trend_support import seconds_days as _seconds_days
from kitward.validation import require_code

__all__ = [
    "Instant",
    "asset_utilization_gap",
    "utilization_gap_report",
    "utilization_gap_rows",
]


def utilization_gap_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    target_utilization_percent: int = 70,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Per-asset utilisation gap, worst first; ``limit`` caps the list only."""
    return _report(
        store,
        starts_at,
        ends_at,
        target=target_utilization_percent,
        depot_code=depot_code,
        category_code=category_code,
        limit=limit,
        include_code=None,
    )


def _report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    target: int,
    depot_code: str | None,
    category_code: str | None,
    limit: int | None,
    include_code: str | None,
) -> dict[str, Any]:
    start, end, _ = checked_window(starts_at, ends_at, moment_fn=_moment)
    window = int((end - start).total_seconds())
    target = _checked_int(target, field="target_utilization_percent", maximum=100)
    capped = None if limit is None else _checked_int(limit, field="limit", maximum=_MAX_LIMIT)
    depot = _optional_require(store, "depots", depot_code, field="depot_code")
    category = _optional_require(store, "categories", category_code, field="category_code")
    start_text, end_text = format_instant(start), format_instant(end)

    data = _load(
        store,
        start=start,
        end=end,
        start_text=start_text,
        end_text=end_text,
        depot=depot,
        category=category,
        include_code=include_code,
    )
    in_scope, exposure_start = data.in_scope, data.exposure_start
    booked_by_asset, hires_by_asset = data.booked_by_asset, data.hires_by_asset
    maintenance_by_asset, transfer_by_asset = data.maintenance_by_asset, data.transfer_by_asset
    scheduled_by_asset, planned_by_asset = data.scheduled_by_asset, data.planned_by_asset
    excluded_unrentable = data.excluded_unrentable
    excluded_not_in_service = data.excluded_not_in_service
    revenue_by_asset, revenue_totals = data.revenue_by_asset, data.revenue_totals

    entries: list[dict[str, Any]] = []
    for asset in in_scope:
        asset_id = int(asset["id"])
        exposure = int((end - exposure_start[asset_id]).total_seconds())
        booked_intervals = _merged(booked_by_asset.get(asset_id, []))
        booked = _seconds(booked_intervals)
        maintenance = _seconds(_subtract(maintenance_by_asset.get(asset_id, []), booked_intervals))
        transfer_blockers = _merged(
            booked_intervals + _merged(maintenance_by_asset.get(asset_id, []))
        )
        transfer = _seconds(_subtract(transfer_by_asset.get(asset_id, []), transfer_blockers))
        idle = exposure - booked - maintenance - transfer
        utilisation = Fraction(booked * 100, exposure) if exposure else Fraction(0)
        target_booked = _ceil(Fraction(exposure * target, 100))
        gap = max(0, target_booked - booked)
        surplus = max(0, booked - target_booked)
        explained = min(gap, maintenance + transfer)
        rate = int(asset["daily_rate_cents"])
        exact_lost = Fraction(gap * rate, _DAY_SECONDS)
        lost = (2 * exact_lost.numerator + exact_lost.denominator) // (2 * exact_lost.denominator)
        revenue = revenue_by_asset.get(asset_id, 0)
        hires = hires_by_asset.get(asset_id, 0)
        reasons = [
            name
            for name, applies in (
                ("short_exposure", exposure < _MIN_EXPOSURE_DAYS * _DAY_SECONDS),
                ("no_bookings", booked == 0),
                ("gap_fully_explained_by_downtime", bool(gap) and explained == gap),
                ("maintenance_heavy", Fraction(maintenance, exposure) >= Fraction(1, 5)),
                ("idle_majority", Fraction(idle, exposure) > Fraction(1, 2)),
                ("above_target", bool(surplus)),
            )
            if applies
        ]
        entries.append(
            {
                "asset_code": str(asset["code"]),
                "category_code": str(asset["category_code"]),
                "depot_code": str(asset["depot_code"]),
                "status": str(asset["status"]),
                "daily_rate_cents": rate,
                "exposure_seconds": exposure,
                "exposure_days": _seconds_days(exposure, "0.01"),
                "booked_seconds": booked,
                "booked_days": _seconds_days(booked, "0.01"),
                "maintenance_seconds": maintenance,
                "transfer_seconds": transfer,
                "idle_seconds": idle,
                "utilisation_percent": _rounded(utilisation),
                "target_utilization_percent": target,
                "target_booked_seconds": target_booked,
                "gap_seconds": gap,
                "gap_days": _seconds_days(gap, "0.01"),
                "surplus_seconds": surplus,
                "gap_percent_points": _rounded(Fraction(target) - utilisation),
                "gap_explained_seconds": explained,
                "gap_explained_percent": _percent(Fraction(explained), Fraction(gap)),
                "lost_revenue_estimate_cents": lost,
                "revenue_cents": revenue,
                "potential_revenue_cents": revenue + lost,
                "hires": hires,
                "average_hire_days": _per_day(booked, hires, "0.01"),
                "additional_hires_needed": None
                if hires == 0 or booked == 0
                else _ceil(Fraction(gap * hires, booked)),
                "scheduled_maintenance_orders": scheduled_by_asset.get(asset_id, 0),
                "planned_transfers": planned_by_asset.get(asset_id, 0),
                "band": "insufficient_data"
                if exposure < _MIN_EXPOSURE_DAYS * _DAY_SECONDS
                else "exceeding"
                if utilisation >= target
                else "idle"
                if booked == 0
                else "near"
                if utilisation >= target - 10
                else "below",
                "reasons": reasons,
                "_gap_points": Fraction(target) - utilisation,
            }
        )

    entries.sort(
        key=lambda e: (-e["_gap_points"], -int(e["lost_revenue_estimate_cents"]), e["asset_code"])
    )
    for index, entry in enumerate(entries, start=1):
        entry["rank"] = index
        del entry["_gap_points"]

    totals = _rollup(entries)
    totals["excluded_unrentable_assets"] = excluded_unrentable
    totals["excluded_not_in_service"] = excluded_not_in_service
    totals.update(revenue_totals)
    totals["top_gap_asset_code"] = entries[0]["asset_code"] if entries else None

    def grouped(key: str) -> list[dict[str, Any]]:
        codes = sorted({str(e[key]) for e in entries})
        return [{key: code, **_rollup([e for e in entries if e[key] == code])} for code in codes]

    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "window_seconds": window,
        "target_utilization_percent": target,
        "depot_code": depot,
        "category_code": category,
        "assets": entries if capped is None else entries[:capped],
        "assets_truncated": capped is not None and len(entries) > capped,
        "by_depot": grouped("depot_code"),
        "by_category": grouped("category_code"),
        "totals": totals,
    }


def asset_utilization_gap(
    store: Store,
    asset_code: str,
    starts_at: Instant,
    ends_at: Instant,
    *,
    target_utilization_percent: int = 70,
) -> dict[str, Any]:
    """One asset's gap entry, keeping fleet rank; retired still answers."""
    code = require_code(asset_code, field="asset_code")
    found = store.fetch_one("SELECT code, status, created_at FROM assets WHERE code = ?", (code,))
    if found is None:
        raise NotFoundError(f"no asset with code {code!r}", code="asset_not_found")
    end = _moment(ends_at, field="ends_at")
    if parse_instant(str(found["created_at"]), field="created_at") >= end:
        raise ValidationError("asset was not in service in the window", code="bad_time")
    report = _report(
        store,
        starts_at,
        ends_at,
        target=target_utilization_percent,
        depot_code=None,
        category_code=None,
        limit=None,
        include_code=code,
    )
    entry = next(e for e in report["assets"] if e["asset_code"] == code)
    return {**entry, "starts_at": report["starts_at"], "ends_at": report["ends_at"]}


utilization_gap_rows = _projected_rows_fn(
    "a utilisation gap report",
    "rank asset_code category_code depot_code band utilisation_percent "
    "target_utilization_percent gap_percent_points gap_days booked_days "
    "exposure_days lost_revenue_estimate_cents revenue_cents potential_revenue_cents",
)
