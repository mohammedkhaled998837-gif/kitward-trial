"""Support layer for the fleet renewal schedule.

Boundary checks, exact presentation, per-asset renewal entries, the
bucket schedule and the depot/category rollups live here; the report
assembly in :mod:`kitward.fleet_renewal` composes them.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import evaluation_instant as evaluation_instant
from kitward.asset_report_support import require_registered as require_registered
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

Instant = datetime | str

SECONDS_PER_DAY = 86_400
DAYS_PER_YEAR = 365
RENTABLE = ("available", "maintenance")


def checked_int(value: int, *, field: str, minimum: int, maximum: int) -> int:
    # Hand-checked so an absurd digit count is refused without ever
    # rendering the offending value into the error message.
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(
            f"{field} must be a whole number from {minimum} to {maximum}",
            code="bad_int",
        )
    if not minimum <= value <= maximum:
        raise ValidationError(
            f"{field} must be a whole number from {minimum} to {maximum}",
            code="bad_int",
        )
    return value


def bucket(remaining_seconds: int, horizon_years: int) -> str:
    if remaining_seconds <= 0:
        return "overdue"
    year_seconds = DAYS_PER_YEAR * SECONDS_PER_DAY
    for year in range(1, horizon_years + 1):
        if remaining_seconds <= year * year_seconds:
            return f"year_{year}"
    return "beyond_horizon"


def asset_entry(
    row: dict[str, Any],
    as_of: datetime,
    life_years: int,
    horizon_years: int,
) -> dict[str, Any]:
    in_service = parse_instant(str(row["created_at"]), field="created_at")
    life = timedelta(days=life_years * DAYS_PER_YEAR)
    due_at = in_service + life
    age_seconds = int((as_of - in_service).total_seconds())
    remaining_seconds = int((due_at - as_of).total_seconds())
    entry_bucket = bucket(remaining_seconds, horizon_years)
    reasons = []
    if entry_bucket == "overdue":
        reasons.append("past_planning_life")
    elif entry_bucket == "year_1":
        reasons.append("due_within_a_year")
    if str(row["status"]) == "maintenance":
        reasons.append("in_maintenance")
    return {
        "asset_code": row["code"],
        "depot_code": row["depot_code"],
        "category_code": row["category_code"],
        "status": row["status"],
        "in_service_at": format_instant(in_service),
        "renewal_due_at": format_instant(due_at),
        "renewal_year": due_at.year,
        "age_days": age_seconds // SECONDS_PER_DAY,
        "remaining_days": rounded(Fraction(remaining_seconds, SECONDS_PER_DAY)),
        "life_consumed_percent": rounded(
            Fraction(age_seconds * 100, life_years * DAYS_PER_YEAR * SECONDS_PER_DAY)
        ),
        "bucket": entry_bucket,
        "replacement_cents": int(row["replacement_cents"]),
        "daily_rate_cents": int(row["daily_rate_cents"]),
        "reasons": reasons,
        "_due_at": due_at,
    }


def schedule(
    entries: list[dict[str, Any]], horizon_years: int, fleet_cents: int
) -> list[dict[str, Any]]:
    names = ["overdue"] + [f"year_{year}" for year in range(1, horizon_years + 1)]
    names.append("beyond_horizon")
    rows = []
    cumulative_count = 0
    cumulative_cents = 0
    for name in names:
        group = [entry for entry in entries if entry["bucket"] == name]
        cents = sum(int(entry["replacement_cents"]) for entry in group)
        cumulative_count += len(group)
        cumulative_cents += cents
        rows.append(
            {
                "bucket": name,
                "asset_count": len(group),
                "replacement_cents": cents,
                "share_percent": percent(cents, fleet_cents),
                "cumulative_count": cumulative_count,
                "cumulative_cents": cumulative_cents,
                "cumulative_share_percent": percent(cumulative_cents, fleet_cents),
                "asset_codes": [entry["asset_code"] for entry in group],
            }
        )
    return rows


def rollup(
    store: Store,
    table: str,
    key: str,
    entries: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    rows = []
    for registered in store.fetch_all(f"SELECT code FROM {table} ORDER BY code"):  # noqa: S608
        code = str(registered["code"])
        group = [entry for entry in entries if entry[key] == code]
        overdue = [entry for entry in group if entry["bucket"] == "overdue"]
        within = [
            entry
            for entry in group
            if entry["bucket"] != "overdue" and entry["bucket"] != "beyond_horizon"
        ]
        rows.append(
            {
                key: code,
                "asset_count": len(group),
                "replacement_cents": sum(int(entry["replacement_cents"]) for entry in group),
                "overdue_count": len(overdue),
                "overdue_cents": sum(int(entry["replacement_cents"]) for entry in overdue),
                "due_within_horizon_count": len(within),
                "due_within_horizon_cents": sum(
                    int(entry["replacement_cents"]) for entry in within
                ),
            }
        )
    rows.sort(key=lambda row: (-int(str(row["overdue_cents"])), str(row[key])))
    return rows
