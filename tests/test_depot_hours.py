"""Depot opening hours: boundaries, exceptions and delivery warnings."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest

from conftest import raises_code, seed_fleet
from kitward import depot_hours
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc

# NORTH: Mon-Thu 08:00-17:00, Fri split around lunch, Sat morning,
# Sun closed, Christmas Day closed, Christmas Eve morning only.
HOURS: dict[str, Any] = {
    "NORTH": {
        "weekly": {
            "monday": [["08:00", "17:00"]],
            "tuesday": [["08:00", "17:00"]],
            "wednesday": [["08:00", "17:00"]],
            "thursday": [["08:00", "17:00"]],
            "friday": [["08:00", "12:00"], ["13:00", "17:00"]],
            "saturday": [["09:00", "13:00"]],
            "sunday": [],
        },
        "exceptions": {
            "2026-12-25": [],
            "2026-12-24": [["08:00", "12:00"]],
        },
    }
}


def at(day: int, hour: int, minute: int = 0, second: int = 0) -> datetime:
    """February 2026: the 2nd is a Monday, the 7th Saturday, 8th Sunday."""
    return datetime(2026, 2, day, hour, minute, second, tzinfo=UTC)


@pytest.fixture()
def yard(store: Store) -> Store:
    seed_fleet(store)
    return store


def test_validate_normalises_and_counts_minutes() -> None:
    result = depot_hours.validate_hours(HOURS)
    assert result["depot_count"] == 1
    north = result["depots"]["NORTH"]
    # Mon-Thu 540 each, Fri 240 + 240, Sat 240, Sun 0.
    assert north["weekly_open_minutes"] == 2880
    assert north["weekly"]["friday"] == [["08:00", "12:00"], ["13:00", "17:00"]]
    assert north["weekly"]["sunday"] == []
    assert list(north["exceptions"]) == ["2026-12-24", "2026-12-25"]


def test_validate_merges_touching_and_fills_missing_days() -> None:
    result = depot_hours.validate_hours(
        {"NORTH": {"weekly": {"monday": [["12:00", "17:00"], ["08:00", "12:00"]]}}}
    )
    north = result["depots"]["NORTH"]
    assert north["weekly"]["monday"] == [["08:00", "17:00"]]
    assert north["weekly"]["tuesday"] == []
    assert north["exceptions"] == {}
    assert north["weekly_open_minutes"] == 540


def test_open_boundaries_are_half_open(yard: Store) -> None:
    before = depot_hours.check_open(yard, HOURS, "NORTH", at(2, 7, 59, 59))
    assert before["open"] is False
    assert before["reason"] == "outside_hours"
    assert before["next_opening_at"] == "2026-02-02T08:00:00Z"
    assert before["seconds_until_opening"] == 1

    opening = depot_hours.check_open(yard, HOURS, "NORTH", at(2, 8))
    assert opening["open"] is True
    assert opening["reason"] == "open"
    assert opening["opens_at"] == "2026-02-02T08:00:00Z"
    assert opening["closes_at"] == "2026-02-02T17:00:00Z"
    assert opening["seconds_until_close"] == 9 * 3600
    assert opening["next_opening_at"] is None

    last_second = depot_hours.check_open(yard, HOURS, "NORTH", at(2, 16, 59, 59))
    assert last_second["open"] is True
    assert last_second["seconds_until_close"] == 1

    closing = depot_hours.check_open(yard, HOURS, "NORTH", at(2, 17))
    assert closing["open"] is False
    assert closing["next_opening_at"] == "2026-02-03T08:00:00Z"
    assert closing["seconds_until_opening"] == 15 * 3600


def test_split_shift_lunch_gap(yard: Store) -> None:
    lunch = depot_hours.check_open(yard, HOURS, "NORTH", at(6, 12, 30))
    assert lunch["open"] is False
    assert lunch["reason"] == "outside_hours"
    assert lunch["next_opening_at"] == "2026-02-06T13:00:00Z"
    assert lunch["seconds_until_opening"] == 1800
    afternoon = depot_hours.check_open(yard, HOURS, "NORTH", at(6, 13))
    assert afternoon["open"] is True
    assert afternoon["closes_at"] == "2026-02-06T17:00:00Z"


def test_weekend_and_exceptions(yard: Store) -> None:
    saturday = depot_hours.check_open(yard, HOURS, "NORTH", at(7, 9))
    assert saturday["open"] is True
    assert saturday["closes_at"] == "2026-02-07T13:00:00Z"

    sunday = depot_hours.check_open(yard, HOURS, "NORTH", at(8, 10))
    assert sunday["open"] is False
    assert sunday["reason"] == "closed_day"
    assert sunday["exception_day"] is False
    assert sunday["next_opening_at"] == "2026-02-09T08:00:00Z"

    christmas = depot_hours.check_open(yard, HOURS, "NORTH", datetime(2026, 12, 25, 10, tzinfo=UTC))
    assert christmas["open"] is False
    assert christmas["reason"] == "closed_exception"
    assert christmas["exception_day"] is True
    # Sat 26th 09:00 is the next opening after the holiday.
    assert christmas["next_opening_at"] == "2026-12-26T09:00:00Z"

    eve = depot_hours.check_open(yard, HOURS, "NORTH", datetime(2026, 12, 24, 13, tzinfo=UTC))
    assert eve["open"] is False
    assert eve["reason"] == "outside_hours"
    assert eve["exception_day"] is True
    assert eve["next_opening_at"] == "2026-12-26T09:00:00Z"


def test_next_opening_open_closed_and_never(yard: Store) -> None:
    while_open = depot_hours.next_opening(yard, HOURS, "NORTH", at(2, 10))
    assert while_open["open"] is True
    assert while_open["next_opening_at"] is None
    assert while_open["closes_at"] == "2026-02-02T17:00:00Z"

    never = depot_hours.next_opening(yard, {"NORTH": {"weekly": {}}}, "NORTH", at(2, 10))
    assert never["open"] is False
    assert never["reason"] == "closed_day"
    assert never["next_opening_at"] is None
    assert never["seconds_until_opening"] is None
    assert never["search_horizon_days"] == 371


def test_midnight_close(yard: Store) -> None:
    hours = {"NORTH": {"weekly": {"monday": [["20:00", "24:00"]]}}}
    late = depot_hours.check_open(yard, hours, "NORTH", at(2, 23, 59, 59))
    assert late["open"] is True
    assert late["closes_at"] == "2026-02-03T00:00:00Z"
    assert late["seconds_until_close"] == 1


def test_offset_instant_and_fractional_refusal(yard: Store) -> None:
    # 10:00 at +02:00 is 08:00 UTC, the opening instant.
    result = depot_hours.check_open(yard, HOURS, "NORTH", "2026-02-02T10:00:00+02:00")
    assert result["open"] is True
    assert result["at"] == "2026-02-02T08:00:00Z"
    with raises_code(ValidationError, "bad_time"):
        depot_hours.check_open(yard, HOURS, "NORTH", "2026-02-02T08:00:00.500Z")
    with raises_code(ValidationError, "bad_time"):
        depot_hours.check_open(yard, HOURS, "NORTH", at(2, 8) + timedelta(microseconds=1))
    with raises_code(ValidationError, "bad_time"):
        depot_hours.check_open(yard, HOURS, "NORTH", datetime(2026, 2, 2, 8))


def test_unknown_unconfigured_and_inactive(yard: Store) -> None:
    with raises_code(NotFoundError, "depot_not_found"):
        depot_hours.check_open(yard, HOURS, "EAST", at(2, 10))
    with raises_code(ValidationError, "hours_not_configured"):
        depot_hours.check_open(yard, HOURS, "SOUTH", at(2, 10))
    with raises_code(NotFoundError, "depot_not_found"):
        depot_hours.check_open(
            yard, {"EAST": {"weekly": {"monday": [["08:00", "17:00"]]}}}, "NORTH", at(2, 10)
        )
    with yard.transaction() as conn:
        conn.execute("UPDATE depots SET active = 0 WHERE code = 'NORTH'")
    inactive = depot_hours.check_open(yard, HOURS, "NORTH", at(2, 10))
    assert inactive["open"] is False
    assert inactive["reason"] == "depot_inactive"
    assert inactive["depot_active"] is False


def test_day_schedule_exact(yard: Store) -> None:
    friday = depot_hours.day_schedule(yard, HOURS, "NORTH", date(2026, 2, 6))
    assert friday["weekday"] == "friday"
    assert friday["exception_day"] is False
    assert friday["open_minutes"] == 480
    assert friday["intervals"] == [
        {
            "opens": "08:00",
            "closes": "12:00",
            "opens_at": "2026-02-06T08:00:00Z",
            "closes_at": "2026-02-06T12:00:00Z",
            "minutes": 240,
        },
        {
            "opens": "13:00",
            "closes": "17:00",
            "opens_at": "2026-02-06T13:00:00Z",
            "closes_at": "2026-02-06T17:00:00Z",
            "minutes": 240,
        },
    ]
    holiday = depot_hours.day_schedule(yard, HOURS, "NORTH", "2026-12-25")
    assert holiday["exception_day"] is True
    assert holiday["intervals"] == []
    assert holiday["open_minutes"] == 0


def test_all_depot_statuses(yard: Store) -> None:
    result = depot_hours.all_depot_statuses(yard, HOURS, at(2, 10))
    assert result["open_count"] == 1
    assert result["closed_count"] == 1
    assert result["unconfigured_count"] == 1
    by_code = {row["depot_code"]: row for row in result["depots"]}
    assert by_code["NORTH"]["open"] is True
    assert by_code["SOUTH"]["reason"] == "hours_not_configured"


@pytest.mark.parametrize(
    ("hours", "code"),
    [
        ([], "bad_hours"),
        ({"NORTH": []}, "bad_hours"),
        ({"NORTH": {"weekly": [], "extra": 1}}, "unknown_field"),
        ({"NORTH": {}}, "bad_hours"),
        ({"NORTH": {"weekly": {"funday": []}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": "08:00-17:00"}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": [["8:00", "17:00"]]}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": [["08:00", "25:00"]]}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": [["24:00", "24:00"]]}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": [["17:00", "08:00"]]}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": [["08:00", "08:00"]]}}}, "bad_hours"),
        (
            {"NORTH": {"weekly": {"monday": [["08:00", "12:00"], ["11:00", "17:00"]]}}},
            "hours_overlap",
        ),
        ({"NORTH": {"weekly": {}, "exceptions": {"2026-02-30": []}}}, "bad_date"),
        ({"NORTH": {"weekly": {}, "exceptions": []}}, "bad_hours"),
        ({"bad code!": {"weekly": {}}}, "bad_code"),
    ],
)
def test_bad_schedule_matrix(hours: Any, code: str) -> None:
    with raises_code(ValidationError, code):
        depot_hours.validate_hours(hours)


def make_job(
    store: Store,
    asset_id: int,
    scheduled_at: str,
    *,
    kind: str = "delivery",
    status: str = "scheduled",
) -> int:
    """One rental over one asset with one delivery job, by raw SQL."""
    with store.transaction() as conn:
        reservation = conn.execute(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (1, '2026-02-02T08:00:00Z', '2026-02-05T09:00:00Z', 'fulfilled', "
            "'2026-01-01T00:00:00Z')"
        )
        reservation_id = int(reservation.lastrowid or 0)
        conn.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, "
            "daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 50000)",
            (reservation_id, asset_id),
        )
        rental = conn.execute(
            "INSERT INTO rentals(reservation_id, checked_out_at, due_at, status, "
            "created_at) VALUES (?, '2026-02-02T08:00:00Z', '2026-02-05T09:00:00Z', "
            "'out', '2026-01-01T00:00:00Z')",
            (reservation_id,),
        )
        rental_id = int(rental.lastrowid or 0)
        job = conn.execute(
            "INSERT INTO deliveries(rental_id, kind, address, scheduled_at, status, "
            "fee_cents, created_at) VALUES (?, ?, '14 Quarry Road', ?, ?, 1000, "
            "'2026-01-01T00:00:00Z')",
            (rental_id, kind, scheduled_at, status),
        )
    return int(job.lastrowid or 0)


def seed_warning_day(store: Store) -> dict[str, int]:
    """Monday 2026-02-02 jobs against NORTH hours (GEN-1 is NORTH)."""
    return {
        "early": make_job(store, 1, "2026-02-02T07:30:00Z"),
        "fine": make_job(store, 1, "2026-02-02T10:00:00Z"),
        "edge": make_job(store, 1, "2026-02-02T15:59:59Z", kind="collection"),
        "soon": make_job(store, 1, "2026-02-02T16:00:00Z"),
        "at_close": make_job(store, 1, "2026-02-02T17:00:00Z"),
        "south": make_job(store, 3, "2026-02-02T10:00:00Z"),  # DRILL-1 is SOUTH
        "done": make_job(store, 1, "2026-02-02T07:00:00Z", status="done"),
        "cancelled": make_job(store, 1, "2026-02-02T07:15:00Z", status="cancelled"),
    }


def test_delivery_warnings_exact(yard: Store) -> None:
    ids = seed_warning_day(yard)
    result = depot_hours.delivery_warnings(yard, HOURS, date(2026, 2, 2))
    assert result["checked_jobs"] == 6
    assert result["excluded_by_status"] == {"cancelled": 1, "done": 1}
    assert result["warning_count"] == 4
    by_id = {warning["delivery_id"]: warning for warning in result["warnings"]}
    assert set(by_id) == {ids["early"], ids["soon"], ids["at_close"], ids["south"]}
    assert by_id[ids["early"]]["reason"] == "outside_hours"
    assert by_id[ids["early"]]["next_opening_at"] == "2026-02-02T08:00:00Z"
    assert by_id[ids["early"]]["depot_code"] == "NORTH"
    # Exactly one lead-hour before closing still warns; 15:59:59 does not.
    assert by_id[ids["soon"]]["reason"] == "closes_soon"
    assert by_id[ids["soon"]]["closes_at"] == "2026-02-02T17:00:00Z"
    assert by_id[ids["at_close"]]["reason"] == "outside_hours"
    assert by_id[ids["at_close"]]["next_opening_at"] == "2026-02-03T08:00:00Z"
    assert by_id[ids["south"]]["reason"] == "hours_not_configured"
    assert by_id[ids["south"]]["depot_code"] == "SOUTH"


def test_delivery_warnings_lead_and_depot_filter(yard: Store) -> None:
    ids = seed_warning_day(yard)
    no_lead = depot_hours.delivery_warnings(
        yard, HOURS, "2026-02-02", depot_code="NORTH", closing_lead_minutes=0
    )
    assert no_lead["checked_jobs"] == 5
    assert {w["delivery_id"] for w in no_lead["warnings"]} == {ids["early"], ids["at_close"]}
    with raises_code(ValidationError, "bad_int"):
        depot_hours.delivery_warnings(yard, HOURS, "2026-02-02", closing_lead_minutes=-1)
    with raises_code(NotFoundError, "depot_not_found"):
        depot_hours.delivery_warnings(yard, HOURS, "2026-02-02", depot_code="EAST")


def test_reads_write_nothing(yard: Store) -> None:
    seed_warning_day(yard)
    before = yard.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    depot_hours.check_open(yard, HOURS, "NORTH", at(2, 10))
    depot_hours.all_depot_statuses(yard, HOURS, at(2, 10))
    depot_hours.delivery_warnings(yard, HOURS, date(2026, 2, 2))
    after = yard.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None and after is not None
    assert after["n"] == before["n"]
