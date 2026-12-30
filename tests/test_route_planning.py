from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from conftest import raises_code, seed_fleet
from kitward.deliveries import (
    cancel_delivery,
    complete_delivery,
    dispatch_delivery,
    schedule_delivery,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.route_planning import render_route_sheet, route_for_day
from kitward.store import Store

UTC = timezone.utc
DAY = date(2026, 2, 3)


def at(hour: int, minute: int = 0, day: int = 3) -> datetime:
    return datetime(2026, 2, day, hour, minute, tzinfo=UTC)


def make_rental(store: Store, customer_id: int, asset_ids: list[int]) -> int:
    """An out rental over the given assets, written straight to the tables."""
    with store.transaction():
        reservation = store.connection.execute(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (?, '2026-02-02T08:00:00Z', '2026-02-05T09:00:00Z', 'fulfilled', "
            "'2026-01-01T00:00:00Z')",
            (customer_id,),
        )
        reservation_id = int(reservation.lastrowid or 0)
        for asset_id in asset_ids:
            store.connection.execute(
                "INSERT INTO reservation_lines(reservation_id, asset_id, "
                "daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 50000)",
                (reservation_id, asset_id),
            )
        rental = store.connection.execute(
            "INSERT INTO rentals(reservation_id, checked_out_at, due_at, status, "
            "created_at) VALUES (?, '2026-02-02T08:00:00Z', '2026-02-05T09:00:00Z', "
            "'out', '2026-01-01T00:00:00Z')",
            (reservation_id,),
        )
    return int(rental.lastrowid or 0)


def seed_route_day(store: Store, actor: str) -> dict[str, int]:
    """The shared route scenario; returns the rental ids by label.

    CUST-2 has one en-route delivery at 08:30. CUST-1 has a mixed-depot
    delivery at 09:00, a second delivery to the same address at 11:00
    and a collection at 15:00. A done job, a cancelled job and a job
    the next day must not reach the sheet.
    """
    seed_fleet(store)
    mixed = make_rental(store, 1, [1, 3])  # GEN-1 (NORTH) + DRILL-1 (SOUTH)
    beta = make_rental(store, 2, [2])  # GEN-2 (NORTH)
    saw = make_rental(store, 1, [4])  # SAW-1 (SOUTH)
    early = make_rental(store, 2, [3])
    schedule_delivery(
        store,
        actor,
        mixed,
        "delivery",
        "14 Quarry Road",
        at(9),
        fee_cents=2750,
        note="Gate code on file",
    )
    schedule_delivery(store, actor, mixed, "collection", "14 Quarry Road", at(15), fee_cents=2000)
    job = schedule_delivery(
        store, actor, beta, "delivery", "9 Mill Lane", at(8, 30), fee_cents=1500
    )
    dispatch_delivery(store, actor, int(job["id"]))
    schedule_delivery(store, actor, saw, "delivery", "14 Quarry Road", at(11), fee_cents=1000)
    done = schedule_delivery(
        store, actor, early, "delivery", "9 Mill Lane", at(6, 30), fee_cents=700
    )
    dispatch_delivery(store, actor, int(done["id"]))
    complete_delivery(store, actor, int(done["id"]), completed_at=at(7, 5))
    cancelled = schedule_delivery(
        store, actor, early, "collection", "9 Mill Lane", at(7), fee_cents=500
    )
    cancel_delivery(store, actor, int(cancelled["id"]))
    schedule_delivery(store, actor, beta, "collection", "9 Mill Lane", at(9, day=4), fee_cents=900)
    return {"mixed": mixed, "beta": beta, "saw": saw, "early": early}


def test_route_groups_stops_by_customer_and_address(store: Store, actor: str) -> None:
    rentals = seed_route_day(store, actor)
    route = route_for_day(store, DAY)
    assert route["date"] == "2026-02-03"
    assert route["depot_code"] is None
    assert route["stop_count"] == 2
    assert route["job_count"] == 4
    assert route["delivery_count"] == 3
    assert route["collection_count"] == 1
    assert route["total_fee_cents"] == 7250
    assert route["by_status"] == {"scheduled": 3, "en_route": 1}
    assert route["excluded_by_status"] == {"done": 1, "failed": 0, "cancelled": 1}
    assert route["first_scheduled_at"] == "2026-02-03T08:30:00Z"
    assert route["last_scheduled_at"] == "2026-02-03T15:00:00Z"

    beta, alpha = route["stops"]
    assert beta["sequence"] == 1
    assert beta["customer_code"] == "CUST-2"
    assert beta["customer_name"] == "Beta Sites"
    assert beta["address"] == "9 Mill Lane"
    assert beta["fee_cents"] == 1500
    assert beta["depot_codes"] == ["NORTH"]
    assert beta["mixed_depot"] is False
    assert [job["rental_id"] for job in beta["jobs"]] == [rentals["beta"]]
    assert beta["jobs"][0]["status"] == "en_route"
    assert beta["jobs"][0]["time"] == "08:30"
    assert beta["jobs"][0]["asset_codes"] == ["GEN-2"]

    assert alpha["sequence"] == 2
    assert alpha["customer_code"] == "CUST-1"
    assert alpha["first_scheduled_at"] == "2026-02-03T09:00:00Z"
    assert alpha["last_scheduled_at"] == "2026-02-03T15:00:00Z"
    assert alpha["job_count"] == 3
    assert alpha["delivery_count"] == 2
    assert alpha["collection_count"] == 1
    assert alpha["fee_cents"] == 5750
    assert alpha["depot_codes"] == ["NORTH", "SOUTH"]
    assert alpha["mixed_depot"] is True
    assert [(job["time"], job["kind"], job["fee_cents"]) for job in alpha["jobs"]] == [
        ("09:00", "delivery", 2750),
        ("11:00", "delivery", 1000),
        ("15:00", "collection", 2000),
    ]
    mixed_job = alpha["jobs"][0]
    assert mixed_job["asset_codes"] == ["GEN-1", "DRILL-1"]
    assert mixed_job["depot_code"] == "NORTH"
    assert mixed_job["depot_codes"] == ["NORTH", "SOUTH"]
    assert mixed_job["mixed_depot"] is True
    assert mixed_job["note"] == "Gate code on file"
    assert mixed_job["due_at"] == "2026-02-05T09:00:00Z"


def test_same_customer_at_two_addresses_is_two_stops(store: Store, actor: str) -> None:
    seed_fleet(store)
    first = make_rental(store, 1, [1])
    second = make_rental(store, 1, [2])
    schedule_delivery(store, actor, first, "delivery", "14 Quarry Road", at(9), fee_cents=100)
    schedule_delivery(store, actor, second, "delivery", "2 Depot Close", at(10), fee_cents=200)
    route = route_for_day(store, "2026-02-03")
    assert route["stop_count"] == 2
    assert [stop["address"] for stop in route["stops"]] == ["14 Quarry Road", "2 Depot Close"]
    assert route["total_fee_cents"] == 300


def test_depot_filter_uses_first_asset_home_depot(store: Store, actor: str) -> None:
    seed_route_day(store, actor)
    north = route_for_day(store, DAY, depot_code="NORTH")
    assert north["depot_code"] == "NORTH"
    assert north["stop_count"] == 2
    assert north["job_count"] == 3
    assert north["total_fee_cents"] == 6250
    assert north["excluded_by_status"] == {"done": 0, "failed": 0, "cancelled": 0}
    alpha = north["stops"][1]
    assert [job["time"] for job in alpha["jobs"]] == ["09:00", "15:00"]
    assert alpha["fee_cents"] == 4750

    south = route_for_day(store, DAY, depot_code="SOUTH")
    assert south["stop_count"] == 1
    assert south["job_count"] == 1
    assert south["total_fee_cents"] == 1000
    assert south["excluded_by_status"] == {"done": 1, "failed": 0, "cancelled": 1}
    assert south["stops"][0]["jobs"][0]["asset_codes"] == ["SAW-1"]


def test_empty_day_and_read_only(store: Store, actor: str) -> None:
    seed_route_day(store, actor)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    route = route_for_day(store, date(2026, 2, 6))
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None and after is not None
    assert before["n"] == after["n"]
    assert route["stops"] == []
    assert route["stop_count"] == 0
    assert route["job_count"] == 0
    assert route["total_fee_cents"] == 0
    assert route["by_status"] == {"scheduled": 0, "en_route": 0}
    assert route["excluded_by_status"] == {"done": 0, "failed": 0, "cancelled": 0}
    assert route["first_scheduled_at"] is None
    assert route["last_scheduled_at"] is None


def test_bad_date_and_unknown_depot_refused(store: Store, actor: str) -> None:
    seed_fleet(store)
    with raises_code(ValidationError, "bad_date"):
        route_for_day(store, datetime(2026, 2, 3, 9, 0, tzinfo=UTC))  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_date"):
        route_for_day(store, "03/02/2026")
    with raises_code(NotFoundError, "depot_not_found"):
        route_for_day(store, DAY, depot_code="EAST")
    with raises_code(ValidationError, "blank"):
        route_for_day(store, DAY, depot_code="  ")


def test_render_route_sheet_exact(store: Store, actor: str) -> None:
    rentals = seed_route_day(store, actor)
    sheet = render_route_sheet(route_for_day(store, DAY))
    expected = (
        "ROUTE SHEET\n"
        "Date: 2026-02-03\n"
        "Depot: all depots\n"
        "Stops: 2  Jobs: 4  Deliveries: 3  Collections: 1\n"
        "\n" + "-" * 72 + "\n"
        "Stop 1  08:30  Beta Sites (CUST-2)\n"
        "  9 Mill Lane\n"
        "  Depots: NORTH\n"
        f"  08:30  delivery    rental {rentals['beta']}  GEN-2"
        + " "
        * (72 - len(f"  08:30  delivery    rental {rentals['beta']}  GEN-2") - 5)
        + "15.00\n"
        "         en route\n"
        + "  Stop fees"
        + " " * (72 - len("  Stop fees") - 5)
        + "15.00\n"
        + "-" * 72
        + "\n"
        "Stop 2  09:00  Alpha Builders (CUST-1)\n"
        "  14 Quarry Road\n"
        "  Depots: NORTH, SOUTH (mixed)\n"
        f"  09:00  delivery    rental {rentals['mixed']}  GEN-1, DRILL-1"
        + " "
        * (72 - len(f"  09:00  delivery    rental {rentals['mixed']}  GEN-1, DRILL-1") - 5)
        + "27.50\n"
        "         Note: Gate code on file\n"
        f"  11:00  delivery    rental {rentals['saw']}  SAW-1"
        + " "
        * (72 - len(f"  11:00  delivery    rental {rentals['saw']}  SAW-1") - 5)
        + "10.00\n"
        f"  15:00  collection  rental {rentals['mixed']}  GEN-1, DRILL-1"
        + " " * (72 - len(f"  15:00  collection  rental {rentals['mixed']}  GEN-1, DRILL-1") - 5)
        + "20.00\n"
        + "  Stop fees"
        + " " * (72 - len("  Stop fees") - 5)
        + "57.50\n"
        + "-" * 72
        + "\n"
        + "Total fees"
        + " " * (72 - len("Total fees") - 5)
        + "72.50\n"
    )
    assert sheet == expected
    assert all(len(line) <= 72 for line in sheet.splitlines())


def test_render_empty_and_foreign_route(store: Store) -> None:
    seed_fleet(store)
    sheet = render_route_sheet(route_for_day(store, DAY, depot_code="NORTH"))
    assert sheet == (
        "ROUTE SHEET\n"
        "Date: 2026-02-03\n"
        "Depot: NORTH\n"
        "Stops: 0  Jobs: 0  Deliveries: 0  Collections: 0\n"
        "\n"
        "No stops.\n"
        + "-" * 72
        + "\n"
        + "Total fees"
        + " " * (72 - len("Total fees") - len("0.00"))
        + "0.00\n"
    )
    with raises_code(ValidationError, "bad_route"):
        render_route_sheet({"stops": []})
    with raises_code(ValidationError, "bad_route"):
        render_route_sheet({})  # type: ignore[arg-type]


@pytest.mark.parametrize("status", ["failed", "cancelled"])
def test_failed_and_cancelled_excluded_from_fees(store: Store, actor: str, status: str) -> None:
    seed_fleet(store)
    rental = make_rental(store, 1, [1])
    job = schedule_delivery(
        store, actor, rental, "delivery", "14 Quarry Road", at(9), fee_cents=3000
    )
    if status == "failed":
        from kitward.deliveries import fail_delivery

        fail_delivery(store, actor, int(job["id"]))
    else:
        cancel_delivery(store, actor, int(job["id"]))
    route = route_for_day(store, DAY)
    assert route["job_count"] == 0
    assert route["total_fee_cents"] == 0
    assert route["excluded_by_status"][status] == 1
