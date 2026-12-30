"""Depot staffing demand: caller inputs and counted counter tasks.

The validation and loading layer under ``depot_staffing``: standard
handling minutes with caller overrides, the caller headcount
mapping, whole-second window bounds, and the counted tasks each
depot (and the fleet) accumulated in the window. Attribution is by
the asset's current home depot, so a cross-depot job counts once
in each depot it touched. Read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward import markers
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.trend_support import percent as percent
from kitward.validation import require_code

Instant = datetime | str
SECONDS_PER_DAY, MAX_WINDOW_DAYS, MAX_STAFF = 86_400, 3_660, 100_000

# Standard handling minutes per counter task, keyed by task name.
DEFAULT_HANDLING_MINUTES: dict[str, int] = {
    "checkout_lines": 20,
    "return_lines": 25,
    "deliveries_done": 60,
    "collections_done": 60,
    "maintenance_done": 120,
    "inspections": 30,
    "transfers_in": 30,
    "transfers_out": 30,
}
TASK_KEYS: tuple[str, ...] = tuple(DEFAULT_HANDLING_MINUTES)
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def ceil(value: Fraction) -> int:
    """Smallest whole number at or above an exact fraction."""
    return -(-value.numerator // value.denominator)


def moment(value: Instant, *, field: str) -> datetime:
    """A whole-second instant; fractional or offset-less refused."""
    if isinstance(value, str) and "." in value:
        raise ValidationError(f"{field} must be a whole second", code="bad_time")
    if isinstance(value, datetime) and value.utcoffset() is None:
        raise ValidationError(f"{field} must carry a UTC offset", code="bad_time")
    return markers.stored_moment(value, field=field)


def checked_int(value: Any, field: str, minimum: int, maximum: int) -> int:
    """A bounded whole number; the value itself is never rendered."""
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValidationError(
            f"{field} must be a whole number from {minimum} to {maximum}", code="bad_int"
        )
    return value


def validate_staff(store: Store, staff: Mapping[str, int] | None) -> dict[str, int]:
    """Normalise the caller headcount mapping; stores nothing."""
    if staff is None:
        return {}
    if not isinstance(staff, Mapping):
        raise ValidationError("staff must map depot codes to headcounts", code="bad_staffing")
    normalised: dict[str, int] = {}
    for depot_code, headcount in staff.items():
        depot = require_code(depot_code, field="depot code")
        if depot in normalised:
            raise ValidationError(f"staff lists depot {depot!r} twice", code="duplicate_depot")
        normalised[depot] = checked_int(headcount, f"staff for {depot}", 0, MAX_STAFF)
    known = {str(row["code"]) for row in store.fetch_all("SELECT code FROM depots")}
    unknown = sorted(set(normalised) - known)
    if unknown:
        names = ", ".join(repr(code) for code in unknown)
        raise NotFoundError(f"no depot with code {names}", code="depot_not_found")
    return normalised


def validate_handling(overrides: Mapping[str, int] | None) -> dict[str, int]:
    """Default handling minutes with caller overrides applied."""
    handling = dict(DEFAULT_HANDLING_MINUTES)
    if overrides is None:
        return handling
    if not isinstance(overrides, Mapping):
        raise ValidationError("handling_minutes must map tasks to minutes", code="bad_staffing")
    for task, minutes in overrides.items():
        if task not in handling:
            raise ValidationError(f"unknown staffing task {task!r}", code="bad_staffing")
        handling[task] = checked_int(minutes, f"handling minutes for {task}", 0, 1_440)
    return handling


def events(store: Store, start: str, end: str) -> list[tuple[str, str, str]]:
    """(depot code, task, instant) for every counter task in window."""
    rows = store.fetch_all(
        "SELECT d.code AS depot_code, ev.task AS task, ev.at AS at FROM ("
        "SELECT reservation_id, 'checkout_lines' AS task, checked_out_at AS at FROM rentals "
        "WHERE checked_out_at >= ? AND checked_out_at < ? UNION ALL "
        "SELECT reservation_id, 'return_lines', returned_at FROM rentals "
        "WHERE returned_at >= ? AND returned_at < ?) ev "
        "JOIN reservation_lines rl ON rl.reservation_id = ev.reservation_id "
        "JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id UNION ALL "
        "SELECT depot_code, task, at FROM ("
        "SELECT DISTINCT dv.id AS job_id, d.code AS depot_code, "
        "CASE dv.kind WHEN 'delivery' THEN 'deliveries_done' "
        "ELSE 'collections_done' END AS task, dv.completed_at AS at "
        "FROM deliveries dv JOIN rentals rt ON rt.id = dv.rental_id "
        "JOIN reservation_lines rl ON rl.reservation_id = rt.reservation_id "
        "JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id "
        "WHERE dv.status = 'done' AND dv.completed_at >= ? AND dv.completed_at < ?) "
        "UNION ALL "
        "SELECT d.code, 'maintenance_done', mo.starts_at FROM maintenance_orders mo "
        "JOIN assets a ON a.id = mo.asset_id JOIN depots d ON d.id = a.depot_id "
        "WHERE mo.status = 'done' AND mo.starts_at >= ? AND mo.starts_at < ? UNION ALL "
        "SELECT d.code, 'inspections', i.created_at FROM inspections i "
        "JOIN assets a ON a.id = i.asset_id JOIN depots d ON d.id = a.depot_id "
        "WHERE i.created_at >= ? AND i.created_at < ? UNION ALL "
        "SELECT t.code, 'transfers_in', tr.starts_at FROM transfers tr "
        "JOIN depots t ON t.id = tr.to_depot_id "
        "WHERE tr.status = 'received' AND tr.starts_at >= ? AND tr.starts_at < ? UNION ALL "
        "SELECT f.code, 'transfers_out', tr.starts_at FROM transfers tr "
        "JOIN depots f ON f.id = tr.from_depot_id "
        "WHERE tr.status = 'received' AND tr.starts_at >= ? AND tr.starts_at < ?",
        (start, end) * 7,
    )
    return [(str(r["depot_code"]), str(r["task"]), str(r["at"])) for r in rows]


def distinct_jobs(store: Store, start: str, end: str) -> tuple[int, int]:
    """Distinct done deliveries/collections, however many depots touched."""
    row = store.fetch_one(
        "SELECT (SELECT COUNT(*) FROM deliveries WHERE status = 'done' "
        "AND kind = 'delivery' AND completed_at >= ? AND completed_at < ?) AS deliveries, "
        "(SELECT COUNT(*) FROM deliveries WHERE status = 'done' "
        "AND kind = 'collection' AND completed_at >= ? AND completed_at < ?) AS collections",
        (start, end) * 2,
    )
    assert row is not None
    return int(row["deliveries"]), int(row["collections"])


class Demand:
    """One depot's (or the fleet's) counted tasks and demand buckets."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = dict.fromkeys(TASK_KEYS, 0)
        self.by_date: dict[str, int] = {}
        self.by_hour: dict[str, int] = {}
        self.by_weekday: list[int] = [0] * 7

    def add(self, task: str, at: str, minutes: int) -> None:
        self.counts[task] += 1
        self.by_date[at[:10]] = self.by_date.get(at[:10], 0) + minutes
        self.by_hour[at[:13]] = self.by_hour.get(at[:13], 0) + minutes
        day = datetime.strptime(at[:10], "%Y-%m-%d")
        self.by_weekday[day.weekday()] += minutes

    def demand_minutes(self, handling: Mapping[str, int]) -> int:
        return sum(self.counts[task] * handling[task] for task in TASK_KEYS)


def peak(buckets: Mapping[str, int]) -> tuple[str | None, int]:
    """Busiest bucket, ties to the earliest; empty reads (None, 0)."""
    if not buckets:
        return None, 0
    label = max(sorted(buckets), key=lambda key: buckets[key])
    return label, buckets[label]
