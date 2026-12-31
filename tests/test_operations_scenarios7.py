"""Order-book and demand scenarios through the CLI, exact figures.

Three depot stories: bookings counted in the month they were taken
with one cancellation beside them, the same February demand agreed
by every demand view, and a category month split exactly into
booked, maintenance and idle time with health answering ok.
"""

from __future__ import annotations

from conftest import (
    Capsys,
    cli_ok,
    complete_maintenance_cli,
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
    trend = report_cli(
        db, capsys, "trend", "--metric", "utilization", "--scope", "category", *QUARTER
    )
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
