"""Property payment reminders: exact schedule, send and summary models."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
# fmt: off
from __future__ import annotations  # noqa: I001

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from conftest import (CLI_ACTOR, BrokenTz, OffsetlessTz, WideTz, audit_count,
                      raises_code, run_cli_json)
from kitward import payment_reminders
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.store import Store

UTC = timezone.utc
BASE = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)
CREATED = "2026-01-01T00:00:00Z"
LEVELS = ((1, "gentle", 1), (2, "firm", 14), (3, "final", 30), (4, "collections", 60))
BUCKETS = ("current_cents", "days_1_30_cents", "days_31_60_cents",
           "days_61_90_cents", "days_over_90_cents")
CHANNELS = ("email", "phone", "letter", "sms", "in_person")

def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

def new_customer(store: Store, world: list[dict[str, Any]], code: str, *,
                 blocked: bool = False, name: str | None = None) -> dict[str, Any]:
    cursor = store.connection.execute(
        "INSERT INTO customers(code, name, contact, blocked, created_at) VALUES (?, ?, ?, ?, ?)",
        (code, name or f"Customer {code}", f"{code.lower()}@example.test", int(blocked), CREATED))
    customer = {"id": int(cursor.lastrowid or 0), "code": code,
                "name": name or f"Customer {code}",
                "contact": f"{code.lower()}@example.test", "blocked": blocked,
                "rentals": [], "settled": 0, "deposit_refunds": 0, "sent": []}
    world.append(customer)
    return customer

def add_rental(store: Store, customer: dict[str, Any], due: datetime, charge: int,
               deposit: int = 0) -> dict[str, Any]:
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents,"
        " created_at) VALUES (?, ?, ?, 'fulfilled', ?, ?)",
        (customer["id"], stamp(due - timedelta(days=30)), stamp(due), charge, CREATED))
    reservation_id = int(cursor.lastrowid or 0)
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, status,"
        " deposit_held_cents, created_at) VALUES (?, ?, ?, 'returned', ?, ?)",
        (reservation_id, stamp(due - timedelta(days=30)), stamp(due), deposit, CREATED))
    rental = {"id": int(cursor.lastrowid or 0), "due": due, "charge": charge,
              "tied": 0, "deposit": deposit}
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, created_at)"
        " VALUES (?, 'rental', ?, ?)", (rental["id"], charge, CREATED))
    customer["rentals"].append(rental)
    return rental

def add_payment(store: Store, customer: dict[str, Any], amount: int, kind: str = "payment",
                rental: dict[str, Any] | None = None, note: str = "") -> None:
    store.connection.execute(
        "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (customer["id"], rental["id"] if rental else None, kind, amount, note, CREATED))
    if kind == "refund" and note.lower().startswith("deposit refund"):
        customer["deposit_refunds"] += amount
        return
    effect = -amount if kind == "refund" else amount
    customer["settled"] += effect
    if rental is not None:
        rental["tied"] += effect

def level_for(age_days: int) -> tuple[int, str | None]:
    level, name = 0, None
    for candidate, candidate_name, threshold in LEVELS:
        if age_days >= threshold:
            level, name = candidate, candidate_name
    return level, name

def expected_row(customer: dict[str, Any], moment: datetime, repeat: int) -> dict[str, Any] | None:
    balance = sum(r["charge"] for r in customer["rentals"]) - customer["settled"]
    if balance <= 0:
        return None
    buckets = dict.fromkeys(BUCKETS, 0)
    remaining, oldest = balance, None
    for rental in sorted(customer["rentals"], key=lambda r: (r["due"], r["id"])):
        capacity = rental["charge"] - rental["tied"]
        if capacity <= 0 or remaining <= 0:
            continue
        allocated = min(capacity, remaining)
        days = int((moment - rental["due"]).total_seconds()) // 86400
        key = (BUCKETS[0] if days <= 0 else BUCKETS[1] if days <= 30 else
               BUCKETS[2] if days <= 60 else BUCKETS[3] if days <= 90 else BUCKETS[4])
        buckets[key] += allocated
        remaining -= allocated
        if oldest is None:
            oldest = rental["due"]
    if remaining > 0:
        buckets[BUCKETS[0]] += remaining
    raw_age = int((moment - oldest).total_seconds()) // 86400 if oldest else None
    implied, implied_name = level_for(raw_age or 0)
    sent = sorted(customer["sent"], key=lambda item: (item["sent_at"], item["id"]))
    last = sent[-1] if sent else None
    due, reason, due_at, next_due = False, None, None, None
    if implied > 0 and oldest is not None:
        threshold = next(days for level, _n, days in LEVELS if level == implied)
        level_instant = oldest + timedelta(days=threshold)
        if last is None:
            due, reason, due_at = True, "first_reminder", level_instant
        else:
            last_sent = datetime.strptime(last["sent_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
            repeat_instant = last_sent + timedelta(days=repeat)
            if implied > last["level"]:
                due, reason = True, "escalation"
                due_at = min(level_instant, repeat_instant) if moment >= repeat_instant \
                    else level_instant
            elif moment >= repeat_instant:
                due, reason, due_at = True, "repeat", repeat_instant
            else:
                candidates = [repeat_instant]
                if implied < 4 and implied + 1 > last["level"]:
                    nxt = next(days for level, _n, days in LEVELS if level == implied + 1)
                    candidates.append(oldest + timedelta(days=nxt))
                next_due = min(candidates)
    elif oldest is not None:
        next_due = oldest + timedelta(days=1)
    return {
        "customer_code": customer["code"], "name": customer["name"],
        "contact": customer["contact"], "blocked": customer["blocked"],
        "balance_cents": balance, "deposit_held_cents":
        sum(r["deposit"] for r in customer["rentals"]) - customer["deposit_refunds"],
        **buckets, "overdue_cents": sum(buckets[key] for key in BUCKETS[1:]),
        "oldest_due_at": stamp(oldest) if oldest else None,
        "oldest_age_days": max(0, raw_age) if raw_age is not None else None,
        "implied_level": implied, "implied_level_name": implied_name,
        "reminders_sent": len(sent), "last_reminder":
        ({key: last[key] for key in ("id", "level", "level_name", "channel", "sent_at")}
         if last else None),
        "due": due, "due_reason": reason, "level": implied if due else None,
        "level_name": implied_name if due else None,
        "due_at": stamp(due_at) if due_at else None,
        "next_due_at": stamp(next_due) if next_due else None}

def expected_schedule(world: list[dict[str, Any]], moment: datetime,
                      repeat: int = 14) -> dict[str, Any]:
    rows = [row for customer in sorted(world, key=lambda c: c["code"])
            if (row := expected_row(customer, moment, repeat)) is not None]
    due = sorted((row for row in rows if row["due"]),
                 key=lambda r: (-r["level"], -(r["oldest_age_days"] or 0), r["customer_code"]))
    return {"as_of": stamp(moment), "repeat_days": repeat, "customers": rows, "due": due,
            "totals": {"customer_count": len(rows),
                       "balance_cents": sum(r["balance_cents"] for r in rows),
                       "overdue_cents": sum(r["overdue_cents"] for r in rows),
                       "due_count": len(due),
                       "due_balance_cents": sum(r["balance_cents"] for r in due),
                       "due_overdue_cents": sum(r["overdue_cents"] for r in due),
                       "due_by_level": {name: sum(1 for r in due if r["level"] == level)
                                        for level, name, _d in LEVELS}},
            "unreadable_records": 0}

def seed_world(store: Store) -> list[dict[str, Any]]:
    world: list[dict[str, Any]] = []
    with store.transaction():
        specs = [("ALPHA", -70, 40_000, 9_000, False), ("BRAVO", -20, 25_000, 0, True),
                 ("CHARLIE", -3, 12_000, 3_000, False), ("DELTA", 10, 8_000, 0, False),
                 ("ECHO", -45, 30_000, 0, False), ("FOXTROT", -100, 5_000, 0, False)]
        for code, offset, charge, deposit, blocked in specs:
            customer = new_customer(store, world, code, blocked=blocked)
            add_rental(store, customer, BASE + timedelta(days=offset), charge, deposit)
        add_rental(store, world[4], BASE - timedelta(days=2), 6_000)
        add_payment(store, world[5], 5_000)  # cleared: omitted until charged again
    return world

def test_seeded_walk_exact_model(store: Store) -> None:
    world, rng = seed_world(store), random.Random(20260301)
    counters = dict.fromkeys(("recorded", "not_due", "nothing", "fault", "payment", "charge"), 0)
    next_id = 1
    for step in range(240):
        customer = rng.choice(world)
        moment = BASE + timedelta(days=rng.randrange(0, 110), seconds=rng.choice((0, 3600)))
        roll = rng.random()
        if roll < 0.30:
            kind = rng.choice(("payment", "payment", "writeoff", "refund", "refund"))
            note = rng.choice(("", "Deposit Refund #7", "deposit refund", "ordinary"))
            rental = rng.choice(customer["rentals"]) if rng.random() < 0.6 else None
            with store.transaction():
                add_payment(store, customer, rng.randrange(0, 20_001), kind, rental, note)
            counters["payment"] += 1
        elif roll < 0.45:
            with store.transaction():
                add_rental(store, customer, BASE + timedelta(days=rng.randrange(-120, 31)),
                           rng.randrange(0, 30_001), rng.choice((0, 0, 4_000)))
            counters["charge"] += 1
        else:
            repeat, channel = rng.choice((1, 7, 14, 30, 365)), rng.choice(CHANNELS)
            actor, note, code, at = " walker ", " chase ", customer["code"], moment
            fault = step % 17
            if fault == 0:
                actor = " "
            elif fault == 1:
                channel = "pigeon"
            elif fault == 2:
                note = "x" * 501
            elif fault == 3:
                repeat = rng.choice((0, 366, True))
            elif fault == 4:
                at = moment.replace(microsecond=500000)
            elif fault == 5:
                code = "GHOST-1"
            row = expected_row(customer, moment, repeat if isinstance(repeat, int)
                               and not isinstance(repeat, bool) and 1 <= repeat <= 365 else 14)
            before = audit_count(store)
            try:
                sent = payment_reminders.record_reminder_sent(
                    store, actor, code, at=at, channel=channel, note=note, repeat_days=repeat)
            except (ValidationError, NotFoundError, StateError) as error:
                assert audit_count(store) == before
                if fault <= 5:
                    counters["fault"] += 1
                    assert error.code in {"blank", "bad_choice", "too_long", "bad_int",
                                          "bad_time", "customer_not_found"}
                elif row is None or row["implied_level"] == 0:
                    counters["nothing"] += 1
                    assert error.code == "nothing_overdue"
                elif row["last_reminder"] and stamp(moment) < row["last_reminder"]["sent_at"]:
                    counters["fault"] += 1
                    assert error.code == "bad_time"
                else:
                    counters["not_due"] += 1
                    assert error.code == "reminder_not_due" and not row["due"]
            else:
                assert fault > 5 and row is not None and row["due"]
                expected = {"id": next_id, "customer_code": code, "name": customer["name"],
                            "level": row["level"], "level_name": row["level_name"],
                            "channel": channel, "sent_at": stamp(moment), "sent_by": "walker",
                            "balance_cents": row["balance_cents"],
                            "overdue_cents": row["overdue_cents"],
                            "oldest_due_at": row["oldest_due_at"],
                            "oldest_age_days": row["oldest_age_days"], "note": "chase"}
                assert sent == expected
                customer["sent"].append(expected)
                next_id += 1
                counters["recorded"] += 1
        check_at = BASE + timedelta(days=rng.randrange(-5, 130))
        repeat = rng.choice((1, 7, 14, 30))
        assert payment_reminders.reminder_schedule(store, check_at, repeat_days=repeat) == \
            expected_schedule(world, check_at, repeat)
    assert counters["recorded"] >= 10 and counters["not_due"] >= 5
    assert counters["nothing"] >= 3 and counters["fault"] >= 20
    assert counters["payment"] >= 40 and counters["charge"] >= 20
    listed = payment_reminders.list_reminders(store)
    sent_all = sorted((item for c in world for item in c["sent"]),
                      key=lambda item: (item["sent_at"], item["id"]))
    assert listed == {"reminders": sent_all, "count": len(sent_all), "unreadable_records": 0}

def test_schedule_list_summary_models(store: Store, actor: str) -> None:
    world = seed_world(store)
    sends = [("ALPHA", 0, "letter"), ("BRAVO", 1, "phone"), ("CHARLIE", 13, "sms"),
             ("ECHO", 2, "email"), ("ALPHA", 20, "in_person")]
    for code, offset, channel in sends:
        customer = next(c for c in world if c["code"] == code)
        sent = payment_reminders.record_reminder_sent(
            store, actor, code, at=BASE + timedelta(days=offset), channel=channel,
            repeat_days=7)
        customer["sent"].append(sent)
    before = audit_count(store)
    for offset in (-10, -1, 0, 1, 13, 14, 29, 30, 59, 60, 90, 200):
        for repeat in (1, 7, 14, 365):
            moment = BASE + timedelta(days=offset, seconds=1)
            schedule = payment_reminders.reminder_schedule(store, moment, repeat_days=repeat)
            assert schedule == expected_schedule(world, moment, repeat)
            for row in schedule["customers"]:
                assert sum(row[key] for key in BUCKETS) == row["balance_cents"]
                assert (row["due_at"] is None) != (row["next_due_at"] is None) or \
                    row["oldest_due_at"] is None
    sent_all = sorted((item for c in world for item in c["sent"]),
                      key=lambda item: (item["sent_at"], item["id"]))
    for code in (None, "ALPHA", "DELTA", " ALPHA "):
        for level in (None, 1, 2, 3, 4):
            chosen = [item for item in sent_all
                      if (code is None or item["customer_code"] == code.strip())
                      and (level is None or item["level"] == level)]
            assert payment_reminders.list_reminders(store, code, level=level) == {
                "reminders": chosen, "count": len(chosen), "unreadable_records": 0}
    bounds = [None, BASE - timedelta(days=1), BASE, BASE + timedelta(days=2),
              BASE + timedelta(days=20), BASE + timedelta(days=21)]
    for start in bounds:
        for end in bounds:
            if start and end and end <= start:
                continue
            chosen = [item for item in sent_all
                      if (start is None or item["sent_at"] >= stamp(start))
                      and (end is None or item["sent_at"] < stamp(end))]
            assert payment_reminders.reminder_summary(store, starts_at=start, ends_at=end) == {
                "starts_at": stamp(start) if start else None,
                "ends_at": stamp(end) if end else None, "count": len(chosen),
                "customer_count": len({i["customer_code"] for i in chosen}),
                "by_level": {name: sum(1 for i in chosen if i["level"] == level)
                              for level, name, _d in LEVELS},
                "by_channel": {ch: sum(1 for i in chosen if i["channel"] == ch)
                               for ch in CHANNELS},
                "balance_cents": sum(i["balance_cents"] for i in chosen),
                "overdue_cents": sum(i["overdue_cents"] for i in chosen), "unreadable_records": 0}
    assert audit_count(store) == before  # every read above wrote nothing

def test_validation_precedence_and_boundaries(store: Store, actor: str) -> None:
    world = seed_world(store)
    before = audit_count(store)
    stacked = [
        ((" ", "bad code!", {"channel": "pigeon"}), ValidationError, "blank"),
        ((actor, "bad code!", {"channel": "pigeon"}), ValidationError, "bad_code"),
        ((actor, "ALPHA", {"channel": "pigeon", "note": "x" * 501}), ValidationError, "bad_choice"),
        ((actor, "ALPHA", {"note": "x" * 501, "repeat_days": 0}), ValidationError, "too_long"),
        ((actor, "ALPHA", {"note": None, "repeat_days": 0}), ValidationError, "bad_text"),
        ((actor, "ALPHA", {"repeat_days": 0, "at": "junk"}), ValidationError, "bad_int"),
        ((actor, "ALPHA", {"at": "junk"}), ValidationError, "bad_time"),
        ((actor, "GHOST-1", {"at": BASE}), NotFoundError, "customer_not_found"),
        ((actor, "DELTA", {"at": BASE}), StateError, "nothing_overdue"),
        ((actor, "FOXTROT", {"at": BASE}), StateError, "nothing_overdue"),
    ]
    for (who, code, kwargs), error, expected_code in stacked:
        with raises_code(error, expected_code):
            payment_reminders.record_reminder_sent(store, who, code, **kwargs)
    for bad_repeat in (0, 366, -1, True, 1.5, "14", 10**5000):
        with raises_code(ValidationError, "bad_int") as caught:
            payment_reminders.reminder_schedule(store, BASE, repeat_days=bad_repeat)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    for bad_at in (datetime(2026, 3, 1, 9), "", 0, "2026-03-01"):
        with raises_code(ValidationError, "bad_time"):
            payment_reminders.reminder_schedule(store, bad_at)  # type: ignore[arg-type]
    for bad_at in (BASE.replace(tzinfo=OffsetlessTz()), BASE.replace(microsecond=500000),
                   "2026-03-01T09:00:00.500Z", BASE.replace(tzinfo=BrokenTz()),
                   BASE.replace(tzinfo=WideTz())):
        with raises_code(ValidationError, "bad_time"):
            payment_reminders.reminder_schedule(store, bad_at)
    for bad_level in (0, 5, True, "2", 10**5000):
        with raises_code(ValidationError, "bad_int") as caught:
            payment_reminders.list_reminders(store, level=bad_level)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    with raises_code(ValidationError, "bad_int"):  # level judged before customer
        payment_reminders.list_reminders(store, "GHOST-1", level=9)
    with raises_code(NotFoundError, "customer_not_found"):
        payment_reminders.list_reminders(store, "GHOST-1")
    for start, end, code in ((BASE, BASE, "bad_window"), (BASE, BASE - timedelta(days=1),
                              "bad_window"), ("junk", BASE, "bad_time"),
                             (BASE, "2026-03-02T09:00:00.500Z", "bad_time")):
        with raises_code(ValidationError, code):
            payment_reminders.reminder_summary(store, starts_at=start, ends_at=end)
    assert audit_count(store) == before
    # Exact boundaries admitted; offset text normalised; padding stripped.
    sent = payment_reminders.record_reminder_sent(
        store, " " + "a" * 120 + " ", " ALPHA ", at="2026-03-01T11:00:00+02:00",
        channel="in_person", note=" " + "n" * 500 + " ", repeat_days=365)
    assert sent["sent_by"] == "a" * 120 and sent["note"] == "n" * 500
    assert sent["sent_at"] == stamp(BASE)
    world[0]["sent"].append(sent)
    with raises_code(ValidationError, "bad_time"):  # before last beats not-due
        payment_reminders.record_reminder_sent(
            store, actor, "ALPHA", at=BASE - timedelta(seconds=1))
    with raises_code(StateError, "reminder_not_due"):
        payment_reminders.record_reminder_sent(store, actor, "ALPHA", at=BASE, repeat_days=365)
    assert payment_reminders.reminder_schedule(store, BASE, repeat_days=1) == \
        expected_schedule(world, BASE, 1)

def test_corrupt_marker_matrix(store: Store, actor: str) -> None:
    world = seed_world(store)
    alpha = world[0]
    readable = {"level": 2, "channel": "phone", "sent_at": "2026-02-20T11:00:00+02:00",
                "balance_cents": 40_000, "overdue_cents": 40_000,
                "oldest_due_at": stamp(BASE - timedelta(days=70)), "oldest_age_days": 50,
                "extra": "ignored"}
    variants: list[Any] = ["not json", "[1]", "null", {**readable, "level": True},
                           {**readable, "level": 0}, {**readable, "level": 5},
                           {**readable, "level": "2"}, {**readable, "sent_at": "2026-02-20"},
                           {**readable, "sent_at": "2026-02-20T09:00:00.500Z"},
                           {**readable, "sent_at": 123}, {**readable, "balance_cents": True},
                           {**readable, "balance_cents": "1"}, {**readable, "overdue_cents": 1.5},
                           {k: v for k, v in readable.items() if k != "level"}]
    with store.transaction() as conn:
        for detail in variants:
            conn.execute(
                "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at)"
                " VALUES (?, 'payment_reminder.sent', 'customer', ?, ?, ?)",
                (actor, alpha["id"], detail if isinstance(detail, str) else json.dumps(detail),
                 CREATED))
        for entity, entity_id, action in (("customer", 99999, "payment_reminder.sent"),
                                          ("rental", alpha["id"], "payment_reminder.sent"),
                                          ("customer", alpha["id"], "payment_reminder.other")):
            conn.execute(
                "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (actor, action, entity, entity_id, json.dumps(readable), CREATED))
    schedule = payment_reminders.reminder_schedule(store, BASE)
    assert schedule["unreadable_records"] == len(variants) + 1  # orphan counts, others invisible
    row = next(r for r in schedule["customers"] if r["customer_code"] == "ALPHA")
    assert row["due"] and row["due_reason"] == "first_reminder" and row["reminders_sent"] == 0
    with store.transaction() as conn:
        cursor = conn.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at)"
            " VALUES ('hand', 'payment_reminder.sent', 'customer', ?, ?, ?)",
            (alpha["id"], json.dumps(readable), CREATED))
        hand_id = int(cursor.lastrowid or 0)
    listed = payment_reminders.list_reminders(store, "ALPHA")
    assert listed["unreadable_records"] == len(variants) + 1
    assert listed["reminders"] == [{"id": hand_id, "customer_code": "ALPHA",
                                    "name": alpha["name"], "level": 2, "level_name": "firm",
                                    "channel": "phone", "sent_at": "2026-02-20T09:00:00Z",
                                    "sent_by": "hand", "balance_cents": 40_000,
                                    "overdue_cents": 40_000,
                                    "oldest_due_at": readable["oldest_due_at"],
                                    "oldest_age_days": 50, "note": ""}]
    # The readable hand marker suppresses a repeat but not the escalation to level 4.
    alpha["sent"].append(listed["reminders"][0])
    assert payment_reminders.reminder_schedule(store, BASE)["customers"][0] == \
        expected_row(alpha, BASE, 14)
    assert expected_row(alpha, BASE, 14)["due_reason"] == "escalation"  # type: ignore[index]
    summary = payment_reminders.reminder_summary(store)
    assert summary["count"] == 1 and summary["unreadable_records"] == len(variants) + 1

def test_current_register_and_allocation_edges(store: Store, actor: str) -> None:
    world: list[dict[str, Any]] = []
    with store.transaction():
        mixed = new_customer(store, world, "MIXED", blocked=True, name="Mixed =formula\nCo")
        old = add_rental(store, mixed, BASE - timedelta(days=70), 40_000, 15_000)
        add_rental(store, mixed, BASE - timedelta(days=2), 10_000)
        ghost = new_customer(store, world, "GHOSTDEBT")
        add_payment(store, ghost, 7_000, "refund", note="goodwill")  # balance, no rental
        over = new_customer(store, world, "OVER")
        add_rental(store, over, BASE - timedelta(days=40), 1_000)
        add_payment(store, over, 500, "refund", note="goodwill")  # beyond rental capacity
    schedule = payment_reminders.reminder_schedule(store, BASE)
    assert schedule == expected_schedule(world, BASE)
    rows = {row["customer_code"]: row for row in schedule["customers"]}
    assert rows["MIXED"]["blocked"] is True and rows["MIXED"]["due"] is True
    assert rows["GHOSTDEBT"]["oldest_due_at"] is None and rows["GHOSTDEBT"]["due"] is False
    assert rows["GHOSTDEBT"]["next_due_at"] is None and rows["GHOSTDEBT"]["current_cents"] == 7_000
    assert rows["OVER"]["balance_cents"] == 1_500 and rows["OVER"]["current_cents"] == 500
    assert rows["OVER"]["days_31_60_cents"] == 1_000 and rows["OVER"]["implied_level"] == 3
    with raises_code(StateError, "nothing_overdue"):
        payment_reminders.record_reminder_sent(store, actor, "GHOSTDEBT", at=BASE)
    sent = payment_reminders.record_reminder_sent(store, actor, "MIXED", at=BASE)
    mixed["sent"].append(sent)
    assert sent["level"] == 4
    with store.transaction():
        add_payment(store, mixed, 40_000, "payment", old)  # oldest debt clears
        add_payment(store, mixed, 15_000, "refund", note="Deposit Refund returned")
        store.connection.execute(
            "UPDATE customers SET code = 'MIXED2', name = 'Renamed', contact = 'new@example.test',"
            " blocked = 0 WHERE id = ?", (mixed["id"],))
    mixed.update(code="MIXED2", name="Renamed", contact="new@example.test", blocked=False)
    for item in mixed["sent"]:
        item.update(customer_code="MIXED2", name="Renamed")
    schedule = payment_reminders.reminder_schedule(store, BASE + timedelta(days=1))
    assert schedule == expected_schedule(world, BASE + timedelta(days=1))
    row = next(r for r in schedule["customers"] if r["customer_code"] == "MIXED2")
    assert row["balance_cents"] == 10_000 and row["deposit_held_cents"] == 0
    assert row["implied_level"] == 1 and row["due"] is False
    assert row["next_due_at"] == stamp(BASE + timedelta(days=14))  # repeat, not escalation
    assert payment_reminders.list_reminders(store, "MIXED2")["reminders"][0]["name"] == "Renamed"
    with raises_code(NotFoundError, "customer_not_found"):
        payment_reminders.list_reminders(store, "MIXED")

def test_cli_reminder_law(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db, world = str(tmp_path / "kitward.db"), []
    opened = Store.open(db)
    with opened.transaction():
        late = new_customer(opened, world, "LATE")
        add_rental(opened, late, BASE - timedelta(days=20), 20_000)
        fine = new_customer(opened, world, "FINE")
        add_rental(opened, fine, BASE + timedelta(days=5), 2_000)
    opened.close()
    at = stamp(BASE)
    code, schedule = run_cli_json(db, capsys, "payment-reminder", "schedule", "--at", at)
    assert code == 1 and schedule == expected_schedule(world, BASE)
    code, sent = run_cli_json(db, capsys, "payment-reminder", "record", "LATE", "--at", at,
                              "--channel", "sms", "--note", "texted")
    assert code == 0 and sent["level"] == 2 and sent["sent_by"] == CLI_ACTOR
    world[0]["sent"].append(sent)
    code, schedule = run_cli_json(db, capsys, "payment-reminder", "schedule", "--at", at)
    assert code == 0 and schedule == expected_schedule(world, BASE)
    code, error = run_cli_json(db, capsys, "payment-reminder", "record", "LATE", "--at", at)
    assert code == 1 and error["error"] == "reminder_not_due"
    code, error = run_cli_json(db, capsys, "payment-reminder", "record", "FINE", "--at", at)
    assert code == 1 and error["error"] == "nothing_overdue"
    code, error = run_cli_json(db, capsys, "payment-reminder", "record", "GHOST", "--at", at)
    assert code == 1 and error["error"] == "customer_not_found"
    code, listed = run_cli_json(db, capsys, "payment-reminder", "list", "--level", "2")
    assert code == 0 and listed["count"] == 1
    code, summary = run_cli_json(db, capsys, "payment-reminder", "summary",
                                 "--from", at, "--to", stamp(BASE + timedelta(days=1)))
    assert code == 0 and summary["count"] == 1 and summary["by_channel"]["sms"] == 1
    code, error = run_cli_json(db, capsys, "payment-reminder", "schedule", "--at", at,
                               "--repeat-days", "0")
    assert code == 2 and error["error"] == "bad_int"
# fmt: on
