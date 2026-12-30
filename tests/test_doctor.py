from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from kitward.doctor import doctor
from kitward.errors import ValidationError
from kitward.store import Store

UTC = timezone.utc
NOW = datetime(2026, 3, 10, 9, 0, tzinfo=UTC)
CREATED = "2026-03-01T09:00:00Z"


# A world with known findings; every expected count derives from it.
# NOW is 2026-03-10T09:00:00Z. Deliberate near-misses sit beside each
# finding: a balance exactly at its limit, a zero (unenforced) credit
# limit, a retired asset past its interval, a fully refunded deposit, a
# delivery scheduled exactly at NOW, a blocked customer's booking ending
# exactly at NOW, and waitlist entries that are past, blocked, on a
# maintenance asset or behind a booking. Only the CREATED constant is
# interpolated, never input.
_SEED_SQL = """
        INSERT INTO depots (id, code, name, created_at)
        VALUES (1, 'north', 'North Depot', '{CREATED}');
        INSERT INTO categories (id, code, name, created_at)
        VALUES (1, 'power', 'Power tools', '{CREATED}');
        INSERT INTO customers
            (id, code, name, credit_limit_cents, blocked, created_at)
        VALUES
            (1, 'acme', 'Acme Builders', 10000, 0, '{CREATED}'),
            (2, 'globex', 'Globex', 0, 0, '{CREATED}'),
            (3, 'blockedco', 'Blocked Co', 5000, 1, '{CREATED}'),
            (4, 'exactco', 'Exact Co', 7000, 0, '{CREATED}');
        INSERT INTO assets
            (id, code, name, category_id, depot_id, daily_rate_cents,
             deposit_cents, replacement_cents, meter_hours,
             service_interval_hours, last_service_meter, status, created_at)
        VALUES
            (1, 'gen-1', 'Generator', 1, 1, 5000, 20000, 900000, 500, 250, 200,
             'available', '{CREATED}'),
            (2, 'saw-1', 'Saw', 1, 1, 1500, 5000, 120000, 100, 250, 0,
             'available', '{CREATED}'),
            (3, 'mix-1', 'Mixer', 1, 1, 3000, 10000, 400000, 1000, 100, 0,
             'maintenance', '{CREATED}'),
            (4, 'old-1', 'Retired drill', 1, 1, 1000, 2000, 50000, 9999, 10, 0,
             'retired', '{CREATED}'),
            (5, 'drill-1', 'Drill', 1, 1, 2000, 8000, 150000, 40, NULL, 0,
             'available', '{CREATED}'),
            (6, 'pump-1', 'Pump', 1, 1, 2500, 9000, 200000, 60, NULL, 0,
             'available', '{CREATED}'),
            (7, 'lift-1', 'Lift', 1, 1, 8000, 30000, 1500000, 80, NULL, 0,
             'maintenance', '{CREATED}');
        INSERT INTO reservations
            (id, customer_id, starts_at, ends_at, status, created_at)
        VALUES
            (1, 1, '2026-03-05T09:00:00Z', '2026-03-08T09:00:00Z',
             'fulfilled', '{CREATED}'),
            (2, 2, '2026-03-06T09:00:00Z', '2026-03-09T09:00:00Z',
             'fulfilled', '{CREATED}'),
            (3, 2, '2026-03-09T09:00:00Z', '2026-03-12T09:00:00Z',
             'fulfilled', '{CREATED}'),
            (4, 4, '2026-02-20T09:00:00Z', '2026-02-22T09:00:00Z',
             'fulfilled', '{CREATED}'),
            (5, 1, '2026-02-10T09:00:00Z', '2026-02-12T09:00:00Z',
             'fulfilled', '{CREATED}'),
            (6, 1, '2026-02-15T09:00:00Z', '2026-02-17T09:00:00Z',
             'fulfilled', '{CREATED}'),
            (7, 3, '2026-03-12T09:00:00Z', '2026-03-13T09:00:00Z',
             'confirmed', '{CREATED}'),
            (8, 3, '2026-03-20T09:00:00Z', '2026-03-21T09:00:00Z',
             'draft', '{CREATED}'),
            (9, 3, '2026-03-09T09:00:00Z', '2026-03-10T09:00:00Z',
             'confirmed', '{CREATED}'),
            (10, 1, '2026-03-15T09:00:00Z', '2026-03-17T09:00:00Z',
             'confirmed', '{CREATED}'),
            (11, 2, '2026-03-18T09:00:00Z', '2026-03-19T09:00:00Z',
             'confirmed', '{CREATED}'),
            (12, 2, '2026-03-15T09:00:00Z', '2026-03-17T09:00:00Z',
             'confirmed', '{CREATED}');
        INSERT INTO reservation_lines
            (reservation_id, asset_id, daily_rate_cents, deposit_cents)
        VALUES
            (1, 1, 5000, 20000), (2, 2, 1500, 5000), (3, 2, 1500, 5000),
            (4, 2, 1500, 5000), (5, 1, 5000, 20000), (6, 2, 1500, 5000),
            (7, 2, 1500, 5000), (8, 5, 2000, 8000), (9, 2, 1500, 5000),
            (10, 7, 8000, 30000), (11, 7, 8000, 30000), (12, 6, 2500, 9000);
        INSERT INTO rentals
            (id, reservation_id, checked_out_at, due_at, returned_at, status,
             deposit_held_cents, created_at)
        VALUES
            (1, 1, '2026-03-05T09:00:00Z', '2026-03-08T09:00:00Z', NULL,
             'out', 20000, '{CREATED}'),
            (2, 2, '2026-03-06T09:00:00Z', '2026-03-09T09:00:00Z', NULL,
             'out', 5000, '{CREATED}'),
            (3, 3, '2026-03-09T09:00:00Z', '2026-03-12T09:00:00Z', NULL,
             'out', 8000, '{CREATED}'),
            (4, 4, '2026-02-20T09:00:00Z', '2026-02-22T09:00:00Z',
             '2026-02-22T08:00:00Z', 'returned', 5000, '{CREATED}'),
            (5, 5, '2026-02-10T09:00:00Z', '2026-02-12T09:00:00Z',
             '2026-02-12T08:00:00Z', 'returned', 4000, '{CREATED}'),
            (6, 6, '2026-02-15T09:00:00Z', '2026-02-17T09:00:00Z',
             '2026-02-17T08:00:00Z', 'returned', 6000, '{CREATED}');
        INSERT INTO charges (id, rental_id, kind, amount_cents, created_at)
        VALUES
            (1, 1, 'rental', 15000, '{CREATED}'),
            (2, 2, 'rental', 99999, '{CREATED}'),
            (3, 4, 'rental', 7000, '{CREATED}');
        INSERT INTO payments
            (id, customer_id, rental_id, kind, amount_cents, note, created_at)
        VALUES
            (1, 1, 1, 'payment', 2000, '', '{CREATED}'),
            (2, 1, 5, 'refund', 4000, 'deposit refund', '{CREATED}'),
            (3, 1, 6, 'refund', 2500, 'deposit refund: part', '{CREATED}');
        INSERT INTO waitlist_entries
            (id, customer_id, asset_id, starts_at, ends_at, status, created_at)
        VALUES
            (1, 1, 5, '2026-03-10T09:00:00Z', '2026-03-11T09:00:00Z',
             'waiting', '{CREATED}'),
            (2, 2, 5, '2026-03-10T12:00:00Z', '2026-03-11T12:00:00Z',
             'waiting', '{CREATED}'),
            (3, 1, 6, '2026-03-15T09:00:00Z', '2026-03-17T09:00:00Z',
             'waiting', '{CREATED}'),
            (4, 1, 5, '2026-03-01T09:00:00Z', '2026-03-02T09:00:00Z',
             'waiting', '{CREATED}'),
            (5, 3, 2, '2026-03-20T09:00:00Z', '2026-03-21T09:00:00Z',
             'waiting', '{CREATED}'),
            (6, 1, 3, '2026-03-20T09:00:00Z', '2026-03-21T09:00:00Z',
             'waiting', '{CREATED}'),
            (7, 1, 5, '2026-03-25T09:00:00Z', '2026-03-26T09:00:00Z',
             'promoted', '{CREATED}');
        INSERT INTO deliveries
            (id, rental_id, kind, address, scheduled_at, status, created_at)
        VALUES
            (1, 1, 'delivery', '1 Site Road', '2026-03-09T09:00:00Z',
             'scheduled', '{CREATED}'),
            (2, 2, 'collection', '2 Site Road', '2026-03-08T09:00:00Z',
             'en_route', '{CREATED}'),
            (3, 3, 'delivery', '3 Site Road', '2026-03-10T09:00:00Z',
             'scheduled', '{CREATED}'),
            (4, 3, 'collection', '3 Site Road', '2026-03-11T09:00:00Z',
             'scheduled', '{CREATED}'),
            (5, 1, 'collection', '1 Site Road', '2026-03-07T09:00:00Z',
             'done', '{CREATED}'),
            (6, 2, 'delivery', '2 Site Road', '2026-03-07T09:00:00Z',
             'cancelled', '{CREATED}');
        """.replace("{CREATED}", CREATED)


def seed(store: Store) -> None:
    store.connection.executescript(_SEED_SQL)


def by_name(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {check["name"]: check for check in result["checks"]}


def test_clean_world_is_ok(store: Store) -> None:
    result = doctor(store, NOW)
    assert result["status"] == "ok"
    assert result["checked_at"] == "2026-03-10T09:00:00Z"
    assert len(result["checks"]) == 9
    for check in result["checks"]:
        assert check["status"] == "ok", check
        assert check["count"] == 0, check
        assert check["sample_ids"] == [], check
        assert check["detail"], check


def test_seeded_world_reports_exact_findings(store: Store) -> None:
    seed(store)
    result = doctor(store, NOW)
    checks = by_name(result)

    assert result["status"] == "warnings"
    assert checks["database_integrity"]["status"] == "ok"
    assert checks["database_integrity"]["count"] == 0

    # Rentals 1 and 2 are out past due; rental 3 is out but not due yet.
    assert checks["overdue_rentals"]["status"] == "warning"
    assert checks["overdue_rentals"]["count"] == 2
    assert checks["overdue_rentals"]["sample_ids"] == [1, 2]

    # gen-1 (300 of 250 hours) and mix-1 (1000 of 100); saw-1 is inside
    # its interval and retired old-1 is never due.
    assert checks["maintenance_due"]["count"] == 2
    assert checks["maintenance_due"]["sample_ids"] == [3, 1]

    # Acme owes 15000 - 2000 = 13000 over a 10000 limit. Globex owes
    # far more but has no enforced limit; Exact Co sits exactly at its
    # limit, which is not over it.
    assert checks["balances_over_credit_limit"]["count"] == 1
    assert checks["balances_over_credit_limit"]["sample_ids"] == [1]

    # Only reservation 7: the draft and the booking ending exactly at
    # NOW do not count.
    assert checks["blocked_customers_booked"]["count"] == 1
    assert checks["blocked_customers_booked"]["sample_ids"] == [7]

    # Entries 1 and 2 both fit drill-1 (a promotion is a draft offer,
    # so they do not block each other). Entry 3 is behind pump-1's
    # confirmed booking, 4 is past, 5 belongs to a blocked customer,
    # 6 is on a maintenance asset and 7 already promoted.
    assert checks["waitlist_promotable"]["count"] == 2
    assert checks["waitlist_promotable"]["sample_ids"] == [1, 2]

    # lift-1 alone, holding two confirmed reservations.
    assert checks["maintenance_assets_booked"]["count"] == 1
    assert checks["maintenance_assets_booked"]["sample_ids"] == [7]
    assert "2 confirmed" in checks["maintenance_assets_booked"]["detail"]

    # Rental 4's deposit was never refunded and rental 6's only partly;
    # rental 5's was refunded in full and out rentals still hold theirs
    # legitimately.
    assert checks["deposits_held_after_return"]["count"] == 2
    assert checks["deposits_held_after_return"]["sample_ids"] == [6, 4]

    # Deliveries 1 and 2 are open and past schedule, earliest first.
    # The one scheduled exactly at NOW is not stale yet.
    assert checks["stale_deliveries"]["count"] == 2
    assert checks["stale_deliveries"]["sample_ids"] == [2, 1]


def test_doctor_mutates_nothing_and_is_repeatable(store: Store) -> None:
    seed(store)
    tables = (
        "customers",
        "assets",
        "reservations",
        "rentals",
        "charges",
        "payments",
        "waitlist_entries",
        "notifications",
        "deliveries",
        "audit_log",
    )
    before = {
        table: store.fetch_one(f"SELECT COUNT(*) AS total FROM {table}")["total"]  # noqa: S608
        for table in tables
    }
    first = doctor(store, NOW)
    second = doctor(store, NOW)
    assert first == second
    after = {
        table: store.fetch_one(f"SELECT COUNT(*) AS total FROM {table}")["total"]  # noqa: S608
        for table in tables
    }
    assert after == before
    waiting = store.fetch_one(
        "SELECT COUNT(*) AS total FROM waitlist_entries WHERE status = 'waiting'"
    )
    assert waiting is not None and waiting["total"] == 6


def test_foreign_key_damage_is_critical(store: Store) -> None:
    conn = store.connection
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(
        "INSERT INTO charges (id, rental_id, kind, amount_cents, created_at) "
        "VALUES (41, 999, 'rental', 100, ?)",
        (CREATED,),
    )
    conn.execute("PRAGMA foreign_keys = ON")

    result = doctor(store, NOW)
    check = by_name(result)["database_integrity"]
    assert result["status"] == "critical"
    assert check["status"] == "critical"
    assert check["count"] == 1
    assert check["sample_ids"] == [41]
    assert "charges" in check["detail"]


def test_sample_ids_are_capped_but_count_is_exact(store: Store) -> None:
    conn = store.connection
    conn.execute(
        "INSERT INTO customers (id, code, name, created_at) VALUES (1, 'acme', 'Acme', ?)",
        (CREATED,),
    )
    for rental_id in range(1, 8):
        conn.execute(
            "INSERT INTO reservations (id, customer_id, starts_at, ends_at, status, "
            "created_at) VALUES (?, 1, '2026-03-01T09:00:00Z', "
            "'2026-03-03T09:00:00Z', 'fulfilled', ?)",
            (rental_id, CREATED),
        )
        conn.execute(
            "INSERT INTO rentals (id, reservation_id, checked_out_at, due_at, status, "
            "created_at) VALUES (?, ?, '2026-03-01T09:00:00Z', "
            "'2026-03-03T09:00:00Z', 'out', ?)",
            (rental_id, rental_id, CREATED),
        )

    check = by_name(doctor(store, NOW))["overdue_rentals"]
    assert check["count"] == 7
    assert check["sample_ids"] == [1, 2, 3, 4, 5]


def test_naive_now_is_refused(store: Store) -> None:
    with pytest.raises(ValidationError) as raised:
        doctor(store, datetime(2026, 3, 10, 9, 0))
    assert raised.value.code == "bad_time"


def test_now_defaults_to_current_time(store: Store) -> None:
    result = doctor(store)
    assert result["status"] == "ok"
    assert str(result["checked_at"]).endswith("Z")
