"""Fleet renewal schedule: when the fleet falls due, year by year.

Replacement scoring ranks individual assets by wear; this is the
capital calendar beside it. Every rentable asset has a renewal due
instant -- its in-service instant (the register ``created_at``, the
same instant depreciation and replacement scoring use) plus a
planning life of ``life_years`` 365-day years -- and the report lays
those due instants over the next ``horizon_years`` years so the
money can be budgeted before it lands.

Buckets are exact and partition the rentable fleet: ``overdue``
(due at or before ``as_of`` -- the backlog already owed), one bucket
per horizon year (due in the half-open span after ``as_of``), and
``beyond_horizon``. Each schedule row carries its asset count,
replacement cents at register prices, share of the fleet, and the
cumulative count and cents, so the schedule reconciles to the fleet
total to the cent. The annualised budget spreads the overdue
backlog plus everything due inside the horizon evenly over the
horizon years -- a planning average, stated as such, never a
promise that any single year costs that much; the peak year beside
it shows how uneven the real schedule is.

Retired and lost assets are excluded and counted with their
replacement value: renewing them is a disposal decision, not a
schedule entry. Assets registered after ``as_of`` did not exist yet
and are excluded and counted separately, so a past ``as_of``
reproduces that day's schedule against today's register homes.
Depot and category rollups are zero-filled from the register and
reconcile with the fleet on counts and cents. Percentages and
averages are exact rationals rounded half-up to two decimals only
for presentation; bucket and flag decisions use exact values.
Read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import scoped_assets as _scoped_assets
from kitward.errors import NotFoundError, ValidationError
from kitward.fleet_renewal_support import RENTABLE as _RENTABLE
from kitward.fleet_renewal_support import SECONDS_PER_DAY as _SECONDS_PER_DAY
from kitward.fleet_renewal_support import Instant
from kitward.fleet_renewal_support import asset_entry as _asset_entry
from kitward.fleet_renewal_support import checked_int as _checked_int
from kitward.fleet_renewal_support import checked_limit as _checked_limit
from kitward.fleet_renewal_support import evaluation_instant as _evaluation_instant
from kitward.fleet_renewal_support import percent as _percent
from kitward.fleet_renewal_support import require_registered as _require_registered
from kitward.fleet_renewal_support import rollup as _rollup
from kitward.fleet_renewal_support import rounded as _rounded
from kitward.fleet_renewal_support import schedule as _schedule
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_code

__all__ = ["Instant", "asset_renewal", "renewal_report", "renewal_rows"]


def renewal_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    life_years: int = 10,
    horizon_years: int = 5,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """The renewal schedule at ``as_of``, soonest due first.

    ``limit`` caps the ranked asset list only; the schedule, rollups
    and totals always cover the whole (filtered) fleet.
    """
    moment = _evaluation_instant(as_of)
    life = _checked_int(life_years, field="life_years", minimum=1, maximum=50)
    horizon = _checked_int(horizon_years, field="horizon_years", minimum=1, maximum=30)
    cap = _checked_limit(limit)
    depot = (
        _require_registered(store, "depots", depot_code, field="depot_code")
        if depot_code is not None
        else None
    )
    category = (
        _require_registered(store, "categories", category_code, field="category_code")
        if category_code is not None
        else None
    )

    entries: list[dict[str, Any]] = []
    excluded_retired = 0
    excluded_retired_cents = 0
    excluded_future = 0
    for row in _scoped_assets(
        store,
        "a.code, a.status, a.replacement_cents, "
        "a.daily_rate_cents, a.created_at, d.code AS depot_code, "
        "c.code AS category_code",
        depot,
        category,
    ):
        if parse_instant(str(row["created_at"]), field="created_at") > moment:
            excluded_future += 1
            continue
        if str(row["status"]) not in _RENTABLE:
            excluded_retired += 1
            excluded_retired_cents += int(row["replacement_cents"])
            continue
        entries.append(_asset_entry(row, moment, life, horizon))
    entries.sort(
        key=lambda entry: (
            entry["_due_at"],
            -int(entry["replacement_cents"]),
            str(entry["asset_code"]),
        )
    )
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank

    fleet_cents = sum(int(entry["replacement_cents"]) for entry in entries)
    schedule = _schedule(entries, horizon, fleet_cents)
    overdue = schedule[0]
    within_rows = schedule[1:-1]
    beyond = schedule[-1]
    due_cents = int(overdue["replacement_cents"]) + sum(
        int(row["replacement_cents"]) for row in within_rows
    )
    due_count = int(overdue["asset_count"]) + sum(int(row["asset_count"]) for row in within_rows)
    peak = max(schedule[:-1], key=lambda row: int(row["replacement_cents"]))
    annualised = Fraction(due_cents, horizon)
    remaining = [
        Fraction(int((entry["_due_at"] - moment).total_seconds()), _SECONDS_PER_DAY)
        for entry in entries
    ]
    weighted = (
        sum(
            (
                Fraction(int(entry["replacement_cents"]))
                * Fraction(int((entry["_due_at"] - moment).total_seconds()), _SECONDS_PER_DAY)
                for entry in entries
            ),
            Fraction(0),
        )
        / fleet_cents
        if fleet_cents > 0
        else None
    )
    flags = []
    if int(overdue["asset_count"]) > 0:
        flags.append("overdue_backlog")
    if due_cents > 0 and int(peak["replacement_cents"]) * 2 > due_cents:
        flags.append("renewal_concentrated")
    if entries and due_count == len(entries):
        flags.append("whole_fleet_due_within_horizon")
    if not entries:
        flags.append("no_rentable_fleet")

    listed = entries if cap is None else entries[:cap]
    assets = [{key: value for key, value in entry.items() if key != "_due_at"} for entry in listed]
    return {
        "as_of": format_instant(moment),
        "life_years": life,
        "horizon_years": horizon,
        "depot_code": depot,
        "category_code": category,
        "assets": assets,
        "schedule": schedule,
        "by_depot": _rollup(store, "depots", "depot_code", entries),
        "by_category": _rollup(store, "categories", "category_code", entries),
        "totals": {
            "asset_count": len(entries),
            "replacement_cents": fleet_cents,
            "overdue_count": int(overdue["asset_count"]),
            "overdue_cents": int(overdue["replacement_cents"]),
            "due_within_horizon_count": due_count - int(overdue["asset_count"]),
            "due_within_horizon_cents": due_cents - int(overdue["replacement_cents"]),
            "beyond_horizon_count": int(beyond["asset_count"]),
            "beyond_horizon_cents": int(beyond["replacement_cents"]),
            "due_total_cents": due_cents,
            "due_share_percent": _percent(due_cents, fleet_cents),
            "annualised_budget_cents": _rounded(annualised),
            "peak_bucket": peak["bucket"] if int(peak["replacement_cents"]) > 0 else None,
            "peak_cents": int(peak["replacement_cents"]),
            "mean_remaining_days": (
                _rounded(sum(remaining, Fraction(0)) / len(remaining)) if remaining else None
            ),
            "value_weighted_remaining_days": _rounded(weighted) if weighted is not None else None,
            "excluded_retired_count": excluded_retired,
            "excluded_retired_cents": excluded_retired_cents,
            "excluded_not_in_service": excluded_future,
        },
        "flags": flags,
    }


def asset_renewal(
    store: Store,
    asset_code: str,
    *,
    as_of: Instant | None = None,
    life_years: int = 10,
    horizon_years: int = 5,
) -> dict[str, Any]:
    """One asset's renewal entry, keeping its fleet rank.

    Retired and lost assets answer with rank ``None`` and their due
    instant still shown; unknown codes and assets not yet in service
    refuse typed.
    """
    code = require_code(asset_code, field="asset_code")
    report = renewal_report(store, as_of=as_of, life_years=life_years, horizon_years=horizon_years)
    for entry in report["assets"]:
        if entry["asset_code"] == code:
            return {"as_of": report["as_of"], **entry}
    row = store.fetch_one(
        "SELECT a.status, a.replacement_cents, a.daily_rate_cents, a.created_at, "
        "d.code AS depot_code, c.code AS category_code "
        "FROM assets a JOIN depots d ON d.id = a.depot_id "
        "JOIN categories c ON c.id = a.category_id WHERE a.code = ?",
        (code,),
    )
    if row is None:
        raise NotFoundError(f"no asset with code {code!r}", code="asset_not_found")
    moment = _evaluation_instant(as_of)
    if parse_instant(str(row["created_at"]), field="created_at") > moment:
        raise ValidationError(
            f"asset {code!r} entered service after {report['as_of']}", code="bad_time"
        )
    entry = _asset_entry(
        {**row, "code": code}, moment, report["life_years"], report["horizon_years"]
    )
    entry.pop("_due_at")
    return {"as_of": report["as_of"], "rank": None, **entry}


def renewal_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flat schedule rows for CSV/table rendering."""
    schedule = report.get("schedule") if isinstance(report, Mapping) else None
    if not isinstance(schedule, list) or any(
        not isinstance(row, Mapping) or "bucket" not in row for row in schedule
    ):
        raise ValidationError("report is not a fleet renewal report", code="bad_report")
    return [
        {
            "bucket": row["bucket"],
            "asset_count": row["asset_count"],
            "replacement_cents": row["replacement_cents"],
            "share_percent": row["share_percent"],
            "cumulative_count": row["cumulative_count"],
            "cumulative_cents": row["cumulative_cents"],
            "cumulative_share_percent": row["cumulative_share_percent"],
        }
        for row in schedule
    ]
