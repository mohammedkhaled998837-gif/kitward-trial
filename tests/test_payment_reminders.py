"""Payment reminders: escalation ladder, due schedule and sent log."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from conftest import raises_code
from kitward import payment_reminders
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.store import Store

UTC = timezone.utc
AS_OF = datetime(2026, 3, 15, 9, 0, tzinfo=UTC)
CREATED = "2026-01-01T00:00:00Z"


def _customer(store: Store, code: str, *, blocked: int = 0) -> int:
    cursor = store.connection.execute(
        "INSERT INTO customers(code, name, contact, blocked, created_at) VALUES (?, ?, ?, ?, ?)",
        (code, f"Customer {code}", f"{code.lower()}@example.test", blocked, CREATED),
    )
    return int(cursor.lastrowid or 0)


def _rental_charge(
    store: Store,
    customer_id: int,
    *,
    due_at: str,
    charge_cents: int,
    deposit_held_cents: int = 0,
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, "
        "quoted_cents, created_at) VALUES (?, ?, ?, 'fulfilled', ?, ?)",
        (customer_id, "2025-01-01T00:00:00Z", due_at, charge_cents, CREATED),
    )
    reservation_id = int(cursor.lastrowid or 0)
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, status, "
        "deposit_held_cents, created_at) VALUES (?, ?, ?, 'returned', ?, ?)",
        (reservation_id, "2025-01-01T00:00:00Z", due_at, deposit_held_cents, CREATED),
    )
    rental_id = int(cursor.lastrowid or 0)
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, 'rental', ?, ?)",
        (rental_id, charge_cents, CREATED),
    )
    return rental_id


def _payment(store: Store, customer_id: int, amount_cents: int) -> None:
    store.connection.execute(
        "INSERT INTO payments(customer_id, kind, amount_cents, note, created_at) "
        "VALUES (?, 'payment', ?, '', ?)",
        (customer_id, amount_cents, CREATED),
    )


def _seed_world(store: Store) -> dict[str, int]:
    """One customer per escalation level at AS_OF, plus edge cases."""
    ids: dict[str, int] = {}
    with store.transaction():
        # Age in whole days at 2026-03-15T09:00Z noted per customer.
        cases = [
            ("GENTLE-1", "2026-03-14T09:00:00Z", 10_000, 0),  # 1 day, level 1
            ("EDGE-13", "2026-03-02T09:00:00Z", 5_000, 0),  # 13 days, still level 1
            ("FIRM-1", "2026-03-01T09:00:00Z", 20_000, 0),  # 14 days, level 2
            ("FINAL-1", "2026-02-13T09:00:00Z", 30_000, 0),  # 30 days, level 3
            ("COLL-1", "2026-01-14T09:00:00Z", 40_000, 15_000),  # 60 days, level 4
            ("CURRENT-1", "2026-03-20T09:00:00Z", 7_000, 0),  # not yet due
        ]
        for code, due_at, charge, deposit in cases:
            customer_id = _customer(store, code)
            _rental_charge(
                store, customer_id, due_at=due_at, charge_cents=charge, deposit_held_cents=deposit
            )
            ids[code] = customer_id
        clear = _customer(store, "CLEAR-1")
        ids["CLEAR-1"] = clear
        credit = _customer(store, "CREDIT-1")
        _rental_charge(store, credit, due_at="2026-03-01T09:00:00Z", charge_cents=1_000)
        _payment(store, credit, 3_000)
        ids["CREDIT-1"] = credit
    return ids


def _row(schedule: dict[str, Any], code: str) -> dict[str, Any]:
    return next(row for row in schedule["customers"] if row["customer_code"] == code)


def _audit_count(store: Store) -> int:
    row = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert row is not None
    return int(row["n"])


def test_schedule_levels_and_totals_exact(store: Store) -> None:
    _seed_world(store)
    schedule = payment_reminders.reminder_schedule(store, AS_OF)

    assert schedule["as_of"] == "2026-03-15T09:00:00Z"
    assert schedule["repeat_days"] == 14
    assert [row["customer_code"] for row in schedule["customers"]] == [
        "COLL-1",
        "CURRENT-1",
        "EDGE-13",
        "FINAL-1",
        "FIRM-1",
        "GENTLE-1",
    ]
    expected = {
        "GENTLE-1": (1, "gentle", 1, 10_000, "2026-03-15T09:00:00Z"),
        "EDGE-13": (1, "gentle", 13, 5_000, "2026-03-03T09:00:00Z"),
        "FIRM-1": (2, "firm", 14, 20_000, "2026-03-15T09:00:00Z"),
        "FINAL-1": (3, "final", 30, 30_000, "2026-03-15T09:00:00Z"),
        "COLL-1": (4, "collections", 60, 40_000, "2026-03-15T09:00:00Z"),
    }
    for code, (level, name, age, balance, due_at) in expected.items():
        row = _row(schedule, code)
        assert row["due"] is True
        assert row["due_reason"] == "first_reminder"
        assert (row["level"], row["level_name"]) == (level, name)
        assert (row["implied_level"], row["implied_level_name"]) == (level, name)
        assert row["oldest_age_days"] == age
        assert row["balance_cents"] == balance
        assert row["overdue_cents"] == balance
        assert row["due_at"] == due_at
        assert row["next_due_at"] is None
        assert row["reminders_sent"] == 0
        assert row["last_reminder"] is None
    assert _row(schedule, "COLL-1")["deposit_held_cents"] == 15_000
    assert _row(schedule, "COLL-1")["days_31_60_cents"] == 40_000
    assert _row(schedule, "GENTLE-1")["contact"] == "gentle-1@example.test"

    current = _row(schedule, "CURRENT-1")
    assert current["due"] is False
    assert current["implied_level"] == 0
    assert current["implied_level_name"] is None
    assert current["level"] is None
    assert current["overdue_cents"] == 0
    assert current["current_cents"] == 7_000
    assert current["next_due_at"] == "2026-03-21T09:00:00Z"

    # Due list: highest level first, then oldest debt.
    assert [row["customer_code"] for row in schedule["due"]] == [
        "COLL-1",
        "FINAL-1",
        "FIRM-1",
        "EDGE-13",
        "GENTLE-1",
    ]
    assert schedule["totals"] == {
        "customer_count": 6,
        "balance_cents": 112_000,
        "overdue_cents": 105_000,
        "due_count": 5,
        "due_balance_cents": 105_000,
        "due_overdue_cents": 105_000,
        "due_by_level": {"gentle": 2, "firm": 1, "final": 1, "collections": 1},
    }
    assert schedule["unreadable_records"] == 0


def test_record_repeat_and_escalation_exact(store: Store, actor: str) -> None:
    _seed_world(store)
    sent = payment_reminders.record_reminder_sent(
        store, actor, "FIRM-1", at=AS_OF, channel="phone", note="spoke to accounts"
    )
    assert sent["customer_code"] == "FIRM-1"
    assert (sent["level"], sent["level_name"]) == (2, "firm")
    assert sent["channel"] == "phone"
    assert sent["sent_at"] == "2026-03-15T09:00:00Z"
    assert sent["sent_by"] == actor
    assert sent["balance_cents"] == 20_000
    assert sent["overdue_cents"] == 20_000
    assert sent["oldest_due_at"] == "2026-03-01T09:00:00Z"
    assert sent["oldest_age_days"] == 14
    assert sent["note"] == "spoke to accounts"

    marker = store.fetch_one(
        "SELECT action, entity, entity_id, detail FROM audit_log WHERE id = ?", (sent["id"],)
    )
    assert marker is not None
    assert marker["action"] == "payment_reminder.sent"
    assert marker["entity"] == "customer"
    detail = json.loads(str(marker["detail"]))
    assert detail["due_reason"] == "first_reminder"
    assert detail["days_1_30_cents"] == 20_000
    assert detail["current_cents"] == 0

    # Not due again until the repeat instant (sent + 14 days = 29 Mar),
    # which beats the level-3 threshold (due + 30 days = 31 Mar).
    schedule = payment_reminders.reminder_schedule(store, AS_OF)
    row = _row(schedule, "FIRM-1")
    assert row["due"] is False
    assert row["next_due_at"] == "2026-03-29T09:00:00Z"
    assert row["reminders_sent"] == 1
    assert row["last_reminder"]["level"] == 2
    assert row["last_reminder"]["sent_at"] == "2026-03-15T09:00:00Z"

    day_before = AS_OF + timedelta(days=13)
    assert _row(payment_reminders.reminder_schedule(store, day_before), "FIRM-1")["due"] is False
    repeat_at = AS_OF + timedelta(days=14)
    row = _row(payment_reminders.reminder_schedule(store, repeat_at), "FIRM-1")
    assert row["due"] is True
    assert row["due_reason"] == "repeat"
    assert row["level"] == 2  # age 28 days: still firm
    assert row["due_at"] == "2026-03-29T09:00:00Z"

    payment_reminders.record_reminder_sent(store, actor, "FIRM-1", at=repeat_at)
    # Escalation to final at age 30 (31 Mar) is due immediately, well
    # before the next repeat instant (12 Apr).
    escalation_at = datetime(2026, 3, 31, 9, 0, tzinfo=UTC)
    row = _row(payment_reminders.reminder_schedule(store, escalation_at), "FIRM-1")
    assert row["due"] is True
    assert row["due_reason"] == "escalation"
    assert (row["level"], row["level_name"]) == (3, "final")
    assert row["due_at"] == "2026-03-31T09:00:00Z"
    sent = payment_reminders.record_reminder_sent(store, actor, "FIRM-1", at=escalation_at)
    assert sent["level"] == 3
    assert sent["oldest_age_days"] == 30


def test_level_drops_after_oldest_debt_clears(store: Store, actor: str) -> None:
    with store.transaction():
        customer_id = _customer(store, "MIXED-1")
        old_rental = _rental_charge(
            store, customer_id, due_at="2026-01-14T09:00:00Z", charge_cents=40_000
        )
        _rental_charge(store, customer_id, due_at="2026-03-14T09:00:00Z", charge_cents=10_000)
    sent = payment_reminders.record_reminder_sent(store, actor, "MIXED-1", at=AS_OF)
    assert sent["level"] == 4
    assert sent["balance_cents"] == 50_000

    # Paying the old rental off in full leaves only the young debt;
    # aging then attributes the balance to the March rental.
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, created_at) "
            "VALUES (?, ?, 'payment', 40000, '', ?)",
            (customer_id, old_rental, CREATED),
        )
    row = _row(payment_reminders.reminder_schedule(store, AS_OF + timedelta(days=1)), "MIXED-1")
    assert row["balance_cents"] == 10_000
    assert row["oldest_due_at"] == "2026-03-14T09:00:00Z"
    assert row["implied_level"] == 1
    assert row["due"] is False
    # Crossing to level 2 does not escalate past the level-4 reminder
    # already sent, so the repeat instant (sent + 14 days) governs.
    assert row["next_due_at"] == "2026-03-29T09:00:00Z"
    row = _row(
        payment_reminders.reminder_schedule(store, datetime(2026, 3, 28, 9, 0, tzinfo=UTC)),
        "MIXED-1",
    )
    assert row["due"] is False
    row = _row(
        payment_reminders.reminder_schedule(store, datetime(2026, 3, 29, 9, 0, tzinfo=UTC)),
        "MIXED-1",
    )
    assert row["due"] is True
    assert row["due_reason"] == "repeat"
    assert row["level"] == 2


def test_record_refusals_write_nothing(store: Store, actor: str) -> None:
    _seed_world(store)
    before = _audit_count(store)
    with raises_code(StateError, "nothing_overdue"):
        payment_reminders.record_reminder_sent(store, actor, "CURRENT-1", at=AS_OF)
    with raises_code(StateError, "nothing_overdue"):
        payment_reminders.record_reminder_sent(store, actor, "CLEAR-1", at=AS_OF)
    with raises_code(NotFoundError, "customer_not_found"):
        payment_reminders.record_reminder_sent(store, actor, "NOPE-1", at=AS_OF)
    with raises_code(ValidationError, "bad_choice"):
        payment_reminders.record_reminder_sent(store, actor, "FIRM-1", at=AS_OF, channel="pigeon")
    with raises_code(ValidationError, "blank"):
        payment_reminders.record_reminder_sent(store, " ", "FIRM-1", at=AS_OF)
    with raises_code(ValidationError, "bad_time"):
        payment_reminders.record_reminder_sent(
            store, actor, "FIRM-1", at=datetime(2026, 3, 15, 9, 0, 0, 500000, tzinfo=UTC)
        )
    with raises_code(ValidationError, "bad_code"):
        payment_reminders.record_reminder_sent(store, actor, "bad code!", at=AS_OF)
    assert _audit_count(store) == before

    payment_reminders.record_reminder_sent(store, actor, "FIRM-1", at=AS_OF)
    with raises_code(StateError, "reminder_not_due"):
        payment_reminders.record_reminder_sent(store, actor, "FIRM-1", at=AS_OF)
    with raises_code(ValidationError, "bad_time"):
        payment_reminders.record_reminder_sent(store, actor, "FIRM-1", at=AS_OF - timedelta(days=1))
    assert _audit_count(store) == before + 1


def test_list_and_summary_exact(store: Store, actor: str) -> None:
    _seed_world(store)
    payment_reminders.record_reminder_sent(store, actor, "GENTLE-1", at=AS_OF)
    payment_reminders.record_reminder_sent(
        store, actor, "COLL-1", at=AS_OF + timedelta(days=1), channel="letter"
    )
    payment_reminders.record_reminder_sent(
        store, actor, "FINAL-1", at=AS_OF + timedelta(days=2), channel="letter"
    )

    listed = payment_reminders.list_reminders(store)
    assert listed["count"] == 3
    assert [item["customer_code"] for item in listed["reminders"]] == [
        "GENTLE-1",
        "COLL-1",
        "FINAL-1",
    ]
    assert payment_reminders.list_reminders(store, "COLL-1")["count"] == 1
    assert payment_reminders.list_reminders(store, level=4)["count"] == 1
    assert payment_reminders.list_reminders(store, level=2)["count"] == 0
    with raises_code(NotFoundError, "customer_not_found"):
        payment_reminders.list_reminders(store, "NOPE-1")
    with raises_code(ValidationError, "bad_int"):
        payment_reminders.list_reminders(store, level=5)
    with raises_code(ValidationError, "bad_int"):
        payment_reminders.list_reminders(store, level=True)  # type: ignore[arg-type]

    summary = payment_reminders.reminder_summary(store)
    assert summary["count"] == 3
    assert summary["customer_count"] == 3
    assert summary["by_level"] == {"gentle": 1, "firm": 0, "final": 1, "collections": 1}
    assert summary["by_channel"] == {
        "email": 1,
        "phone": 0,
        "letter": 2,
        "sms": 0,
        "in_person": 0,
    }
    assert summary["balance_cents"] == 80_000
    assert summary["overdue_cents"] == 80_000

    windowed = payment_reminders.reminder_summary(
        store, starts_at=AS_OF + timedelta(days=1), ends_at=AS_OF + timedelta(days=2)
    )
    assert windowed["count"] == 1  # half-open: the 17 Mar send is excluded
    assert windowed["starts_at"] == "2026-03-16T09:00:00Z"
    assert windowed["ends_at"] == "2026-03-17T09:00:00Z"
    with raises_code(ValidationError, "bad_window"):
        payment_reminders.reminder_summary(store, starts_at=AS_OF, ends_at=AS_OF)


def test_corrupt_marker_counted_and_suppresses_nothing(store: Store, actor: str) -> None:
    ids = _seed_world(store)
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES (?, 'payment_reminder.sent', 'customer', ?, 'not json', ?)",
            (actor, ids["FIRM-1"], CREATED),
        )
        conn.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES (?, 'payment_reminder.sent', 'customer', 99999, ?, ?)",
            (
                actor,
                json.dumps(
                    {
                        "level": 2,
                        "sent_at": "2026-03-15T09:00:00Z",
                        "balance_cents": 1,
                        "overdue_cents": 1,
                    }
                ),
                CREATED,
            ),
        )
    schedule = payment_reminders.reminder_schedule(store, AS_OF)
    assert schedule["unreadable_records"] == 2
    row = _row(schedule, "FIRM-1")
    assert row["due"] is True
    assert row["reminders_sent"] == 0
    assert payment_reminders.list_reminders(store)["unreadable_records"] == 2


def test_schedule_validation_and_read_only(store: Store) -> None:
    _seed_world(store)
    before = _audit_count(store)
    payment_reminders.reminder_schedule(store, AS_OF)
    payment_reminders.list_reminders(store)
    payment_reminders.reminder_summary(store)
    assert _audit_count(store) == before

    for bad in (0, -1, 366, True, "14"):
        with raises_code(ValidationError, "bad_int"):
            payment_reminders.reminder_schedule(store, AS_OF, repeat_days=bad)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_time"):
        payment_reminders.reminder_schedule(store, datetime(2026, 3, 15, 9, 0))
    # Offset text names the same instant as AS_OF.
    schedule = payment_reminders.reminder_schedule(store, "2026-03-15T11:00:00+02:00")
    assert schedule["as_of"] == "2026-03-15T09:00:00Z"
    assert schedule["totals"]["due_count"] == 5


def test_empty_store(store: Store) -> None:
    schedule = payment_reminders.reminder_schedule(store, AS_OF)
    assert schedule["customers"] == []
    assert schedule["due"] == []
    assert schedule["totals"]["due_count"] == 0
    assert schedule["totals"]["due_by_level"] == {
        "gentle": 0,
        "firm": 0,
        "final": 0,
        "collections": 0,
    }
    assert payment_reminders.list_reminders(store)["count"] == 0
    assert payment_reminders.reminder_summary(store)["count"] == 0


@pytest.mark.parametrize(
    ("age_days", "level"),
    [(0, 0), (1, 1), (13, 1), (14, 2), (29, 2), (30, 3), (59, 3), (60, 4), (365, 4)],
)
def test_escalation_boundaries(store: Store, age_days: int, level: int) -> None:
    due = AS_OF - timedelta(days=age_days)
    with store.transaction():
        customer_id = _customer(store, "BOUND-1")
        _rental_charge(
            store, customer_id, due_at=due.strftime("%Y-%m-%dT%H:%M:%SZ"), charge_cents=1_000
        )
    row = _row(payment_reminders.reminder_schedule(store, AS_OF), "BOUND-1")
    assert row["implied_level"] == level
    assert row["due"] is (level > 0)
