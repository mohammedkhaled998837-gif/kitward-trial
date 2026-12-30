"""Customer growth: exact window against prior window."""

from __future__ import annotations

from datetime import timedelta, timezone, tzinfo

import pytest

from conftest import audit_count, insert_customer, raises_code
from kitward.customer_growth import customer_growth, growth_report, growth_rows
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = "2026-03-01T00:00:00Z"
END = "2026-03-29T00:00:00Z"


def _hire(store: Store, customer_id: int, at: str, cents: int) -> None:
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, "
        "deposit_cents, created_at) VALUES (?, ?, ?, 'fulfilled', ?, 0, ?)",
        (customer_id, at, "2027-01-01T09:00:00Z", cents, at),
    )
    reservation_id = int(cursor.lastrowid or 0)
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
        "deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)",
        (reservation_id, at, at, at, at),
    )
    rental_id = int(cursor.lastrowid or 0)
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
        "VALUES (?, 'rental', ?, '', ?)",
        (rental_id, cents, at),
    )
    store.connection.commit()


@pytest.fixture
def world(store: Store) -> Store:
    acme = insert_customer(store, "ACME")
    beta = insert_customer(store, "BETA")
    gamma = insert_customer(store, "GAMMA")
    insert_customer(store, "NEVER")
    _hire(store, acme, "2026-02-10T09:00:00Z", 20000)
    _hire(store, acme, "2026-03-10T09:00:00Z", 30001)
    _hire(store, beta, "2026-02-10T09:00:00Z", 10000)
    _hire(store, gamma, "2026-03-10T09:00:00Z", 5000)
    return store


def test_growth_exact(world: Store) -> None:
    before = audit_count(world)
    report = growth_report(world, START, END)
    assert audit_count(world) == before
    rows = {e["customer_code"]: e for e in report["customers"]}
    assert rows["ACME"]["growth_percent"] == 50.01
    assert rows["ACME"]["band"] == "surging"
    assert rows["ACME"]["rank"] == 1
    assert rows["BETA"]["band"] == "lost"
    assert rows["BETA"]["growth_percent"] == -100.0
    assert rows["GAMMA"]["band"] == "new"
    assert rows["GAMMA"]["growth_percent"] is None
    assert rows["NEVER"]["band"] == "dormant"
    totals = report["totals"]
    assert totals["current_cents"] == 35001
    assert totals["prior_cents"] == 30000
    assert totals["change_cents"] == 5001
    assert totals["growth_percent"] == 16.67
    assert rows["ACME"]["contribution_percent"] == 199.98
    assert report["prior_starts_at"] == "2026-02-01T00:00:00Z"


def test_single_rows_limit(world: Store) -> None:
    assert customer_growth(world, "ACME", START, END)["rank"] == 1
    with pytest.raises(NotFoundError):
        customer_growth(world, "NOPE", START, END)
    limited = growth_report(world, START, END, limit=1)
    assert len(limited["customers"]) == 1
    assert limited["totals"]["current_cents"] == 35001
    assert len(growth_rows(limited)) == 1
    with raises_code(ValidationError, "bad_report"):
        growth_rows({})


def test_validation(world: Store) -> None:
    with raises_code(ValidationError, "bad_window"):
        growth_report(world, END, START)
    with raises_code(ValidationError, "bad_int"):
        growth_report(world, START, END, limit=10**5000)
    with raises_code(ValidationError, "bad_time"):
        growth_report(world, "2026-03-01T00:00:00.500Z", END)

    class OffsetLess(tzinfo):
        def utcoffset(self, dt: object) -> timedelta | None:
            return None

    from datetime import datetime

    with raises_code(ValidationError, "bad_time"):
        growth_report(world, datetime(2026, 3, 1, tzinfo=OffsetLess()), END)
    offset = growth_report(world, datetime(2026, 3, 1, tzinfo=timezone(timedelta(hours=2))), END)
    assert offset["starts_at"] == "2026-02-28T22:00:00Z"


def test_empty(store: Store) -> None:
    report = growth_report(store, START, END)
    assert report["totals"]["current_cents"] == 0
    assert report["totals"]["growth_percent"] is None
