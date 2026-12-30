"""Order-book and demand scenarios through the CLI, exact figures.

Three depot stories: bookings counted in the month they were taken
with one cancellation beside them, the same February demand agreed
by every demand view, and a category month split exactly into
booked, maintenance and idle time with health answering ok.
"""

from __future__ import annotations

from conftest import (
    Capsys,
    cancel_reservation_cli,
    cli_ok,
    complete_maintenance_cli,
    confirm_reservation_cli,
    create_kit_cli,
    create_reservation_cli,
    report_cli,
    schedule_maintenance_cli,
    seed_cli,
    start_maintenance_cli,
)
from conftest import hire_and_settle_cli as _hire_and_settle

FLEET = (
    ("GEN-1", "Generator", "100.00", "500.00", "5000.00"),
    ("DRILL-1", "Rotary drill", "25.00", "100.00", "450.00"),
)

# Bookings are a creation cohort: taken today, in December 2026,
# for February hires, so the order-book window starts in December.
ORDER_BOOK = ("--from", "2026-12-01T00:00:00Z", "--to", "2027-04-01T00:00:00Z")
QUARTER = ("--from", "2027-01-01T00:00:00Z", "--to", "2027-04-01T00:00:00Z")
DAY = 86_400


def test_order_book_counts_creation_month_and_cancellation(db: str, capsys: Capsys) -> None:
    seed_cli(db, capsys, assets=FLEET)

    # Three February bookings taken today: the generator confirmed,
    # the generator again confirmed then cancelled, the drill left
    # as a draft. Each hire is two days.
    kept = create_reservation_cli(
        db, capsys, "CUST-1", "2027-02-01T09:00:00Z", "2027-02-03T09:00:00Z", "GEN-1"
    )
    confirm_reservation_cli(db, capsys, str(kept["id"]))
    dropped = create_reservation_cli(
        db, capsys, "CUST-1", "2027-02-08T09:00:00Z", "2027-02-10T09:00:00Z", "GEN-1"
    )
    confirm_reservation_cli(db, capsys, str(dropped["id"]))
    cancelled = cancel_reservation_cli(db, capsys, str(dropped["id"]))
    assert cancelled["status"] == "cancelled"
    create_reservation_cli(
        db, capsys, "CUST-1", "2027-02-01T09:00:00Z", "2027-02-03T09:00:00Z", "DRILL-1"
    )

    # The asset order book lands all three in December, the month
    # they were taken, not February, the month of the hires. Only
    # the kept booking carries firm time and quoted money.
    trend = report_cli(db, capsys, "asset-booking-trend", *ORDER_BOOK)
    assets = {row["asset_code"]: row for row in trend["assets"]}
    gen = assets["GEN-1"]
    assert [month["label"] for month in gen["months"]] == [
        "2026-12",
        "2027-01",
        "2027-02",
        "2027-03",
    ]
    assert [month["bookings"] for month in gen["months"]] == [2, 0, 0, 0]
    assert gen["bookings"] == 2
    assert gen["confirmed"] == 1
    assert gen["cancelled"] == 1
    assert gen["firm_bookings"] == 1
    assert gen["firm_percent"] == 50.0
    assert gen["cancellation_percent"] == 50.0
    assert gen["booked_seconds"] == 2 * DAY
    assert gen["quoted_cents"] == 20_000
    drill = assets["DRILL-1"]
    assert drill["bookings"] == 1
    assert drill["draft"] == 1
    assert drill["firm_bookings"] == 0
    assert drill["booked_seconds"] == 0
    assert drill["quoted_cents"] == 0
    assert trend["totals"]["bookings"] == 3
    assert trend["totals"]["quoted_cents"] == 20_000

    # The customer cancellation read judges the same cohort: one of
    # three bookings lost, two asset-days and 200.00 of quoted
    # value released, the draft still in the denominator.
    cancellations = report_cli(db, capsys, "customer-cancellation-trend", *ORDER_BOOK)
    customer = cancellations["customers"][0]
    assert customer["customer_code"] == "CUST-1"
    assert customer["bookings"] == 3
    assert customer["cancelled"] == 1
    assert customer["kept"] == 2
    assert customer["cancellation_rate_percent"] == 33.33
    assert customer["released_asset_seconds"] == 2 * DAY
    assert customer["cancelled_quoted_cents"] == 20_000
    assert cancellations["totals"]["bookings"] == 3
    assert cancellations["totals"]["cancelled"] == 1


def test_every_demand_view_agrees_on_the_same_february(db: str, capsys: Capsys) -> None:
    seed_cli(db, capsys, assets=FLEET)
    create_kit_cli(db, capsys, "KIT-1", "Site kit", "GEN-1", "DRILL-1")

    # The kit out whole for two days, then the generator alone for
    # three: seven asset-days of gross demand, all in February.
    _hire_and_settle(
        db,
        capsys,
        "2027-02-01T09:00:00Z",
        "2027-02-03T09:00:00Z",
        "GEN-1",
        "DRILL-1",
        deposit="600.00",
        amount="250.00",
    )
    _hire_and_settle(
        db,
        capsys,
        "2027-02-08T09:00:00Z",
        "2027-02-11T09:00:00Z",
        "GEN-1",
        deposit="500.00",
        amount="300.00",
    )

    # Asset view: the generator carries five of the seven days.
    asset = report_cli(db, capsys, "asset-demand-trend", *QUARTER)
    by_asset = {row["asset_code"]: row for row in asset["assets"]}
    assert by_asset["GEN-1"]["demand_seconds"] == 5 * DAY
    assert by_asset["DRILL-1"]["demand_seconds"] == 2 * DAY
    assert [month["demand_asset_days"] for month in by_asset["GEN-1"]["months"]] == [0.0, 5.0, 0.0]
    assert asset["totals"]["demand_seconds"] == 7 * DAY

    # Customer, depot, category and kit views total the same seven
    # days; no view invents or loses demand.
    customer = report_cli(db, capsys, "customer-demand-trend", *QUARTER)
    assert customer["customers"][0]["demand_seconds"] == 7 * DAY
    assert customer["totals"]["demand_seconds"] == 7 * DAY
    depot = report_cli(db, capsys, "depot-demand-trend", *QUARTER)
    assert depot["depots"][0]["demand_seconds"] == 7 * DAY
    assert depot["totals"]["demand_seconds"] == 7 * DAY
    category = report_cli(db, capsys, "category-demand-trend", *QUARTER)
    assert category["categories"][0]["demand_seconds"] == 7 * DAY
    assert category["totals"]["demand_seconds"] == 7 * DAY
    kit = report_cli(db, capsys, "kit-demand-trend", *QUARTER)
    assert kit["kits"][0]["demand_seconds"] == 7 * DAY
    assert kit["totals"]["demand_seconds"] == 7 * DAY


def test_category_month_splits_exactly_and_health_answers(db: str, capsys: Capsys) -> None:
    seed_cli(db, capsys, assets=FLEET)

    # Two generator days out in February, one day in the workshop;
    # the drill never moves.
    _hire_and_settle(
        db,
        capsys,
        "2027-02-01T09:00:00Z",
        "2027-02-03T09:00:00Z",
        "GEN-1",
        deposit="500.00",
        amount="200.00",
    )
    status, order = schedule_maintenance_cli(
        db,
        capsys,
        "GEN-1",
        kind="service",
        starts_at="2027-02-10T09:00:00Z",
        ends_at="2027-02-11T09:00:00Z",
        cost="40.00",
    )
    assert status == 0, order
    start_maintenance_cli(db, capsys, str(order["id"]))
    done = complete_maintenance_cli(db, capsys, str(order["id"]), cost="40.00")
    assert done["status"] == "done"

    # Category exposure is both assets for the whole quarter: 180
    # asset-days splitting into 2 booked, 1 maintenance, 0 transfer
    # and 177 idle, February carrying all the movement.
    trend = report_cli(db, capsys, "category-utilization-trend", *QUARTER)
    tools = trend["categories"][0]
    assert tools["category_code"] == "TOOLS"
    february = tools["months"][1]
    assert february["month"] == "2027-02"
    assert february["exposure_seconds"] == 56 * DAY
    assert february["booked_seconds"] == 2 * DAY
    assert february["maintenance_seconds"] == 1 * DAY
    assert february["transfer_seconds"] == 0
    assert february["idle_seconds"] == 53 * DAY
    assert february["utilization_percent"] == 3.57
    for month in tools["months"]:
        assert (
            month["booked_seconds"]
            + month["maintenance_seconds"]
            + month["transfer_seconds"]
            + month["idle_seconds"]
            == month["exposure_seconds"]
        )
    assert tools["exposure_seconds"] == 180 * DAY
    assert tools["booked_seconds"] == 2 * DAY
    assert tools["maintenance_seconds"] == 1 * DAY
    assert tools["idle_seconds"] == 177 * DAY
    assert tools["utilization_percent"] == 1.11
    assert trend["totals"]["exposure_seconds"] == 180 * DAY
    assert trend["totals"]["booked_seconds"] == 2 * DAY

    # The same database answers health clean: integrity, foreign
    # keys and schema all pass after the quarter's work.
    health = cli_ok(db, capsys, "health")
    assert health["status"] == "ok"
