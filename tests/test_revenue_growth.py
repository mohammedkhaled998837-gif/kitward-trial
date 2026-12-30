"""Revenue growth: exact window against prior window."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import audit_count, insert_customer, raises_code
from kitward.errors import ValidationError
from kitward.revenue_growth import revenue_growth_report, revenue_growth_rows
from kitward.store import Store

START = "2026-03-01T00:00:00Z"
END = "2026-03-29T00:00:00Z"


def _rental(store: Store, customer_id: int, at: str) -> int:
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, "
        "deposit_cents, created_at) VALUES (?, ?, ?, 'fulfilled', 0, 0, ?)",
        (customer_id, at, "2027-01-01T09:00:00Z", at),
    )
    reservation_id = int(cursor.lastrowid or 0)
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
        "deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)",
        (reservation_id, at, at, at, at),
    )
    store.connection.commit()
    return int(cursor.lastrowid or 0)


def _charge(store: Store, rental_id: int, kind: str, cents: int, at: str) -> None:
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
        "VALUES (?, ?, ?, '', ?)",
        (rental_id, kind, cents, at),
    )
    store.connection.commit()


@pytest.fixture
def world(store: Store) -> Store:
    acme = insert_customer(store, "ACME")
    beta = insert_customer(store, "BETA")
    prior_one = _rental(store, acme, "2026-02-10T09:00:00Z")
    prior_two = _rental(store, beta, "2026-02-12T09:00:00Z")
    _charge(store, prior_one, "rental", 30000, "2026-02-10T09:00:00Z")
    _charge(store, prior_one, "rental", -1000, "2026-02-11T09:00:00Z")
    _charge(store, prior_two, "late", 2000, "2026-02-12T09:00:00Z")
    current_one = _rental(store, acme, "2026-03-10T09:00:00Z")
    current_two = _rental(store, beta, "2026-03-12T09:00:00Z")
    current_three = _rental(store, acme, "2026-03-15T09:00:00Z")
    _charge(store, current_one, "rental", 45000, "2026-03-10T09:00:00Z")
    _charge(store, current_one, "rental", -2000, "2026-03-11T09:00:00Z")
    _charge(store, current_two, "late", 3000, "2026-03-12T09:00:00Z")
    _charge(store, current_two, "damage", 5000, "2026-03-12T10:00:00Z")
    _charge(store, current_three, "delivery", 1000, "2026-03-15T09:00:00Z")
    _charge(store, current_three, "rental", 99999, "2026-04-01T09:00:00Z")
    return store


def test_growth_exact(world: Store) -> None:
    before = audit_count(world)
    report = revenue_growth_report(world, START, END)
    assert audit_count(world) == before
    assert report["prior_starts_at"] == "2026-02-01T00:00:00Z"
    assert report["window_days"] == 28.0
    current, prior = report["current"], report["prior"]
    assert (current["gross_cents"], current["credits_cents"], current["net_cents"]) == (
        54000,
        2000,
        52000,
    )
    assert (prior["gross_cents"], prior["credits_cents"], prior["net_cents"]) == (
        32000,
        1000,
        31000,
    )
    assert current["credit_rate_percent"] == 3.7
    assert current["net_per_day_cents"] == 1857.14
    assert current["annualised_net_cents"] == 677857.14
    totals = report["totals"]
    assert totals["net_change_cents"] == 21000
    assert totals["growth_percent"] == 67.74
    assert totals["gross_growth_percent"] == 68.75
    assert totals["band"] == "surging"
    assert totals["hires"] == 3
    assert totals["prior_hires"] == 2
    assert totals["customers_billed"] == 2
    assert totals["net_per_hire_cents"] == 17333.33
    assert totals["prior_net_per_hire_cents"] == 15500.0
    assert totals["volume_effect_cents"] == 15500.0
    assert totals["rate_effect_cents"] == 5500.0
    assert totals["largest_driver"] == "rental"
    assert totals["reasons"] == []

    kinds = {entry["kind"]: entry for entry in report["by_kind"]}
    assert sum(entry["change_cents"] for entry in kinds.values()) == 21000
    assert kinds["rental"]["current_cents"] == 43000
    assert kinds["rental"]["prior_cents"] == 29000
    assert kinds["rental"]["contribution_percent"] == 66.67
    assert kinds["rental"]["rank"] == 1
    assert kinds["damage"]["band"] == "new"
    assert kinds["damage"]["growth_percent"] is None
    assert kinds["damage"]["contribution_percent"] == 23.81
    assert kinds["late"]["growth_percent"] == 50.0
    assert kinds["cleaning"]["band"] == "dormant"

    months = {entry["month"]: entry for entry in report["by_month"]}
    assert months["2026-02"]["net_cents"] == 31000
    assert months["2026-02"]["growth_percent"] is None
    assert months["2026-03"]["net_cents"] == 52000
    assert months["2026-03"]["growth_percent"] == 67.74


def test_rows_limit(world: Store) -> None:
    limited = revenue_growth_report(world, START, END, limit=2)
    assert [entry["kind"] for entry in limited["by_kind"]] == ["rental", "damage"]
    assert limited["totals"]["net_change_cents"] == 21000
    assert len(revenue_growth_rows(limited)) == 2
    with raises_code(ValidationError, "bad_report"):
        revenue_growth_rows({})


def test_validation(world: Store) -> None:
    with raises_code(ValidationError, "bad_window"):
        revenue_growth_report(world, END, START)
    with raises_code(ValidationError, "bad_int"):
        revenue_growth_report(world, START, END, limit=10**5000)
    with raises_code(ValidationError, "bad_int"):
        revenue_growth_report(world, START, END, limit=True)
    with raises_code(ValidationError, "bad_time"):
        revenue_growth_report(world, "2026-03-01T00:00:00.500Z", END)

    class OffsetLess(tzinfo):
        def utcoffset(self, dt: object) -> timedelta | None:
            return None

    with raises_code(ValidationError, "bad_time"):
        revenue_growth_report(world, datetime(2026, 3, 1, tzinfo=OffsetLess()), END)
    offset = revenue_growth_report(
        world, datetime(2026, 3, 1, tzinfo=timezone(timedelta(hours=2))), END
    )
    assert offset["starts_at"] == "2026-02-28T22:00:00Z"


def test_empty(store: Store) -> None:
    report = revenue_growth_report(store, START, END)
    assert report["current"]["net_cents"] == 0
    assert report["totals"]["growth_percent"] is None
    assert report["totals"]["band"] == "dormant"
    assert report["totals"]["volume_effect_cents"] is None
    assert report["totals"]["largest_driver"] is None
    assert [entry["net_cents"] for entry in report["by_month"]] == [0, 0]
