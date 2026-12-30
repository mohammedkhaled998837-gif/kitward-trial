"""Asset turnover: how fast each asset's capital earns its keep.

Turnover is revenue over replacement cost for a half-open window.
Revenue is charges created in the window, split evenly across each
rental's lines with the sign-carrying remainder to the first line
by depot then asset code, matching the revenue breakdown; gross
billed and credits sit beside the net. Charges on rentals with no
lines are reported as unattributed rather than guessed, so scoped
revenue plus out-of-scope shares plus unattributed reconciles to
every charge created in the window.

The annualised figure scales by the asset's own exposure — from
the later of the window start and its registration instant — so a
mid-window registration is not penalised for days it did not
exist. Group annualised figures scale by the whole window, since
a group has no single registration instant. Implied payback
divides replacement cost by the net contribution run rate
(revenue less done maintenance starting in the window) over the
same exposure; it is ``None`` when that rate is not positive.

Capacity counts only currently rentable assets (``available`` and
``maintenance``): there is no retirement instant in the register,
so a retired or lost asset's utilisation is ``None`` rather than a
fabricated denominator, while its historical revenue still counts.
Category and depot are current register values. Read-only.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from kitward.asset_report_support import checked_moment as _moment
from kitward.asset_report_support import merged_seconds as _merged_seconds
from kitward.asset_report_support import projected_rows_fn as _projected_rows_fn
from kitward.asset_report_support import registered_filter as _require
from kitward.asset_turnover_cohort import load as _load
from kitward.asset_turnover_support import BANDS as _BANDS
from kitward.asset_turnover_support import DAY_SECONDS as _DAY_SECONDS
from kitward.asset_turnover_support import RENTABLE as _RENTABLE
from kitward.asset_turnover_support import YEAR_SECONDS as _YEAR_SECONDS
from kitward.asset_turnover_support import Instant
from kitward.asset_turnover_support import band as _band
from kitward.asset_turnover_support import checked_limit as _checked_limit
from kitward.asset_turnover_support import percent as _percent
from kitward.asset_turnover_support import rollup as _rollup
from kitward.asset_turnover_support import rounded as _rounded
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import checked_window
from kitward.validation import require_code

__all__ = ["Instant", "asset_turnover", "asset_turnover_report", "turnover_rows"]


def asset_turnover_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Per-asset capital turnover for the half-open window, best first.

    ``depot_code`` and ``category_code`` narrow the assets in
    scope; revenue shares are still computed over every line of a
    rental, so a scoped figure never absorbs a partner asset's
    share. ``limit`` caps the ranked asset list; totals and
    rollups always cover every asset in scope. Assets registered
    at or after the window end are excluded and counted.
    """
    start, end, _ = checked_window(starts_at, ends_at, moment_fn=_moment)
    window = int((end - start).total_seconds())
    capped = None if limit is None else _checked_limit(limit)
    depot = _require(store, "depots", depot_code, field="depot_code")
    category = _require(store, "categories", category_code, field="category_code")
    start_text, end_text = format_instant(start), format_instant(end)

    cohort = _load(store, start, end, start_text, end_text, depot, category)
    assets = cohort.assets
    intervals_by_asset = cohort.intervals_by_asset
    hires = cohort.hires
    money = cohort.money
    total_charges = cohort.total_charges
    out_of_scope = cohort.out_of_scope
    unattributed = cohort.unattributed
    maintenance = cohort.maintenance

    entries: list[dict[str, Any]] = []
    excluded = 0
    for asset in assets:
        created = parse_instant(str(asset["created_at"]), field="created_at")
        if created >= end:
            excluded += 1
            continue
        asset_id = int(asset["id"])
        exposure = int((end - max(start, created)).total_seconds())
        rentable = asset["status"] in _RENTABLE
        capacity = exposure if rentable else 0
        booked = _merged_seconds(intervals_by_asset.get(asset_id, []))
        bucket = money.get(asset_id, {"revenue": 0, "gross": 0, "credits": 0})
        revenue = bucket["revenue"]
        replacement = int(asset["replacement_cents"])
        maintenance_cost = maintenance.get(asset_id, 0)
        net = revenue - maintenance_cost
        hire = hires.get(asset_id, {"started": 0, "completed": 0, "seconds": 0, "customers": set()})
        turnover = None if replacement == 0 else Fraction(revenue, replacement)
        annualised = None if turnover is None else turnover * 100 * _YEAR_SECONDS / exposure
        entries.append(
            {
                "asset_code": str(asset["code"]),
                "depot_code": str(asset["depot_code"]),
                "category_code": str(asset["category_code"]),
                "status": str(asset["status"]),
                "daily_rate_cents": int(asset["daily_rate_cents"]),
                "replacement_cents": replacement,
                "exposure_seconds": exposure,
                "capacity_seconds": capacity,
                "booked_seconds": booked,
                "idle_seconds": max(0, capacity - booked) if rentable else None,
                "utilisation_percent": (
                    _percent(Fraction(booked), Fraction(capacity)) if rentable else None
                ),
                "hires_started": hire["started"],
                "hires_completed": hire["completed"],
                "hires_still_out": hire["started"] - hire["completed"],
                "distinct_customers": len(hire["customers"]),
                "average_hire_days": (
                    None
                    if hire["started"] == 0
                    else _rounded(Fraction(hire["seconds"], hire["started"] * _DAY_SECONDS))
                ),
                "revenue_cents": revenue,
                "gross_billed_cents": bucket["gross"],
                "credits_cents": bucket["credits"],
                "maintenance_cost_cents": maintenance_cost,
                "net_contribution_cents": net,
                "turnover_ratio": None if turnover is None else _rounded(turnover, 4),
                "turnover_percent": None if turnover is None else _rounded(turnover * 100),
                "annualised_turnover_percent": (
                    None if annualised is None else _rounded(annualised)
                ),
                "band": _band(annualised, revenue),
                "implied_payback_days": (
                    None
                    if net <= 0
                    else _rounded(Fraction(replacement * exposure, net * _DAY_SECONDS))
                ),
                "revenue_per_booked_day_cents": (
                    None if booked == 0 else _rounded(Fraction(revenue * _DAY_SECONDS, booked))
                ),
                "revenue_per_capacity_day_cents": (
                    None if capacity == 0 else _rounded(Fraction(revenue * _DAY_SECONDS, capacity))
                ),
                "_annualised_exact": annualised,
            }
        )

    entries.sort(
        key=lambda e: (
            e["_annualised_exact"] is None,
            -e["_annualised_exact"] if e["_annualised_exact"] is not None else Fraction(0),
            e["asset_code"],
        )
    )
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank

    totals = _rollup(entries, window)
    rated = sorted(e["_annualised_exact"] for e in entries if e["_annualised_exact"] is not None)
    median = (
        None
        if not rated
        else _rounded(
            rated[len(rated) // 2]
            if len(rated) % 2
            else (rated[len(rated) // 2 - 1] + rated[len(rated) // 2]) / 2
        )
    )
    top = max(entries, key=lambda e: (int(e["revenue_cents"]), e["asset_code"]), default=None)
    totals.update(
        {
            "retired_count": sum(1 for e in entries if e["status"] == "retired"),
            "lost_count": sum(1 for e in entries if e["status"] == "lost"),
            "rentable_replacement_cents": sum(
                int(e["replacement_cents"]) for e in entries if e["status"] in _RENTABLE
            ),
            "excluded_not_in_service": excluded,
            "total_charges_cents": total_charges,
            "out_of_scope_revenue_cents": out_of_scope,
            "unattributed_revenue_cents": unattributed,
            "median_annualised_turnover_percent": median,
            "band_counts": {band: sum(1 for e in entries if e["band"] == band) for band in _BANDS},
            "idle_rentable_assets": [
                e["asset_code"]
                for e in entries
                if e["status"] in _RENTABLE and e["hires_started"] == 0
            ],
            "top_asset_code": None
            if top is None or int(top["revenue_cents"]) <= 0
            else top["asset_code"],
            "top_asset_revenue_share_percent": (
                None
                if top is None or int(totals["revenue_cents"]) <= 0
                else _percent(
                    Fraction(int(top["revenue_cents"])), Fraction(int(totals["revenue_cents"]))
                )
            ),
        }
    )

    def grouped_rollups(key: str, table: str, only: str | None) -> list[dict[str, Any]]:
        # ``table`` is a fixed name chosen by this module.
        rows = [] if only else store.fetch_all(f"SELECT code FROM {table} ORDER BY code")  # noqa: S608
        codes = [only] if only is not None else [str(row["code"]) for row in rows]
        return [
            {key: code, **_rollup([e for e in entries if e[key] == code], window)} for code in codes
        ]

    by_category = grouped_rollups("category_code", "categories", category)
    by_depot = grouped_rollups("depot_code", "depots", depot)
    for entry in entries:
        del entry["_annualised_exact"]
    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "window_seconds": window,
        "depot_code": depot,
        "category_code": category,
        "assets": entries if capped is None else entries[:capped],
        "assets_truncated": capped is not None and len(entries) > capped,
        "by_category": by_category,
        "by_depot": by_depot,
        "totals": totals,
    }


def asset_turnover(
    store: Store, asset_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One asset's turnover entry, keeping its fleet rank.

    Unknown codes are ``asset_not_found`` and an asset registered
    at or after the window end is ``bad_time``; neither is answered
    with a fabricated zero row.
    """
    code = require_code(asset_code, field="asset_code")
    found = store.fetch_one("SELECT code, created_at FROM assets WHERE code = ?", (code,))
    if found is None:
        raise NotFoundError(f"no asset with code {code!r}", code="asset_not_found")
    report = asset_turnover_report(store, starts_at, ends_at)
    entry = next((e for e in report["assets"] if e["asset_code"] == code), None)
    if entry is None:
        raise ValidationError(f"asset {code!r} was not in service in the window", code="bad_time")
    return {
        **entry,
        "starts_at": report["starts_at"],
        "ends_at": report["ends_at"],
        "asset_count": report["totals"]["asset_count"],
    }


turnover_rows = _projected_rows_fn(
    "an asset turnover report",
    "rank asset_code depot_code category_code status band replacement_cents "
    "revenue_cents net_contribution_cents turnover_percent "
    "annualised_turnover_percent implied_payback_days utilisation_percent hires_started",
)
