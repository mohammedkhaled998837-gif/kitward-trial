"""Discount effectiveness exact from snapshot list prices and outcomes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_payment,
    raises_code,
)
from kitward.discount_effectiveness import (
    discount_effectiveness_report,
    discount_effectiveness_rows,
    reservation_discount_effectiveness,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = "2026-02-01T00:00:00Z"
END = "2026-03-01T00:00:00Z"


def _booking(
    store: Store,
    booking_id: int,
    customer_id: int,
    lines: list[tuple[int, int]],
    *,
    status: str,
    quoted_cents: int,
    created_at: str,
    starts_at: str,
    ends_at: str,
    rental_status: str | None = None,
) -> None:
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "quoted_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (booking_id, customer_id, starts_at, ends_at, status, quoted_cents, created_at),
        )
        conn.executemany(
            "INSERT INTO reservation_lines(reservation_id, asset_id, "
            "daily_rate_cents, deposit_cents) VALUES (?, ?, ?, 0)",
            [(booking_id, asset_id, rate) for asset_id, rate in lines],
        )
        if rental_status is not None:
            conn.execute(
                "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, "
                "returned_at, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    booking_id,
                    booking_id,
                    starts_at,
                    ends_at,
                    ends_at if rental_status == "returned" else None,
                    rental_status,
                    created_at,
                ),
            )


def _audit(store: Store, action: str, entity: str, entity_id: int, detail: str, at: str) -> None:
    store.connection.execute(
        "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
        "VALUES ('tester', ?, ?, ?, ?, ?)",
        (action, entity, entity_id, detail, at),
    )


def _seed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    acme = insert_customer(store, "ACME")
    beta = insert_customer(store, "BETA")
    gamma = insert_customer(store, "GAMMA")
    gen = insert_asset(store, "GEN-1", north, power, daily_rate_cents=10_000)
    saw = insert_asset(store, "SAW-1", south, tool, daily_rate_cents=5_000)
    drill = insert_asset(store, "DRILL-1", north, tool, daily_rate_cents=8_000)
    feb = "2026-02-0{}T09:00:00Z"
    # 1: shallow boundary (10%), returned and paid; deposit refund is custody.
    _booking(
        store,
        1,
        acme,
        [(gen, 10_000)],
        status="fulfilled",
        quoted_cents=18_000,
        created_at=feb.format(1),
        starts_at=feb.format(2),
        ends_at=feb.format(4),
        rental_status="returned",
    )
    insert_charge(store, 1, "rental", 18_000, feb.format(2))
    insert_payment(store, acme, 1, "payment", 18_000, feb.format(4))
    insert_payment(store, acme, 1, "refund", 5_000, feb.format(4), note="Deposit refund")
    # 2: standard boundary (25%), credit, late charge, part cash, write-off.
    _booking(
        store,
        2,
        acme,
        [(gen, 10_000)],
        status="fulfilled",
        quoted_cents=15_000,
        created_at=feb.format(1),
        starts_at=feb.format(3),
        ends_at=feb.format(5),
        rental_status="returned",
    )
    insert_charge(store, 2, "rental", 15_000, feb.format(3))
    insert_charge(store, 2, "rental", -1_000, feb.format(5))
    insert_charge(store, 2, "late", 2_000, feb.format(5))
    insert_payment(store, acme, 2, "payment", 10_000, feb.format(6))
    insert_payment(store, acme, 2, "writeoff", 1_000, feb.format(7))
    # 3: deep (40%), confirmed then cancelled: still converted.
    _booking(
        store,
        3,
        beta,
        [(saw, 5_000)],
        status="cancelled",
        quoted_cents=6_000,
        created_at=feb.format(2),
        starts_at=feb.format(9),
        ends_at="2026-02-11T09:00:00Z",
    )
    _audit(store, "reservation.confirmed", "reservation", 3, "", feb.format(2))
    # 4: premium uplift. 5-6: undiscounted baseline, one returned, one draft.
    _booking(
        store,
        4,
        beta,
        [(drill, 8_000)],
        status="fulfilled",
        quoted_cents=8_800,
        created_at=feb.format(2),
        starts_at=feb.format(3),
        ends_at=feb.format(4),
        rental_status="returned",
    )
    insert_charge(store, 4, "rental", 8_800, feb.format(3))
    insert_payment(store, beta, 4, "payment", 8_800, feb.format(4))
    _booking(
        store,
        5,
        gamma,
        [(drill, 8_000)],
        status="fulfilled",
        quoted_cents=8_000,
        created_at=feb.format(3),
        starts_at=feb.format(4),
        ends_at=feb.format(5),
        rental_status="returned",
    )
    insert_charge(store, 5, "rental", 8_000, feb.format(4))
    insert_payment(store, gamma, 5, "payment", 8_000, feb.format(5))
    _booking(
        store,
        6,
        gamma,
        [(saw, 5_000)],
        status="draft",
        quoted_cents=5_000,
        created_at=feb.format(3),
        starts_at=feb.format(9),
        ends_at="2026-02-10T09:00:00Z",
    )
    # 7: extreme (60%) expired unconfirmed. 8: no lines, confirmed pending.
    _booking(
        store,
        7,
        acme,
        [(gen, 10_000)],
        status="expired",
        quoted_cents=4_000,
        created_at=feb.format(4),
        starts_at=feb.format(5),
        ends_at=feb.format(6),
    )
    _booking(
        store,
        8,
        beta,
        [],
        status="confirmed",
        quoted_cents=3_000,
        created_at=feb.format(4),
        starts_at=feb.format(9),
        ends_at="2026-02-10T09:00:00Z",
    )
    # 9-10: two more shallow, returned and paid, so shallow can be assessed.
    for booking_id, day in ((9, 5), (10, 6)):
        _booking(
            store,
            booking_id,
            gamma,
            [(saw, 5_000)],
            status="fulfilled",
            quoted_cents=9_000,
            created_at=feb.format(day),
            starts_at=feb.format(day + 1),
            ends_at=feb.format(day + 3),
            rental_status="returned",
        )
        insert_charge(store, booking_id, "rental", 9_000, feb.format(day + 1))
        insert_payment(store, gamma, booking_id, "payment", 9_000, feb.format(day + 3))
    # 11: created in January, outside the cohort.
    _booking(
        store,
        11,
        acme,
        [(gen, 10_000)],
        status="fulfilled",
        quoted_cents=1_000,
        created_at="2026-01-15T09:00:00Z",
        starts_at="2026-01-16T09:00:00Z",
        ends_at="2026-01-17T09:00:00Z",
        rental_status="returned",
    )
    insert_charge(store, 11, "rental", 1_000, "2026-01-16T09:00:00Z")
    # Discount-code uses: three readable in window, one unreadable, one January.
    _audit(
        store,
        "discount_code.applied",
        "customer",
        acme,
        "code SAVE10 customer ACME quoted_cents 20000 discount_cents 2000 total_cents 18000",
        feb.format(1),
    )
    _audit(
        store,
        "discount_code.applied",
        "customer",
        beta,
        "code SAVE10 customer BETA quoted_cents 10000 discount_cents 1000 total_cents 9000",
        feb.format(2),
    )
    _audit(
        store,
        "discount_code.applied",
        "customer",
        acme,
        "code FLAT5 customer ACME quoted_cents 15000 discount_cents 500 total_cents 14500",
        feb.format(3),
    )
    _audit(store, "discount_code.applied", "customer", acme, "garbage", feb.format(3))
    _audit(
        store,
        "discount_code.applied",
        "customer",
        acme,
        "code SAVE10 customer ACME quoted_cents 9000 discount_cents 900 total_cents 8100",
        "2026-01-20T09:00:00Z",
    )


def test_effectiveness_exact(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = discount_effectiveness_report(store, START, END)
    assert audit_count(store) == before
    totals = report["totals"]
    assert totals["reservations"] == 10
    assert totals["customers"] == 3
    assert totals["line_days"] == 14
    assert totals["list_cents"] == 101_000
    assert totals["quoted_cents"] == 85_800
    assert totals["discount_cents"] == 15_200
    assert totals["gross_discount_cents"] == 19_000
    assert totals["gross_uplift_cents"] == 800
    assert totals["discount_percent"] == 15.05
    assert totals["median_discount_percent"] == 10.0
    assert totals["ever_confirmed"] == 8
    assert totals["conversion_percent"] == 80.0
    assert totals["outcomes"] == {
        "returned": 6,
        "out": 0,
        "confirmed_pending": 1,
        "draft_pending": 1,
        "cancelled": 1,
        "expired": 1,
    }
    assert totals["completion_percent"] == 60.0
    assert totals["cancellation_percent"] == 20.0
    assert totals["realized_cents"] == 66_800
    assert totals["realized_percent_of_list"] == 66.14
    assert totals["realized_per_line_day_cents"] == 4771.43
    assert totals["discount_per_line_day_cents"] == 1085.71
    assert totals["return_on_discount_percent"] == 351.58
    assert totals["discount_share_of_realized_percent"] == 28.44
    assert totals["billed_cents"] == 68_800
    assert totals["other_charges_cents"] == 2_000
    assert totals["cash_cents"] == 62_800
    assert totals["writeoff_cents"] == 1_000
    assert totals["outstanding_cents"] == 5_000
    assert totals["collection_percent"] == 91.28
    assert totals["band_counts"] == {
        "premium": 1,
        "none": 2,
        "shallow": 3,
        "standard": 1,
        "deep": 1,
        "extreme": 1,
        "no_list": 1,
    }
    assert totals["discounted_reservations"] == 6
    assert totals["undiscounted_reservations"] == 2
    assert totals["premium_reservations"] == 1
    assert report["reasons"] == [
        "extreme_discounts_present",
        "deep_discounts_present",
        "no_list_bookings_present",
    ]

    bands = {row["band"]: row for row in report["bands"]}
    assert bands["shallow"]["list_cents"] == 40_000
    assert bands["shallow"]["discount_cents"] == 4_000
    assert bands["shallow"]["conversion_percent"] == 100.0
    assert bands["shallow"]["realized_per_line_day_cents"] == 6000.0
    assert bands["shallow"]["assessment"] == "effective"
    assert bands["deep"]["assessment"] == "insufficient_data"
    assert bands["deep"]["conversion_percent"] == 100.0
    assert bands["deep"]["completion_percent"] == 0.0
    assert bands["none"]["assessment"] is None
    assert bands["premium"]["gross_uplift_cents"] == 800
    assert bands["no_list"]["discount_percent"] is None
    for key in ("reservations", "list_cents", "quoted_cents", "realized_cents"):
        assert sum(row[key] for row in report["bands"]) == totals[key]

    comparison = report["comparison"]
    discounted, undiscounted = comparison["discounted"], comparison["undiscounted"]
    assert discounted["list_cents"] == 80_000
    assert discounted["discount_cents"] == 19_000
    assert discounted["discount_percent"] == 23.75
    assert discounted["conversion_percent"] == 83.33
    assert discounted["completion_percent"] == 66.67
    assert discounted["realized_cents"] == 50_000
    assert discounted["collection_percent"] == 88.46
    assert undiscounted["list_cents"] == 13_000
    assert undiscounted["conversion_percent"] == 50.0
    assert undiscounted["realized_per_line_day_cents"] == 4000.0
    assert comparison["premium"]["discount_cents"] == -800
    assert comparison["conversion_difference_points"] == 33.33
    assert comparison["completion_difference_points"] == 16.67
    assert comparison["collection_difference_points"] == -11.54
    assert comparison["realized_per_line_day_difference_cents"] == 545.45

    codes = report["discount_codes"]
    assert codes["uses"] == 3
    assert codes["codes"] == 2
    assert codes["customers"] == 2
    assert codes["quoted_cents"] == 45_000
    assert codes["discount_cents"] == 3_500
    assert codes["total_cents"] == 41_500
    assert codes["discount_percent"] == 7.78
    assert codes["unreadable_uses"] == 1
    by_code = {row["code"]: row for row in codes["by_code"]}
    assert by_code["SAVE10"]["uses"] == 2
    assert by_code["SAVE10"]["discount_percent"] == 10.0
    assert by_code["SAVE10"]["average_discount_cents"] == 1500.0
    assert by_code["FLAT5"]["discount_percent"] == 3.33

    ranked = [entry["reservation_id"] for entry in report["reservations"]]
    assert ranked == [7, 3, 2, 1, 9, 10, 5, 6, 4, 8]
    entries = {entry["reservation_id"]: entry for entry in report["reservations"]}
    assert entries[3]["ever_confirmed"] is True
    assert entries[3]["outcome"] == "cancelled"
    assert entries[8]["band"] == "no_list"
    assert entries[8]["discount_percent"] is None


def test_filters_limit_single_rows(store: Store) -> None:
    _seed(store)
    acme = discount_effectiveness_report(store, START, END, customer_code="ACME")
    assert acme["totals"]["reservations"] == 3
    assert acme["totals"]["list_cents"] == 50_000
    assert acme["totals"]["gross_discount_cents"] == 13_000
    assert acme["totals"]["realized_cents"] == 32_000
    south = discount_effectiveness_report(store, START, END, depot_code="SOUTH")
    assert south["totals"]["reservations"] == 4
    assert south["totals"]["list_cents"] == 35_000
    assert south["totals"]["quoted_cents"] == 29_000
    power = discount_effectiveness_report(store, START, END, category_code="POWER")
    assert power["totals"]["reservations"] == 3
    assert power["totals"]["list_cents"] == 50_000
    limited = discount_effectiveness_report(store, START, END, limit=2)
    assert limited["totals"]["reservations"] == 10
    assert [e["reservation_id"] for e in limited["reservations"]] == [7, 3]
    assert limited["truncated"] is True
    single = reservation_discount_effectiveness(store, 2)
    assert single["rank"] is None
    assert single["band"] == "standard"
    assert single["discount_cents"] == 5_000
    assert single["discount_percent"] == 25.0
    assert single["realized_cents"] == 14_000
    assert single["outstanding_cents"] == 5_000
    rows = discount_effectiveness_rows(discount_effectiveness_report(store, START, END))
    assert sum(row["discount_cents"] for row in rows) == 15_200
    assert rows[0]["reservation_id"] == 7
    offset = discount_effectiveness_report(
        store, "2026-02-01T02:00:00+02:00", "2026-03-01T02:00:00+02:00"
    )
    assert offset["totals"]["list_cents"] == 101_000


def test_ineffective_band(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "ACME")
    gen = insert_asset(store, "GEN-1", depot, category, daily_rate_cents=10_000)
    _booking(
        store,
        1,
        customer,
        [(gen, 10_000)],
        status="fulfilled",
        quoted_cents=10_000,
        created_at="2026-02-01T09:00:00Z",
        starts_at="2026-02-02T09:00:00Z",
        ends_at="2026-02-03T09:00:00Z",
        rental_status="returned",
    )
    insert_charge(store, 1, "rental", 10_000, "2026-02-02T09:00:00Z")
    for booking_id in (2, 3, 4):
        _booking(
            store,
            booking_id,
            customer,
            [(gen, 10_000)],
            status="cancelled",
            quoted_cents=6_000,
            created_at="2026-02-02T09:00:00Z",
            starts_at="2026-02-09T09:00:00Z",
            ends_at="2026-02-10T09:00:00Z",
        )
    report = discount_effectiveness_report(store, START, END)
    bands = {row["band"]: row for row in report["bands"]}
    assert bands["deep"]["reservations"] == 3
    assert bands["deep"]["assessment"] == "ineffective"
    assert report["comparison"]["conversion_difference_points"] == -100.0
    assert report["comparison"]["realized_per_line_day_difference_cents"] == -10_000.0
    assert "discounted_conversion_below_undiscounted" in report["reasons"]
    assert "discounted_yield_below_undiscounted" in report["reasons"]


def test_empty_and_validation(store: Store) -> None:
    report = discount_effectiveness_report(store, START, END)
    assert report["totals"]["reservations"] == 0
    assert report["totals"]["conversion_percent"] is None
    assert report["totals"]["return_on_discount_percent"] is None
    assert report["comparison"]["conversion_difference_points"] is None
    assert report["discount_codes"]["uses"] == 0
    assert report["reasons"] == []
    assert report["reservations"] == []
    with raises_code(ValidationError, "bad_window"):
        discount_effectiveness_report(store, END, START)
    with raises_code(ValidationError, "bad_window"):
        discount_effectiveness_report(store, "2020-01-01T00:00:00Z", "2031-01-01T00:00:00Z")
    with raises_code(ValidationError, "bad_int"):
        discount_effectiveness_report(store, START, END, limit=10**5000)
    with raises_code(ValidationError, "bad_int"):
        discount_effectiveness_report(store, START, END, limit=True)
    with raises_code(ValidationError, "bad_time"):
        discount_effectiveness_report(store, "2026-02-01T00:00:00.5Z", END)
    with raises_code(NotFoundError, "customer_not_found"):
        discount_effectiveness_report(store, START, END, customer_code="NOWHERE")
    with raises_code(NotFoundError, "depot_not_found"):
        discount_effectiveness_report(store, START, END, depot_code="NOWHERE")
    with raises_code(NotFoundError, "category_not_found"):
        discount_effectiveness_report(store, START, END, category_code="NOWHERE")
    with raises_code(NotFoundError, "reservation_not_found"):
        reservation_discount_effectiveness(store, 99)
    with raises_code(ValidationError, "bad_int"):
        reservation_discount_effectiveness(store, 10**5000)
    with raises_code(ValidationError, "bad_report"):
        discount_effectiveness_rows({"reservations": [{"reservation_id": 1}]})

    class OffsetLess(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta | None:
            return None

    with raises_code(ValidationError, "bad_time"):
        discount_effectiveness_report(
            store,
            datetime(2026, 2, 1, tzinfo=OffsetLess()),
            datetime(2026, 3, 1, tzinfo=timezone.utc),
        )
