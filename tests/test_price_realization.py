"""Price realization exact from snapshot rates and rental charges."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    raises_code,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.price_realization import (
    price_realization_report,
    price_realization_rows,
    rental_price_realization,
)
from kitward.store import Store

START = "2026-02-01T00:00:00Z"
END = "2026-03-01T00:00:00Z"


def _rental(
    store: Store,
    rental_id: int,
    customer_id: int,
    lines: list[tuple[int, int]],
    *,
    starts_at: str,
    ends_at: str,
    quoted_cents: int,
    status: str = "returned",
) -> None:
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "quoted_cents, created_at) VALUES (?, ?, ?, ?, 'fulfilled', ?, ?)",
            (rental_id, customer_id, starts_at, ends_at, quoted_cents, starts_at),
        )
        conn.executemany(
            "INSERT INTO reservation_lines(reservation_id, asset_id, "
            "daily_rate_cents, deposit_cents) VALUES (?, ?, ?, 0)",
            [(rental_id, asset_id, rate) for asset_id, rate in lines],
        )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, "
            "returned_at, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                rental_id,
                rental_id,
                starts_at,
                ends_at,
                ends_at if status == "returned" else None,
                status,
                starts_at,
            ),
        )


def _seed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    acme = insert_customer(store, "ACME")
    beta = insert_customer(store, "BETA")
    gen = insert_asset(store, "GEN-1", north, power, daily_rate_cents=12_000)
    saw = insert_asset(store, "SAW-1", south, tool, daily_rate_cents=5_000)
    drill = insert_asset(store, "DRILL-1", north, tool, daily_rate_cents=8_000)
    _rental(
        store,
        1,
        acme,
        [(gen, 10_000), (saw, 5_000)],
        starts_at="2026-02-01T09:00:00Z",
        ends_at="2026-02-03T09:00:00Z",
        quoted_cents=27_000,
    )
    insert_charge(store, 1, "rental", 27_000, "2026-02-01T09:00:00Z")
    insert_charge(store, 1, "rental", -2_000, "2026-02-03T10:00:00Z")
    insert_charge(store, 1, "late", 3_000, "2026-02-03T10:00:00Z")
    _rental(
        store,
        2,
        beta,
        [(drill, 8_000)],
        starts_at="2026-02-02T09:00:00Z",
        ends_at="2026-02-03T09:00:00Z",
        quoted_cents=8_800,
    )
    insert_charge(store, 2, "rental", 8_800, "2026-02-02T09:00:00Z")
    _rental(
        store,
        3,
        acme,
        [(gen, 10_000)],
        starts_at="2026-02-03T09:00:00Z",
        ends_at="2026-02-05T09:00:00Z",
        quoted_cents=20_000,
        status="out",
    )
    insert_charge(store, 3, "rental", 10_000, "2026-02-03T09:00:00Z")
    _rental(
        store,
        4,
        beta,
        [(drill, 8_000)],
        starts_at="2026-01-15T09:00:00Z",
        ends_at="2026-01-16T09:00:00Z",
        quoted_cents=8_000,
    )
    insert_charge(store, 4, "rental", 8_000, "2026-01-15T09:00:00Z")


def test_realization_exact(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = price_realization_report(store, START, END)
    assert audit_count(store) == before
    totals = report["totals"]
    assert totals["rentals"] == 3
    assert totals["lines"] == 4
    assert totals["line_days"] == 7
    assert totals["list_cents"] == 58_000
    assert totals["quoted_cents"] == 55_800
    assert totals["gross_rental_cents"] == 45_800
    assert totals["rental_credits_cents"] == 2_000
    assert totals["realized_cents"] == 43_800
    assert totals["leakage_cents"] == 14_200
    assert totals["realization_percent"] == 75.52
    assert totals["quote_discount_cents"] == 2_200
    assert totals["quote_discount_percent"] == 3.79
    assert totals["quote_realization_percent"] == 78.49
    assert totals["median_realization_percent"] == 83.33
    assert totals["other_charges_cents"] == 3_000
    assert totals["provisional_rentals"] == 1
    assert totals["worst_rental_id"] == 3
    assert totals["band_counts"]["premium"] == 1
    assert totals["band_counts"]["discounted"] == 1
    assert totals["band_counts"]["deep_discount"] == 1

    rentals = {entry["rental_id"]: entry for entry in report["rentals"]}
    assert rentals[1]["list_cents"] == 30_000
    assert rentals[1]["realized_cents"] == 25_000
    assert rentals[1]["realization_percent"] == 83.33
    assert rentals[1]["band"] == "discounted"
    assert rentals[2]["realization_percent"] == 110.0
    assert rentals[2]["band"] == "premium"
    assert rentals[2]["leakage_cents"] == -800
    assert rentals[3]["realization_percent"] == 50.0
    assert rentals[3]["provisional"] is True
    assert [entry["rental_id"] for entry in report["rentals"]] == [3, 1, 2]

    customers = {entry["code"]: entry for entry in report["by_customer"]}
    assert customers["ACME"]["list_cents"] == 50_000
    assert customers["ACME"]["realized_cents"] == 35_000
    assert customers["ACME"]["realization_percent"] == 70.0
    depots = {entry["code"]: entry for entry in report["by_depot"]}
    assert depots["NORTH"]["list_cents"] == 48_000
    assert depots["NORTH"]["quoted_cents"] == 46_800
    assert depots["NORTH"]["realized_cents"] == 31_300
    assert depots["NORTH"]["realization_percent"] == 65.21
    assert depots["SOUTH"]["realization_percent"] == 125.0
    categories = {entry["code"]: entry for entry in report["by_category"]}
    assert categories["POWER"]["realized_cents"] == 22_500
    assert categories["TOOL"]["realization_percent"] == 118.33
    for view in ("by_customer", "by_category", "by_depot", "by_asset"):
        assert sum(entry["list_cents"] for entry in report[view]) == 58_000
        assert sum(entry["realized_cents"] for entry in report[view]) == 43_800
        assert sum(entry["quoted_cents"] for entry in report[view]) == 55_800


def test_filters_limit_single_rows(store: Store) -> None:
    _seed(store)
    south = price_realization_report(store, START, END, depot_code="SOUTH")
    assert south["totals"]["list_cents"] == 10_000
    assert south["totals"]["realized_cents"] == 12_500
    assert south["rentals"][0]["asset_codes"] == ["SAW-1"]
    acme = price_realization_report(store, START, END, customer_code="ACME", limit=1)
    assert acme["totals"]["rentals"] == 2
    assert [entry["rental_id"] for entry in acme["rentals"]] == [3]
    single = rental_price_realization(store, 1)
    assert single["rank"] is None
    assert single["realization_percent"] == 83.33
    rows = price_realization_rows(price_realization_report(store, START, END))
    assert sum(row["leakage_cents"] for row in rows) == 14_200
    offset = price_realization_report(
        store, "2026-02-01T02:00:00+02:00", "2026-03-01T02:00:00+02:00"
    )
    assert offset["totals"]["list_cents"] == 58_000


def test_empty_and_validation(store: Store) -> None:
    report = price_realization_report(store, START, END)
    assert report["totals"]["realization_percent"] is None
    assert report["totals"]["band"] == "no_list"
    assert report["rentals"] == []
    with pytest.raises(ValidationError) as caught:
        price_realization_report(store, END, START)
    assert raises_code(caught, "bad_window")
    with pytest.raises(ValidationError) as caught:
        price_realization_report(store, START, END, limit=10**5000)
    assert raises_code(caught, "bad_int")
    with pytest.raises(ValidationError) as caught:
        price_realization_report(store, "2026-02-01T00:00:00.5Z", END)
    assert raises_code(caught, "bad_time")
    with pytest.raises(NotFoundError) as caught:
        price_realization_report(store, START, END, depot_code="NOWHERE")
    assert raises_code(caught, "depot_not_found")
    with pytest.raises(NotFoundError) as caught:
        rental_price_realization(store, 99)
    assert raises_code(caught, "rental_not_found")
    with pytest.raises(ValidationError) as caught:
        rental_price_realization(store, 10**5000)
    assert raises_code(caught, "bad_int")
    with pytest.raises(ValidationError) as caught:
        price_realization_rows({"rentals": [{"rental_id": 1}]})
    assert raises_code(caught, "bad_report")

    class OffsetLess(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta | None:
            return None

    with pytest.raises(ValidationError) as caught:
        price_realization_report(
            store,
            datetime(2026, 2, 1, tzinfo=OffsetLess()),
            datetime(2026, 3, 1, tzinfo=timezone.utc),
        )
    assert raises_code(caught, "bad_time")
