"""Customer wallet: exact credit, custody and exposure positions."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import audit_count, insert_customer, raises_code
from kitward.customer_wallet import customer_wallet, wallet_report, wallet_rows
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

AS_OF = "2026-07-01T00:00:00Z"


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
    return int(cursor.lastrowid or 0)


def _charge(store: Store, rental_id: int, cents: int, at: str) -> None:
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
        "VALUES (?, 'rental', ?, '', ?)",
        (rental_id, cents, at),
    )


def _pay(
    store: Store,
    customer_id: int,
    rental_id: int | None,
    kind: str,
    cents: int,
    at: str,
    note: str = "",
) -> None:
    store.connection.execute(
        "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, method, note, "
        "created_at) VALUES (?, ?, ?, ?, 'card', ?, ?)",
        (customer_id, rental_id, kind, cents, note, at),
    )


@pytest.fixture
def world(store: Store) -> Store:
    credit = insert_customer(store, "CREDIT-1")
    covered = insert_customer(store, "COVERED-1", credit_limit_cents=10000)
    exposed = insert_customer(store, "EXPOSED-1", blocked=1)
    settled = insert_customer(store, "SETTLED-1")
    insert_customer(store, "NEVER")
    future = insert_customer(store, "FUTURE-1")
    store.connection.execute(
        "UPDATE customers SET created_at = '2026-08-01T00:00:00Z' WHERE id = ?", (future,)
    )

    rental = _rental(store, credit, "2026-02-10T09:00:00Z")
    _charge(store, rental, 20000, "2026-02-10T09:00:00Z")
    _pay(store, credit, rental, "deposit", 50000, "2026-02-10T09:00:00Z")
    _pay(store, credit, rental, "payment", 35000, "2026-02-11T09:00:00Z")
    _pay(store, credit, rental, "refund", 50000, "2026-02-12T09:00:00Z", "deposit refund")

    rental = _rental(store, covered, "2026-06-10T09:00:00Z")
    _charge(store, rental, 30000, "2026-06-10T09:00:00Z")
    _pay(store, covered, rental, "deposit", 25000, "2026-06-10T09:00:00Z")
    _pay(store, covered, rental, "payment", 10000, "2026-06-11T09:00:00Z")

    rental = _rental(store, exposed, "2026-06-20T09:00:00Z")
    _charge(store, rental, 40000, "2026-06-20T09:00:00Z")
    _pay(store, exposed, rental, "deposit", 10000, "2026-06-20T09:00:00Z")
    _pay(store, exposed, rental, "refund", 15000, "2026-06-21T09:00:00Z", "Deposit Refund")

    rental = _rental(store, settled, "2026-06-01T09:00:00Z")
    _charge(store, rental, 12000, "2026-06-01T09:00:00Z")
    _pay(store, settled, rental, "payment", 11000, "2026-06-02T09:00:00Z")
    _pay(store, settled, rental, "refund", 1000, "2026-06-03T09:00:00Z", "goodwill")
    _pay(store, settled, rental, "writeoff", 2000, "2026-06-04T09:00:00Z")
    store.connection.commit()
    return store


def test_wallet_exact(world: Store) -> None:
    before = audit_count(world)
    report = wallet_report(world, as_of=AS_OF)
    assert audit_count(world) == before
    rows = {row["customer_code"]: row for row in report["customers"]}

    credit = rows["CREDIT-1"]
    assert credit["band"] == "in_credit"
    assert credit["balance_cents"] == -15000
    assert credit["wallet_credit_cents"] == 15000
    assert credit["custody_cents"] == 0
    assert credit["total_customer_funds_cents"] == 15000
    assert credit["reasons"] == ["credit_idle"]
    assert credit["days_since_movement"] == 138
    assert credit["window"]["payments_cents"] == 0

    covered = rows["COVERED-1"]
    assert covered["band"] == "owing_covered"
    assert covered["owed_cents"] == 20000
    assert covered["custody_cents"] == 25000
    assert covered["net_exposure_cents"] == -5000
    assert covered["credit_headroom_cents"] == -10000
    assert covered["credit_utilisation_percent"] == 200.0
    assert covered["reasons"] == ["over_credit_limit", "custody_covers_balance"]
    assert covered["window"]["charges_cents"] == 30000
    assert covered["window"]["deposits_cents"] == 25000

    exposed = rows["EXPOSED-1"]
    assert exposed["band"] == "owing_exposed"
    assert exposed["rank"] == 1
    assert exposed["owed_cents"] == 40000
    assert exposed["custody_cents"] == 0
    assert exposed["over_refunded_cents"] == 5000
    assert exposed["over_refunded_rentals"] == 1
    assert exposed["reasons"] == ["blocked_customer", "over_refunded_deposits"]
    assert exposed["refunds_cents"] == 0

    assert rows["SETTLED-1"]["band"] == "settled"
    assert rows["SETTLED-1"]["balance_cents"] == 0
    assert rows["NEVER"]["band"] == "dormant"
    assert rows["NEVER"]["last_movement_at"] is None

    totals = report["totals"]
    assert totals["customer_count"] == 5
    assert totals["excluded_count"] == 1
    assert totals["owed_cents"] == 60000
    assert totals["wallet_credit_cents"] == 15000
    assert totals["custody_cents"] == 25000
    assert totals["balance_cents"] == 45000
    assert totals["total_customer_funds_cents"] == 40000
    assert totals["net_exposure_cents"] == 35000
    assert totals["over_refunded_cents"] == 5000
    assert totals["band_counts"] == {
        "owing_exposed": 1,
        "owing_covered": 1,
        "in_credit": 1,
        "settled": 1,
        "dormant": 1,
    }
    assert totals["watchlist"] == ["EXPOSED-1", "COVERED-1"]


def test_wallet_past_instant_and_limit(world: Store) -> None:
    report = wallet_report(world, as_of="2026-03-01T00:00:00Z")
    rows = {row["customer_code"]: row for row in report["customers"]}
    assert rows["CREDIT-1"]["wallet_credit_cents"] == 15000
    assert rows["COVERED-1"]["band"] == "dormant"
    assert report["totals"]["owed_cents"] == 0
    assert report["totals"]["excluded_count"] == 1

    capped = wallet_report(world, as_of=AS_OF, limit=1)
    assert [row["customer_code"] for row in capped["customers"]] == ["EXPOSED-1"]
    assert capped["totals"]["owed_cents"] == 60000


def test_wallet_single_rows_and_offset(world: Store) -> None:
    single = customer_wallet(world, "COVERED-1", as_of=AS_OF)
    assert single["rank"] == 5
    assert single["net_exposure_cents"] == -5000
    with raises_code(NotFoundError, "customer_not_found"):
        customer_wallet(world, "NOPE", as_of=AS_OF)
    with raises_code(ValidationError, "bad_time"):
        customer_wallet(world, "FUTURE-1", as_of=AS_OF)

    rows = wallet_rows(wallet_report(world, as_of=AS_OF))
    assert rows[0]["customer_code"] == "EXPOSED-1"
    assert rows[0]["window_charges_cents"] == 40000
    assert rows[0]["reasons"] == "blocked_customer,over_refunded_deposits"
    with raises_code(ValidationError, "bad_report"):
        wallet_rows({"customers": []})

    offset = wallet_report(
        world, as_of=datetime(2026, 7, 1, 2, 0, tzinfo=timezone(timedelta(hours=2)))
    )
    assert offset["as_of"] == AS_OF
    assert offset["totals"] == wallet_report(world, as_of=AS_OF)["totals"]


def test_wallet_empty_and_validation(store: Store) -> None:
    report = wallet_report(store, as_of=AS_OF)
    assert report["customers"] == []
    assert report["totals"]["balance_cents"] == 0
    assert report["totals"]["watchlist"] == []

    class _NoOffset(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta | None:
            return None

    for bad in (0, 3651, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            wallet_report(store, as_of=AS_OF, window_days=bad)  # type: ignore[arg-type]
    for bad_limit in (0, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            wallet_report(store, as_of=AS_OF, limit=bad_limit)
    with raises_code(ValidationError, "bad_time"):
        wallet_report(store, as_of="2026-07-01T00:00:00.5Z")
    with raises_code(ValidationError, "bad_time"):
        wallet_report(store, as_of=datetime(2026, 7, 1))
    with raises_code(ValidationError, "bad_time"):
        wallet_report(store, as_of=datetime(2026, 7, 1, tzinfo=_NoOffset()))
