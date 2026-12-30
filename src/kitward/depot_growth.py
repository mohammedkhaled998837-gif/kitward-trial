"""Depot growth: this window against the equal window before it.

The current half-open window is compared with the prior window of
the same length ending where the current one starts, so growth is
never flattered by comparing unequal spans. Revenue is charges
created in each window, split evenly across the rental's
reservation lines with the sign-carrying remainder to the first
line by depot code then asset code, exactly as the revenue
breakdown splits them; charges on line-less rentals are
unattributed, never guessed, and attributed plus unattributed
reconciles to every charge in both windows. Booked time is
confirmed/fulfilled lines clipped to each window and merged per
asset. Hires and customers are counted at every depot a checked-out
rental touched, so depot counts may sum above the distinct fleet
counts shown beside them.

Home depot is the current register value; the register keeps no
depot history, so a moved asset's past revenue follows it. Fleet
size is rentable assets registered before each window's end, so an
asset registered mid-window joins the current fleet. Growth
percents are ``None`` when the prior figure is not positive, never
a fabricated rate, and the annualised rate is only offered for
windows of at least ninety days, where extrapolating a short span
would be noise. Read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.depot_growth_data import load as _load
from kitward.depot_growth_support import MAX_WINDOW_DAYS, SECONDS_PER_DAY, Instant
from kitward.depot_growth_support import annualised as _annualised
from kitward.depot_growth_support import band as _band
from kitward.depot_growth_support import growth_percent as _growth_percent
from kitward.depot_growth_support import merged_seconds as _merged_seconds
from kitward.depot_growth_support import moment as _moment
from kitward.depot_growth_support import share as _share
from kitward.depot_growth_support import two_decimals as _two_decimals
from kitward.errors import NotFoundError, ValidationError
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code

__all__ = [
    "Instant",
    "depot_growth",
    "growth_report",
    "growth_rows",
]


def growth_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    limit: int | None = None,
) -> dict[str, Any]:
    """Ranked depot growth for the window against the prior window.

    ``limit`` caps the ranked depot list after ranking; totals, the
    monthly trend and the unattributed figures cover every depot.
    """
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000
    ):
        raise ValidationError("limit must be a whole number from 1 to 1000", code="bad_int")
    start, end = _ordered_window(starts_at, ends_at, _moment)
    if (end - start).days > MAX_WINDOW_DAYS:
        raise ValidationError("window must not exceed 3660 days", code="bad_window")
    try:
        prior_start = start - (end - start)
    except OverflowError:
        raise ValidationError(
            "prior window starts before the representable past", code="bad_window"
        ) from None
    window_days = Fraction(int((end - start).total_seconds()), SECONDS_PER_DAY)

    data = _load(store, prior_start, start, end)
    depots = data.depots
    stats = data.stats
    unattributed = data.unattributed
    fleet = data.fleet
    unrentable = data.unrentable
    by_month = data.by_month
    distinct_hires = data.distinct_hires
    distinct_customers = data.distinct_customers

    def booked_seconds(entry: dict[str, Any], period: int) -> int:
        per_asset: dict[int, list[tuple[datetime, datetime]]] = {}
        for asset_id, lo, hi in entry["booked_intervals"][period]:
            per_asset.setdefault(asset_id, []).append((lo, hi))
        return sum(_merged_seconds(intervals) for intervals in per_asset.values())

    totals_net = [
        sum(s["gross"][p] - s["credits"][p] for s in stats.values())
        + unattributed["gross"][p]
        - unattributed["credits"][p]
        for p in (0, 1)
    ]
    fleet_change = totals_net[1] - totals_net[0]

    entries: list[dict[str, Any]] = []
    for row in depots:
        depot_id = int(row["id"])
        entry = stats[depot_id]
        net = [entry["gross"][p] - entry["credits"][p] for p in (0, 1)]
        booked = [booked_seconds(entry, p) for p in (0, 1)]
        change = net[1] - net[0]
        revenue_share = [_share(net[p], totals_net[p]) for p in (0, 1)]
        reasons: list[str] = []
        if not row["active"]:
            reasons.append("inactive")
        if fleet[depot_id][1][0] == 0:
            reasons.append("no_fleet")
        if net[0] <= 0 < net[1]:
            reasons.append("new_revenue")
        if change < 0:
            reasons.append("revenue_declining")
        if fleet[depot_id][1][0] > fleet[depot_id][0][0]:
            reasons.append("fleet_growing")
        if booked[1] == 0 and fleet[depot_id][1][0] > 0:
            reasons.append("no_bookings")
        entries.append(
            {
                "depot_code": str(row["code"]),
                "depot_name": str(row["name"]),
                "active": bool(row["active"]),
                "band": _band(net[1], net[0]),
                "gross_cents": entry["gross"][1],
                "credits_cents": entry["credits"][1],
                "net_cents": net[1],
                "prior_gross_cents": entry["gross"][0],
                "prior_credits_cents": entry["credits"][0],
                "prior_net_cents": net[0],
                "net_change_cents": change,
                "net_growth_percent": _growth_percent(Fraction(net[1]), Fraction(net[0])),
                "annualised_growth_percent": _annualised(net[1], net[0], window_days),
                "contribution_percent": (
                    _two_decimals(Fraction(change * 100, fleet_change))
                    if fleet_change != 0
                    else None
                ),
                "revenue_share_percent": revenue_share[1],
                "prior_revenue_share_percent": revenue_share[0],
                "share_change_points": (
                    _two_decimals(
                        Fraction(net[1] * 100, totals_net[1])
                        - Fraction(net[0] * 100, totals_net[0])
                    )
                    if totals_net[0] > 0 and totals_net[1] > 0
                    else None
                ),
                "booked_seconds": booked[1],
                "booked_days": _two_decimals(Fraction(booked[1], SECONDS_PER_DAY)),
                "prior_booked_seconds": booked[0],
                "prior_booked_days": _two_decimals(Fraction(booked[0], SECONDS_PER_DAY)),
                "booked_growth_percent": _growth_percent(Fraction(booked[1]), Fraction(booked[0])),
                "hires": len(entry["hires"][1]),
                "prior_hires": len(entry["hires"][0]),
                "customers": len(entry["customers"][1]),
                "prior_customers": len(entry["customers"][0]),
                "rentable_asset_count": fleet[depot_id][1][0],
                "prior_rentable_asset_count": fleet[depot_id][0][0],
                "fleet_change": fleet[depot_id][1][0] - fleet[depot_id][0][0],
                "fleet_growth_percent": _growth_percent(
                    Fraction(fleet[depot_id][1][0]), Fraction(fleet[depot_id][0][0])
                ),
                "replacement_cents": fleet[depot_id][1][1],
                "prior_replacement_cents": fleet[depot_id][0][1],
                "unrentable_asset_count": unrentable[depot_id],
                "revenue_per_asset_cents": (
                    _two_decimals(Fraction(net[1], fleet[depot_id][1][0]))
                    if fleet[depot_id][1][0] > 0
                    else None
                ),
                "prior_revenue_per_asset_cents": (
                    _two_decimals(Fraction(net[0], fleet[depot_id][0][0]))
                    if fleet[depot_id][0][0] > 0
                    else None
                ),
                "reasons": reasons,
            }
        )
    entries.sort(key=lambda e: (-e["net_change_cents"], -e["net_cents"], e["depot_code"]))
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank

    band_counts = {
        name: sum(1 for e in entries if e["band"] == name)
        for name in (
            "surging",
            "growing",
            "steady",
            "shrinking",
            "collapsing",
            "new",
            "negative",
            "dormant",
        )
    }
    totals = {
        "depot_count": len(entries),
        "gross_cents": sum(e["gross_cents"] for e in entries) + unattributed["gross"][1],
        "credits_cents": sum(e["credits_cents"] for e in entries) + unattributed["credits"][1],
        "net_cents": totals_net[1],
        "prior_gross_cents": sum(e["prior_gross_cents"] for e in entries)
        + unattributed["gross"][0],
        "prior_credits_cents": sum(e["prior_credits_cents"] for e in entries)
        + unattributed["credits"][0],
        "prior_net_cents": totals_net[0],
        "net_change_cents": fleet_change,
        "net_growth_percent": _growth_percent(Fraction(totals_net[1]), Fraction(totals_net[0])),
        "annualised_growth_percent": _annualised(totals_net[1], totals_net[0], window_days),
        "unattributed_net_cents": unattributed["gross"][1] - unattributed["credits"][1],
        "prior_unattributed_net_cents": unattributed["gross"][0] - unattributed["credits"][0],
        "booked_seconds": sum(e["booked_seconds"] for e in entries),
        "prior_booked_seconds": sum(e["prior_booked_seconds"] for e in entries),
        "distinct_hires": len(distinct_hires[1]),
        "prior_distinct_hires": len(distinct_hires[0]),
        "distinct_customers": len(distinct_customers[1]),
        "prior_distinct_customers": len(distinct_customers[0]),
        "rentable_asset_count": sum(e["rentable_asset_count"] for e in entries),
        "prior_rentable_asset_count": sum(e["prior_rentable_asset_count"] for e in entries),
        "fastest_growing_depot_code": entries[0]["depot_code"] if entries else None,
        "band_counts": band_counts,
    }
    return {
        "starts_at": format_instant(start),
        "ends_at": format_instant(end),
        "prior_starts_at": format_instant(prior_start),
        "prior_ends_at": format_instant(start),
        "window_days": _two_decimals(window_days),
        "depots": entries[:limit] if limit is not None else entries,
        "totals": totals,
        "by_month": [
            {
                "month": name,
                "gross_cents": values[0],
                "credits_cents": values[1],
                "net_cents": values[0] - values[1],
                "charge_count": values[2],
            }
            for name, values in sorted(by_month.items())
        ],
    }


def depot_growth(
    store: Store, depot_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One depot's growth row, keeping its fleet rank."""
    code = require_code(depot_code, field="depot_code")
    report = growth_report(store, starts_at, ends_at)
    for entry in report["depots"]:
        if entry["depot_code"] == code:
            return {
                "starts_at": report["starts_at"],
                "ends_at": report["ends_at"],
                "prior_starts_at": report["prior_starts_at"],
                "depot": entry,
                "totals": report["totals"],
            }
    raise NotFoundError(f"depot {code} not found", code="depot_not_found")


def growth_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a report to one scalar row per depot for CSV/table."""
    depots = report.get("depots") if isinstance(report, Mapping) else None
    if not isinstance(depots, list) or not all(
        isinstance(entry, Mapping) and "depot_code" in entry for entry in depots
    ):
        raise ValidationError("report is not a depot growth report", code="bad_report")
    keys = (
        "rank",
        "depot_code",
        "band",
        "net_cents",
        "prior_net_cents",
        "net_change_cents",
        "net_growth_percent",
        "contribution_percent",
        "revenue_share_percent",
        "booked_days",
        "prior_booked_days",
        "hires",
        "prior_hires",
        "rentable_asset_count",
        "prior_rentable_asset_count",
    )
    return [
        {key: entry.get(key) for key in keys} | {"reasons": ";".join(entry.get("reasons", []))}
        for entry in depots
    ]
