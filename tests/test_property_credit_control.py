"""Property laws for credit control (see test_credit_control for examples)."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
from __future__ import annotations

import json
import random
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

import conftest
from conftest import CLI_ACTOR, audit_count, raises_code, run_cli_json
from kitward import credit_control as cc
from kitward.errors import ValidationError
from kitward.store import Store

UTC, AS_OF = timezone.utc, datetime(2026, 3, 15, 9, 0, tzinfo=timezone.utc)
CREATED = "2026-01-01T00:00:00Z"
# fmt: off
BUCKETS = ("current_cents", "days_1_30_cents", "days_31_60_cents",
           "days_61_90_cents", "days_over_90_cents")
Cust = dict[str, Any]

def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

def is_custody_refund(kind: str, note: str) -> bool:
    return kind == "refund" and note.lower().startswith("deposit refund")

def settle_value(kind: str, note: str, amount: int) -> int:
    """Settlement effect: custody and deposit money never settle a balance."""
    if is_custody_refund(kind, note):
        return 0
    if kind in ("payment", "writeoff"):
        return amount
    return -amount if kind == "refund" else 0

def new_customer(store: Store, world: list[Cust], code: str, name: str,
                 limit: int = 0, blocked: bool = False) -> Cust:
    cursor = store.connection.execute(
        "INSERT INTO customers(code, name, credit_limit_cents, blocked, created_at) "
        "VALUES (?, ?, ?, ?, ?)", (code, name, limit, int(blocked), CREATED))
    cust: Cust = {"id": int(cursor.lastrowid or 0), "code": code, "name": name,
                  "limit": limit, "blocked": blocked, "rentals": [], "payments": []}
    world.append(cust)
    return cust

def add_rental(store: Store, cust: Cust, due: datetime, charges: list[int],
               held: int = 0) -> dict[str, Any]:
    start = stamp(due - timedelta(days=1))
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, "
        "created_at) VALUES (?, ?, ?, 'fulfilled', ?, ?)",
        (cust["id"], start, stamp(due), max(0, sum(charges)), CREATED))
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, status, "
        "deposit_held_cents, created_at) VALUES (?, ?, ?, 'returned', ?, ?)",
        (int(cursor.lastrowid or 0), start, stamp(due), held, CREATED))
    rental = {"seq": int(cursor.lastrowid or 0), "due": due, "charges": sum(charges),
              "settled": 0, "held": held}
    for index, amount in enumerate(charges):
        kind = ("rental", "late", "damage", "other")[index % 4]
        store.connection.execute(
            "INSERT INTO charges(rental_id, kind, amount_cents, created_at) "
            "VALUES (?, ?, ?, ?)", (rental["seq"], kind, amount, CREATED))
    cust["rentals"].append(rental)
    return rental

def add_payment(store: Store, cust: Cust, kind: str, amount: int, note: str = "",
                rental: dict[str, Any] | None = None) -> None:
    store.connection.execute(
        "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (cust["id"], rental["seq"] if rental else None, kind, amount, note, CREATED))
    cust["payments"].append((kind, amount, note))
    if rental is not None:
        rental["settled"] += settle_value(kind, note, amount)

def balance_of(cust: Cust) -> int:
    charges = sum(rental["charges"] for rental in cust["rentals"])
    settled = sum(settle_value(k, n, a) for k, a, n in cust["payments"])
    return charges - settled

def deposit_of(cust: Cust) -> int:
    held = sum(rental["held"] for rental in cust["rentals"])
    refunded = sum(a for k, a, n in cust["payments"] if is_custody_refund(k, n))
    return held - refunded

def utilisation(balance: int, limit: int) -> float | None:
    """Percent to 2dp, half away from zero, by exact integer arithmetic."""
    if limit <= 0:
        return None
    numerator = balance * 10_000
    rounded = (2 * abs(numerator) + limit) // (2 * limit)
    return (rounded if numerator >= 0 else -rounded) / 100

def bucket_for(age_seconds: int) -> str:
    days = age_seconds // 86_400 if age_seconds >= 0 else -1
    return BUCKETS[0 if days <= 0 else 1 if days <= 30 else 2 if days <= 60
                   else 3 if days <= 90 else 4]

def expected_report(world: list[Cust], as_of: datetime, threshold: int) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for cust in sorted(world, key=lambda item: item["code"]):
        balance, limit, blocked = balance_of(cust), cust["limit"], cust["blocked"]
        if balance <= 0 and not (blocked and balance != 0):
            continue
        buckets = dict.fromkeys(BUCKETS, 0)
        oldest_due: datetime | None = None
        if balance > 0:
            remaining = balance
            for rental in sorted(cust["rentals"], key=lambda r: (r["due"], r["seq"])):
                capacity = rental["charges"] - rental["settled"]
                if remaining <= 0 or capacity <= 0:
                    continue
                allocated = min(capacity, remaining)
                buckets[bucket_for(int((as_of - rental["due"]).total_seconds()))] += allocated
                remaining -= allocated
                if oldest_due is None:
                    oldest_due = rental["due"]
            if remaining > 0:
                buckets["current_cents"] += remaining
        oldest_age = None
        if oldest_due is not None:
            oldest_age = max(0, int((as_of - oldest_due).total_seconds()) // 86_400)
        over_by = balance - limit if limit > 0 else 0
        reasons = (["over_credit_limit"] if over_by > 0 else []) + (
            ["overdue_beyond_threshold"]
            if oldest_age is not None and oldest_age > threshold else [])
        rows.append({
            "customer_code": cust["code"], "name": cust["name"], "blocked": blocked,
            "credit_limit_cents": limit, "balance_cents": balance,
            "deposit_held_cents": deposit_of(cust), "over_limit": over_by > 0,
            "over_by_cents": max(0, over_by),
            "headroom_cents": limit - balance if limit > 0 else None,
            "utilisation_percent": utilisation(balance, limit), **buckets,
            "overdue_cents": sum(buckets[key] for key in BUCKETS[1:]),
            "oldest_due_at": stamp(oldest_due) if oldest_due else None,
            "oldest_age_days": oldest_age, "hold_reasons": reasons,
            "recommended_hold": bool(reasons) and not blocked})
    over = [row for row in rows if row["over_limit"]]
    blocked_rows = [row for row in rows if row["blocked"]]
    recommended = [row for row in rows if row["recommended_hold"]]
    return {
        "as_of": stamp(as_of), "threshold_days": threshold, "customers": rows,
        "over_limit": [row["customer_code"] for row in over],
        "blocked_with_balance": [row["customer_code"] for row in blocked_rows],
        "recommended_holds": [
            {"customer_code": row["customer_code"], "reasons": row["hold_reasons"],
             "balance_cents": row["balance_cents"], "over_by_cents": row["over_by_cents"],
             "oldest_due_at": row["oldest_due_at"],
             "oldest_age_days": row["oldest_age_days"]} for row in recommended],
        "totals": {
            "customer_count": len(rows),
            "balance_cents": sum(max(0, row["balance_cents"]) for row in rows),
            "over_limit_count": len(over),
            "over_by_cents": sum(row["over_by_cents"] for row in over),
            "blocked_with_balance_count": len(blocked_rows),
            "blocked_balance_cents": sum(row["balance_cents"] for row in blocked_rows),
            "recommended_hold_count": len(recommended),
            "overdue_cents": sum(row["overdue_cents"] for row in rows),
            **{key: sum(row[key] for row in rows) for key in BUCKETS}}}

def snapshot(store: Store) -> dict[str, Any]:
    tables = ("customers", "rentals", "charges", "payments", "audit_log")
    return {t: store.fetch_all(f"SELECT * FROM {t} ORDER BY id") for t in tables}  # noqa: S608

def audits(store: Store) -> list[dict[str, Any]]:
    rows = store.fetch_all(
        "SELECT actor, action, entity, entity_id, detail FROM audit_log ORDER BY id")
    return [{**row, "detail": json.loads(row["detail"])} for row in rows]

def hold_audit(actor: str, cust: Cust, hold: dict[str, Any], threshold: int,
               as_of: datetime) -> dict[str, Any]:
    detail = {"credit_hold": True, "customer_code": cust["code"],
              "reasons": hold["reasons"], "balance_cents": hold["balance_cents"],
              "over_by_cents": hold["over_by_cents"],
              "oldest_due_at": hold["oldest_due_at"],
              "oldest_age_days": hold["oldest_age_days"],
              "threshold_days": threshold, "as_of": stamp(as_of)}
    return {"actor": actor, "action": "customer.block", "entity": "customer",
            "entity_id": cust["id"], "detail": detail}

def test_seeded_walk_model(store: Store) -> None:
    rng, world = random.Random(20260315), []
    specs = [("C-05", "=SUM(A1)\nCo", 20_000, False), ("C-01", "Alpha", 0, False),
             ("C-08", "Hôtel ☃", 5_000, True), ("C-03", "Gamma", 1, False),
             ("C-07", "Eta", 0, True), ("C-02", "Beta", 50_000, False),
             ("C-06", "Zeta", 10_000, False), ("C-04", "Delta", 0, False)]
    with store.transaction():
        for code, name, limit, blocked in specs:
            new_customer(store, world, code, name, limit, blocked)
        for cust in world[:5]:
            rental = add_rental(store, cust, AS_OF - timedelta(days=45), [30_000], 8_000)
            add_payment(store, cust, "payment", 5_000, rental=rental)
    keys = ("recommended", "over", "overdue", "blocked", "credit", "omitted",
            "held", "already", "applied")
    counters, audit_model = dict.fromkeys(keys, 0), []
    notes = ["", "card", "deposit refund part", "Deposit Refund", " deposit refund",
             "deposit refunds", "ordinary refund"]
    for _step in range(260):
        cust, roll = rng.choice(world), rng.random()
        with store.transaction():
            if roll < 0.38:
                due = AS_OF + timedelta(days=rng.randint(-160, 40),
                                        seconds=rng.choice([0, 3_600, 86_399]))
                charges = [rng.randint(-5_000, 60_000)]
                if rng.random() < 0.4:
                    charges.append(rng.randint(-2_000, 10_000))
                add_rental(store, cust, due, charges, rng.choice([0, 0, 5_000, 30_000]))
            elif roll < 0.68:
                kind = rng.choice(["payment", "payment", "writeoff", "refund", "deposit"])
                tied = cust["rentals"] and rng.random() < 0.6
                rental = rng.choice(cust["rentals"]) if tied else None
                add_payment(store, cust, kind, rng.randint(1, 40_000),
                            rng.choice(notes), rental)
            elif roll < 0.85:
                cust["limit"] = rng.choice([0, 1, 5_000, 20_000, 100_000])
                cust["blocked"] = rng.random() < 0.35
                cust["name"] = rng.choice(["Alpha", "Renamed ☃", "=cmd", "Line\nBreak"])
                store.connection.execute(
                    "UPDATE customers SET credit_limit_cents = ?, blocked = ?, name = ? "
                    "WHERE id = ?", (cust["limit"], int(cust["blocked"]), cust["name"],
                                     cust["id"]))
        if roll >= 0.85:
            threshold = rng.choice([0, 30, 90])
            moment = AS_OF + timedelta(days=rng.randint(-10, 60))
            before = expected_report(world, moment, threshold)
            actor = rng.choice(["tester", "  padded actor  "])
            result = cc.apply_holds(store, actor, threshold, as_of=moment)
            by_code = {item["code"]: item for item in world}
            already = [row["customer_code"] for row in before["customers"]
                       if row["blocked"] and row["hold_reasons"]]
            assert result == {"as_of": stamp(moment), "threshold_days": threshold,
                              "held": before["recommended_holds"],
                              "held_count": len(before["recommended_holds"]),
                              "already_blocked": already}
            for hold in before["recommended_holds"]:
                held_cust = by_code[hold["customer_code"]]
                held_cust["blocked"] = True
                audit_model.append(
                    hold_audit(actor.strip(), held_cust, hold, threshold, moment))
            counters["held"] += len(before["recommended_holds"])
            counters["already"] += len(already)
            counters["applied"] += 1
            assert audits(store) == audit_model
        moment = AS_OF + timedelta(days=rng.randint(-20, 80),
                                    seconds=rng.choice([0, 3_600]))
        threshold = rng.choice([0, 1, 30, 90, 3_650])
        expected = expected_report(world, moment, threshold)
        assert cc.credit_control_report(store, moment, threshold_days=threshold) == expected
        assert audit_count(store) == len(audit_model)
        rows = expected["customers"]
        counters["recommended"] += bool(expected["recommended_holds"])
        counters["over"] += bool(expected["over_limit"])
        counters["overdue"] += any(
            "overdue_beyond_threshold" in row["hold_reasons"] for row in rows)
        counters["blocked"] += bool(expected["blocked_with_balance"])
        counters["credit"] += any(row["balance_cents"] < 0 for row in rows)
        counters["omitted"] += len(rows) < len(world)
    floors = {"applied": 15, "held": 5, "already": 5, "recommended": 20,
              "over": 20, "overdue": 20, "blocked": 20, "credit": 5, "omitted": 20}
    assert all(counters[key] >= floor for key, floor in floors.items()), counters

def test_aging_boundaries_and_allocation(store: Store) -> None:
    world: list[Cust] = []
    ages = [-86_400, -1, 0, 86_399, 86_400, 30 * 86_400 - 1, 30 * 86_400,
            31 * 86_400 - 1, 31 * 86_400, 60 * 86_400, 61 * 86_400,
            90 * 86_400, 91 * 86_400, 200 * 86_400]
    with store.transaction():
        for index, age in enumerate(ages):
            cust = new_customer(store, world, f"A{index:02d}", f"Age {index}")
            add_rental(store, cust, AS_OF - timedelta(seconds=age), [1_000 + index * 137])
        alloc = new_customer(store, world, "ALLOC", "Allocation")
        first = add_rental(store, alloc, AS_OF - timedelta(days=100), [10_000])
        add_payment(store, alloc, "payment", 10_000, rental=first)
        second = add_rental(store, alloc, AS_OF - timedelta(days=40), [10_000])
        add_payment(store, alloc, "refund", 3_000, "ordinary", second)
        add_rental(store, alloc, AS_OF - timedelta(days=5), [10_000])
        add_payment(store, alloc, "payment", 6_000)  # unallocated clears oldest first
        beyond = new_customer(store, world, "BEYOND", "Beyond capacity")
        add_rental(store, beyond, AS_OF - timedelta(days=100), [5_000])
        add_payment(store, beyond, "refund", 7_000, "ordinary")
        norent = new_customer(store, world, "NORENT", "No rentals", 100)
        add_payment(store, norent, "refund", 7_000, "ordinary")
        custody = new_customer(store, world, "CUSTODY", "Custody")
        rental = add_rental(store, custody, AS_OF - timedelta(days=10), [4_000], 9_000)
        add_payment(store, custody, "deposit", 9_000, rental=rental)
        add_payment(store, custody, "refund", 4_000, "DEPOSIT REFUND deposit", rental)
        add_payment(store, custody, "refund", 1_000, " deposit refund", rental)
    for threshold in (0, 30, 90):
        assert cc.credit_control_report(store, AS_OF, threshold_days=threshold) == \
            expected_report(world, AS_OF, threshold)
    rows = {row["customer_code"]: row
            for row in cc.credit_control_report(store, AS_OF)["customers"]}
    for index, bucket in enumerate([0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 3, 3, 4, 4]):
        row = rows[f"A{index:02d}"]
        assert [row[key] for key in BUCKETS] == [
            row["balance_cents"] if slot == bucket else 0 for slot in range(5)]
    alloc, beyond, norent = rows["ALLOC"], rows["BEYOND"], rows["NORENT"]
    assert (alloc["days_31_60_cents"], alloc["days_1_30_cents"],
            alloc["oldest_age_days"]) == (13_000, 4_000, 40)
    assert (beyond["days_over_90_cents"], beyond["current_cents"]) == (5_000, 7_000)
    assert norent["current_cents"] == 7_000 and norent["oldest_due_at"] is None
    assert norent["hold_reasons"] == ["over_credit_limit"]
    custody = rows["CUSTODY"]
    assert (custody["balance_cents"], custody["deposit_held_cents"]) == (5_000, 5_000)
    assert audit_count(store) == 0

def test_validation_precedence_and_boundaries(store: Store, actor: str) -> None:
    world: list[Cust] = []
    with store.transaction():
        exact = new_customer(store, world, "EXACT", "Exact", 5_000)
        add_rental(store, exact, AS_OF - timedelta(days=30, seconds=86_399), [5_000])
    before = snapshot(store)
    for threshold in (-1, 3_651, True, "30", 1.5, None, 10**5000):
        with raises_code(ValidationError, "bad_int") as caught:
            cc.credit_control_report(store, AS_OF, threshold_days=threshold)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    for moment in (datetime(2026, 3, 15, 9, 0),
                   datetime(2026, 3, 15, 9, 0, tzinfo=conftest.OffsetlessTz()),
                   "2026-03-15T09:00:00", "not-a-time", "", 0, 20260315):
        with raises_code(ValidationError, "bad_time"):
            cc.credit_control_report(store, moment)  # type: ignore[arg-type]
    # Threshold is judged before the instant; actor before both in apply_holds.
    stacked = [
        ("bad_int", lambda: cc.credit_control_report(store, "x", threshold_days=-1)),
        ("blank", lambda: cc.apply_holds(store, "  ", -1, as_of="x")),
        ("blank", lambda: cc.apply_holds(store, None, 30, as_of=AS_OF)),  # type: ignore[arg-type]
        ("too_long", lambda: cc.apply_holds(store, "a" * 121, 30, as_of=AS_OF)),
        ("bad_int", lambda: cc.apply_holds(store, actor, -1, as_of="x")),
        ("bad_time", lambda: cc.apply_holds(store, actor, 30, as_of="x"))]
    for code, call in stacked:
        with raises_code(ValidationError, code):
            call()
    assert snapshot(store) == before
    # Offset spellings normalise; exact limit and exact threshold do not hold.
    assert cc.credit_control_report(store, "2026-03-15T11:00:00+02:00") == \
        expected_report(world, AS_OF, 30)
    row = cc.credit_control_report(store, AS_OF)["customers"][0]
    assert row["over_limit"] is False and row["oldest_age_days"] == 30
    assert row["hold_reasons"] == [] and row["utilisation_percent"] == 100.0
    later = cc.credit_control_report(store, AS_OF + timedelta(seconds=1))
    assert later["customers"][0]["hold_reasons"] == ["overdue_beyond_threshold"]
    assert cc.credit_control_report(store, AS_OF, threshold_days=0)["customers"]
    wide = cc.credit_control_report(store, AS_OF, threshold_days=3_650)
    assert wide["threshold_days"] == 3_650
    with store.transaction():
        add_rental(store, exact, AS_OF, [1])
    row = cc.credit_control_report(store, AS_OF, threshold_days=3_650)["customers"][0]
    assert row["over_by_cents"] == 1 and row["hold_reasons"] == ["over_credit_limit"]
    result = cc.apply_holds(store, f"  {'a' * 120}  ", 3_650, as_of=AS_OF)
    assert result["held_count"] == 1 and audits(store)[0]["actor"] == "a" * 120

def test_apply_holds_lifecycle_and_atomicity(store: Store, actor: str) -> None:
    world: list[Cust] = []
    with store.transaction():
        over = new_customer(store, world, "A-OVER", "Over", 1_000)
        add_rental(store, over, AS_OF - timedelta(days=5), [3_000])
        old = new_customer(store, world, "B-OLD", "Old")
        add_rental(store, old, AS_OF - timedelta(days=80), [2_000])
        both = new_customer(store, world, "C-BOTH", "Both", 100)
        add_rental(store, both, AS_OF - timedelta(days=80), [2_000])
        blocked = new_customer(store, world, "D-BLOCKED", "Blocked", 100, True)
        add_rental(store, blocked, AS_OF - timedelta(days=80), [2_000])
        credit = new_customer(store, world, "E-CREDIT", "Credit", 100, True)
        add_payment(store, credit, "payment", 500)
        fine = new_customer(store, world, "F-FINE", "Fine", 100_000)
        add_rental(store, fine, AS_OF + timedelta(days=5), [2_000])
    # A failure auditing the second hold rolls the whole application back.
    with store.transaction():
        store.connection.execute(
            "CREATE TRIGGER boom BEFORE INSERT ON audit_log "
            f"WHEN NEW.entity_id = {old['id']} BEGIN SELECT RAISE(ABORT, 'boom'); END")
    with pytest.raises(sqlite3.Error):
        cc.apply_holds(store, actor, 30, as_of=AS_OF)
    assert audit_count(store) == 0
    assert store.fetch_all("SELECT code FROM customers WHERE blocked = 1 ORDER BY code") == \
        [{"code": "D-BLOCKED"}, {"code": "E-CREDIT"}]
    with store.transaction():
        store.connection.execute("DROP TRIGGER boom")
    expected = expected_report(world, AS_OF, 30)
    result = cc.apply_holds(store, f"  {actor}  ", 30, as_of=AS_OF)
    assert result == {"as_of": stamp(AS_OF), "threshold_days": 30,
                      "held": expected["recommended_holds"], "held_count": 3,
                      "already_blocked": ["D-BLOCKED"]}
    by_code = {cust["code"]: cust for cust in world}
    audit_model = [hold_audit(actor, by_code[hold["customer_code"]], hold, 30, AS_OF)
                   for hold in expected["recommended_holds"]]
    assert audits(store) == audit_model
    for hold in expected["recommended_holds"]:
        by_code[hold["customer_code"]]["blocked"] = True
    again = cc.apply_holds(store, actor, 30, as_of=AS_OF)
    assert again["held"] == [] and again["held_count"] == 0
    assert again["already_blocked"] == ["A-OVER", "B-OLD", "C-BOTH", "D-BLOCKED"]
    assert audits(store) == audit_model
    # Paying down into credit does not lift a hold; it leaves the qualifying list.
    with store.transaction():
        add_payment(store, over, "payment", 4_000)
    report = cc.credit_control_report(store, AS_OF)
    assert report == expected_report(world, AS_OF, 30)
    row = next(r for r in report["customers"] if r["customer_code"] == "A-OVER")
    assert row["blocked"] is True and row["balance_cents"] == -1_000
    assert cc.apply_holds(store, actor, 30, as_of=AS_OF)["already_blocked"] == \
        ["B-OLD", "C-BOTH", "D-BLOCKED"]
    # Manual unblock of a still-qualifying customer re-holds with a fresh audit.
    with store.transaction():
        store.connection.execute(
            "UPDATE customers SET blocked = 0 WHERE id = ?", (old["id"],))
    old["blocked"] = False
    result = cc.apply_holds(store, actor, 30, as_of=AS_OF)
    assert [hold["customer_code"] for hold in result["held"]] == ["B-OLD"]
    assert audit_count(store) == len(audit_model) + 1
    old["blocked"] = True
    assert cc.credit_control_report(store, AS_OF) == expected_report(world, AS_OF, 30)

def test_inclusion_utilisation_and_current_register(store: Store) -> None:
    world: list[Cust] = []
    with store.transaction():
        pos = new_customer(store, world, "POS", "Positive", 800)
        add_rental(store, pos, AS_OF, [1])
        neg = new_customer(store, world, "NEG-B", "Negative blocked", 800, True)
        add_payment(store, neg, "payment", 1)  # blocked, in credit by one cent
        new_customer(store, world, "ZERO", "Zero")
        new_customer(store, world, "ZERO-B", "Zero blocked", 100, True)
        plain_neg = new_customer(store, world, "NEG", "Negative")
        add_payment(store, plain_neg, "payment", 500)
        exact = new_customer(store, world, "EXACT", "Exact", 5_000)
        add_rental(store, exact, AS_OF, [5_000])
        over = new_customer(store, world, "OVER", "Over by one", 5_000)
        add_rental(store, over, AS_OF, [5_001])
        custody = new_customer(store, world, "CUSTODY", "Custody")
        add_rental(store, custody, AS_OF, [2_000], 100)
        add_payment(store, custody, "refund", 300, "deposit refund excess")
    report = cc.credit_control_report(store, AS_OF)
    assert report == expected_report(world, AS_OF, 30)
    rows = {row["customer_code"]: row for row in report["customers"]}
    assert set(rows) == {"POS", "NEG-B", "EXACT", "OVER", "CUSTODY"}
    assert rows["POS"]["utilisation_percent"] == 0.13
    assert rows["NEG-B"]["utilisation_percent"] == -0.13
    assert rows["NEG-B"]["headroom_cents"] == 801
    assert rows["NEG-B"]["oldest_due_at"] is None
    assert rows["EXACT"]["over_limit"] is False and rows["OVER"]["over_by_cents"] == 1
    assert rows["CUSTODY"]["deposit_held_cents"] == -200
    totals = report["totals"]
    assert (totals["balance_cents"], totals["blocked_balance_cents"]) == (12_002, -1)
    # The register is read live: rename, recode, relimit and block/unblock.
    with store.transaction():
        store.connection.execute(
            "UPDATE customers SET code = 'AAA', name = 'Renamed', "
            "credit_limit_cents = 0, blocked = 1 WHERE id = ?", (pos["id"],))
        store.connection.execute(
            "UPDATE customers SET blocked = 0 WHERE id = ?", (neg["id"],))
    pos.update(code="AAA", name="Renamed", limit=0, blocked=True)
    neg["blocked"] = False
    report = cc.credit_control_report(store, AS_OF)
    assert report == expected_report(world, AS_OF, 30)
    assert report["customers"][0]["customer_code"] == "AAA"
    assert "NEG-B" not in {row["customer_code"] for row in report["customers"]}
    assert audit_count(store) == 0

def test_cli_credit_control_law(tmp_path: Path,
                                capsys: pytest.CaptureFixture[str]) -> None:
    db, world = str(tmp_path / "kitward.db"), []
    opened = Store.open(db)
    with opened.transaction():
        over = new_customer(opened, world, "OVER", "Over", 1_000)
        add_rental(opened, over, AS_OF - timedelta(days=80), [3_000])
        fine = new_customer(opened, world, "FINE", "Fine", 100_000)
        add_rental(opened, fine, AS_OF + timedelta(days=5), [2_000])
    opened.close()
    at = stamp(AS_OF)
    code, report = run_cli_json(db, capsys, "credit-control", "report",
                                "--at", at, "--threshold-days", "30")
    assert code == 1 and report == expected_report(world, AS_OF, 30)
    code, applied = run_cli_json(db, capsys, "credit-control", "apply-holds",
                                 "--at", at, "--threshold-days", "30")
    assert code == 0 and applied["held_count"] == 1 and applied["already_blocked"] == []
    over["blocked"] = True
    code, report = run_cli_json(db, capsys, "credit-control", "report",
                                "--at", at, "--threshold-days", "30")
    assert code == 0 and report == expected_report(world, AS_OF, 30)
    assert report["over_limit"] == ["OVER"] and report["recommended_holds"] == []
    code, applied = run_cli_json(db, capsys, "credit-control", "apply-holds",
                                 "--at", at, "--threshold-days", "30")
    assert code == 0 and applied["held"] == [] and applied["already_blocked"] == ["OVER"]
    for threshold in ("-1", "3651"):
        code, error = run_cli_json(db, capsys, "credit-control", "report",
                                   "--at", at, "--threshold-days", threshold)
        assert code == 2 and error["error"] == "bad_int" and error["exit_status"] == 2
    reopened = Store.open(db)
    assert audits(reopened)[0]["actor"] == CLI_ACTOR
    reopened.close()  # the CLI actor is the audited actor
# fmt: on
