"""Per-asset month calendar: grid data, exact counts, text rendering."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import raises_code, seed_fleet
from kitward.asset_reservations_calendar import asset_month_calendar, render_month_calendar
from kitward.calendar_report import asset_calendar
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc


def _at(year: int, month: int, day: int, hour: int = 0) -> datetime:
    return datetime(year, month, day, hour, tzinfo=UTC)


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def add_reservation(
    store: Store, asset_id: int, starts: datetime, ends: datetime, status: str
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
        "VALUES (1, ?, ?, ?, '2026-01-01T00:00:00Z')",
        (_stamp(starts), _stamp(ends), status),
    )
    reservation_id = int(cursor.lastrowid or 0)
    store.connection.execute(
        "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
        "deposit_cents) VALUES (?, ?, 10000, 50000)",
        (reservation_id, asset_id),
    )
    return reservation_id


def add_maintenance(
    store: Store, asset_id: int, starts: datetime, ends: datetime, status: str
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
        "created_at) VALUES (?, 'service', ?, ?, ?, '2026-01-01T00:00:00Z')",
        (asset_id, _stamp(starts), _stamp(ends), status),
    )
    return int(cursor.lastrowid or 0)


def add_transfer(store: Store, asset_id: int, starts: datetime, ends: datetime, status: str) -> int:
    cursor = store.connection.execute(
        "INSERT INTO transfers(asset_id, from_depot_id, to_depot_id, starts_at, "
        "ends_at, status, created_at) VALUES (?, 1, 2, ?, ?, ?, '2026-01-01T00:00:00Z')",
        (asset_id, _stamp(starts), _stamp(ends), status),
    )
    return int(cursor.lastrowid or 0)


def seed_february(store: Store) -> tuple[int, int, int]:
    seed_fleet(store)
    booking = add_reservation(store, 1, _at(2026, 2, 3, 9), _at(2026, 2, 5, 9), "confirmed")
    service = add_maintenance(store, 1, _at(2026, 2, 5, 9), _at(2026, 2, 6, 12), "scheduled")
    move = add_transfer(store, 1, _at(2026, 2, 10), _at(2026, 2, 11), "planned")
    # None of these hold the asset, so none may appear on the grid.
    add_reservation(store, 1, _at(2026, 2, 12, 9), _at(2026, 2, 13, 9), "draft")
    add_maintenance(store, 1, _at(2026, 2, 13, 9), _at(2026, 2, 14, 9), "cancelled")
    add_transfer(store, 1, _at(2026, 2, 14, 9), _at(2026, 2, 15, 9), "received")
    # Touching the month at either endpoint is outside it, half-open.
    add_reservation(store, 1, _at(2026, 1, 30, 9), _at(2026, 2, 1), "fulfilled")
    add_reservation(store, 1, _at(2026, 3, 1), _at(2026, 3, 2, 9), "confirmed")
    return booking, service, move


def test_february_grid_counts_and_holds_are_exact(store: Store) -> None:
    booking, service, move = seed_february(store)

    result = asset_month_calendar(store, "GEN-1", 2026, 2)

    assert result["asset_code"] == "GEN-1"
    assert result["name"] == "Generator 5kW"
    assert result["depot_code"] == "NORTH"
    assert result["status"] == "available"
    assert result["month_name"] == "February"
    assert result["starts_at"] == "2026-02-01T00:00:00Z"
    assert result["ends_at"] == "2026-03-01T00:00:00Z"
    assert result["days_in_month"] == 28
    assert len(result["days"]) == 28
    # Headline states: booked Feb 3-4, maintenance Feb 5-6 (Feb 5 also
    # carries the booking's last morning), transfer Feb 10, rest free.
    assert result["booked_days"] == 2
    assert result["maintenance_days"] == 2
    assert result["transfer_days"] == 1
    assert result["free_days"] == 23
    assert result["busy_days"] == 5
    assert result["kind_day_counts"] == {"maintenance": 2, "transfer": 1, "booked": 3}
    assert result["fully_busy_days"] == 3
    assert result["partial_days"] == 2
    # Booking 2 days + maintenance 27 hours + transfer 1 day.
    assert result["busy_seconds"] == 356_400
    assert result["free_seconds"] == 28 * 86_400 - 356_400
    assert result["busy_percent"] == 14.73
    assert result["longest_free_streak"] == {
        "days": 18,
        "starts_on": "2026-02-11",
        "ends_on": "2026-02-28",
    }
    assert result["weeks"] == [
        [None, None, None, None, None, None, 1],
        [2, 3, 4, 5, 6, 7, 8],
        [9, 10, 11, 12, 13, 14, 15],
        [16, 17, 18, 19, 20, 21, 22],
        [23, 24, 25, 26, 27, 28, None],
    ]

    days = {day["day"]: day for day in result["days"]}
    assert days[1]["state"] == "free"
    assert days[1]["weekday"] == "Sun"
    assert days[3] == {
        "date": "2026-02-03",
        "day": 3,
        "weekday": "Tue",
        "state": "booked",
        "kinds": ["booked"],
        "holds": [
            {
                "kind": "booked",
                "id": booking,
                "status": "confirmed",
                "starts_at": "2026-02-03T09:00:00Z",
                "ends_at": "2026-02-04T00:00:00Z",
                "seconds": 54_000,
            }
        ],
        "busy_seconds": 54_000,
        "free_seconds": 32_400,
        "fully_busy": False,
        "partial": True,
    }
    assert days[4]["fully_busy"] is True
    assert days[5]["state"] == "maintenance"
    assert days[5]["kinds"] == ["maintenance", "booked"]
    assert [(hold["kind"], hold["id"], hold["seconds"]) for hold in days[5]["holds"]] == [
        ("booked", booking, 32_400),
        ("maintenance", service, 54_000),
    ]
    assert days[5]["busy_seconds"] == 86_400
    assert days[6]["busy_seconds"] == 43_200
    assert days[10]["state"] == "transfer"
    assert days[10]["holds"][0]["id"] == move
    assert days[10]["fully_busy"] is True
    assert days[11]["state"] == "free"
    assert days[12]["holds"] == []
    assert days[28]["state"] == "free"


def test_rendered_grid_is_exact(store: Store) -> None:
    seed_february(store)

    text = render_month_calendar(asset_month_calendar(store, "GEN-1", 2026, 2))

    assert text == (
        "GEN-1 (Generator 5kW) - February 2026\n"
        "Depot: NORTH  Status: available\n"
        "Mon Tue Wed Thu Fri Sat Sun\n"
        "                         1.\n"
        " 2.  3b  4B  5M  6m  7.  8.\n"
        " 9. 10T 11. 12. 13. 14. 15.\n"
        "16. 17. 18. 19. 20. 21. 22.\n"
        "23. 24. 25. 26. 27. 28.\n"
        "Legend: B booked, M maintenance, T transfer, . free;"
        " lowercase = part day\n"
        "Booked 2, maintenance 2, transfer 1, free 23 of 28 days\n"
    )


def test_empty_leap_month_is_all_free(store: Store) -> None:
    seed_fleet(store)

    result = asset_month_calendar(store, "GEN-2", 2024, 2)

    assert result["days_in_month"] == 29
    assert result["free_days"] == 29
    assert result["busy_days"] == 0
    assert result["busy_seconds"] == 0
    assert result["busy_percent"] == 0.0
    assert result["longest_free_streak"] == {
        "days": 29,
        "starts_on": "2024-02-01",
        "ends_on": "2024-02-29",
    }
    # 1 February 2024 was a Thursday.
    assert result["weeks"][0] == [None, None, None, 1, 2, 3, 4]
    assert result["weeks"][-1] == [26, 27, 28, 29, None, None, None]


def test_overlapping_holds_are_not_double_counted(store: Store) -> None:
    seed_fleet(store)
    add_reservation(store, 1, _at(2026, 2, 3, 6), _at(2026, 2, 3, 18), "confirmed")
    add_maintenance(store, 1, _at(2026, 2, 3, 12), _at(2026, 2, 4, 0), "in_progress")

    result = asset_month_calendar(store, "GEN-1", 2026, 2)

    day = result["days"][2]
    assert day["state"] == "maintenance"
    assert day["kinds"] == ["maintenance", "booked"]
    # Merged 06:00-24:00 is 18 hours, not 12 + 12.
    assert day["busy_seconds"] == 64_800
    assert result["busy_seconds"] == 64_800


def test_december_rolls_into_january_and_clips(store: Store) -> None:
    seed_fleet(store)
    add_reservation(store, 1, _at(2026, 12, 31, 12), _at(2027, 1, 2, 12), "confirmed")

    result = asset_month_calendar(store, "GEN-1", 2026, 12)

    assert result["ends_at"] == "2027-01-01T00:00:00Z"
    assert result["days_in_month"] == 31
    assert result["booked_days"] == 1
    assert result["days"][-1]["busy_seconds"] == 43_200
    assert result["days"][-1]["holds"][0]["ends_at"] == "2027-01-01T00:00:00Z"


def test_month_reconciles_with_asset_calendar_and_writes_nothing(store: Store) -> None:
    seed_february(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None

    result = asset_month_calendar(store, "GEN-1", 2026, 2)
    base = asset_calendar(store, "GEN-1", _at(2026, 2, 1), _at(2026, 3, 1))

    assert result["busy_seconds"] == base["busy_seconds"]
    assert sum(day["busy_seconds"] for day in result["days"]) == base["busy_seconds"]
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert after is not None
    assert after["n"] == before["n"]


@pytest.mark.parametrize(
    ("year", "month"),
    [(2026, 0), (2026, 13), (1969, 2), (10000, 2), (True, 2), (2026, "2")],
)
def test_bad_year_or_month_is_refused(store: Store, year: object, month: object) -> None:
    seed_fleet(store)
    with raises_code(ValidationError, "bad_int"):
        asset_month_calendar(store, "GEN-1", year, month)  # type: ignore[arg-type]


def test_december_9999_and_unknown_asset_are_refused(store: Store) -> None:
    seed_fleet(store)
    with raises_code(ValidationError, "bad_month"):
        asset_month_calendar(store, "GEN-1", 9999, 12)
    with raises_code(NotFoundError, "asset_not_found"):
        asset_month_calendar(store, "NOPE-1", 2026, 2)


@pytest.mark.parametrize(
    "foreign",
    [{}, {"asset_code": "GEN-1"}, {"days": [], "weeks": []}, "GEN-1", None],
)
def test_render_refuses_foreign_mappings(foreign: object) -> None:
    with raises_code(ValidationError, "bad_calendar"):
        render_month_calendar(foreign)  # type: ignore[arg-type]
