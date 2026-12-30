"""Property shift handover: exact snapshot, classification and audit models."""

from __future__ import annotations  # noqa: I001

import random
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from conftest import CREATED, BrokenTz, OffsetlessTz, WideTz, audit_count, raises_code
from conftest import run_cli_json
from conftest import seed_fleet, stamp
from kitward import shift_handover
from kitward.errors import ValidationError
from kitward.store import Store

# fmt: off
UTC = timezone.utc
BASE = datetime(2026, 2, 4, 12, 0, tzinfo=UTC)
CUST = {1: ("CUST-1", "Alpha Builders"), 2: ("CUST-2", "Beta Sites"),
        3: ("CUST-BAD", "Blocked Co")}
ASSET = {1: ("GEN-1", "Generator 5kW", "NORTH"), 2: ("GEN-2", "Generator 9kW", "NORTH"),
         3: ("DRILL-1", "Rotary drill", "SOUTH"), 4: ("SAW-1", "Cut-off saw", "SOUTH")}
OPEN_CLAIMS = ("open", "assessed", "approved")

def ts(hours: float = 0, seconds: float = 0) -> str:
    return stamp(BASE + timedelta(hours=hours, seconds=seconds))
def clean(item: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in item.items() if not key.startswith("_")}
def section(items: list[dict[str, Any]]) -> dict[str, Any]:
    return {"count": len(items), "ids": [item["id"] for item in items], "items": items}
def expected(world: dict[str, list[dict[str, Any]]], as_of: datetime) -> dict[str, Any]:
    text = stamp(as_of)
    day_end = stamp(datetime.combine(as_of.date() + timedelta(days=1), time.min, tzinfo=UTC))
    rentals = sorted((clean(r) for r in world["rentals"] if r["_status"] == "out"),
                     key=lambda r: (r["due_at"], r["id"]))
    overdue = [r for r in rentals if r["due_at"] < text]
    today = [r for r in rentals if text <= r["due_at"] < day_end]
    maint = sorted((clean(m) for m in world["maintenance"] if m["_status"] == "in_progress"),
                   key=lambda m: (m["ends_at"], m["id"]))
    deliveries = sorted(
        ({**clean(d), "overdue": d["scheduled_at"] < text} for d in world["deliveries"]
         if d["status"] in ("scheduled", "en_route")),
        key=lambda d: (d["scheduled_at"], d["id"]))
    notes = sorted((clean(n) for n in world["notifications"] if n["_read_at"] is None),
                   key=lambda n: (n["created_at"], n["id"]))
    claims = sorted((clean(c) for c in world["claims"] if c["status"] in OPEN_CLAIMS),
                    key=lambda c: (c["created_at"], c["id"]))
    return {"as_of": text, "day_ends_at": day_end, "out_rentals": section(rentals),
        "overdue_rentals": section(overdue), "due_today": section(today),
        "maintenance_in_progress": section(maint), "pending_deliveries": section(deliveries),
        "unread_notifications": section(notes), "open_claims": section(claims),
        "summary": {"out_rentals": len(rentals), "overdue_rentals": len(overdue),
            "due_today": len(today), "maintenance_in_progress": len(maint),
            "pending_deliveries": len(deliveries),
            "overdue_deliveries": sum(1 for d in deliveries if d["overdue"]),
            "unread_notifications": len(notes), "open_claims": len(claims),
            "deposits_held_cents": sum(r["deposit_held_cents"] for r in rentals),
            "open_claims_claimed_cents": sum(c["claimed_cents"] for c in claims),
            "open_claims_assessed_cents": sum(c["assessed_cents"] or 0 for c in claims)}}
def detail_of(report: dict[str, Any], note: str = "") -> str:
    summary = report["summary"]
    def ids(name: str) -> str:
        return ", ".join(str(i) for i in report[name]["ids"]) or "none"
    text = (f"as_of {report['as_of']}, out {summary['out_rentals']} ({ids('out_rentals')}), "
        f"overdue {summary['overdue_rentals']} ({ids('overdue_rentals')}), "
        f"due_today {summary['due_today']} ({ids('due_today')}), "
        f"maintenance {summary['maintenance_in_progress']} "
        f"({ids('maintenance_in_progress')}), "
        f"deliveries {summary['pending_deliveries']} ({ids('pending_deliveries')}), "
        f"unread {summary['unread_notifications']} ({ids('unread_notifications')}), "
        f"claims {summary['open_claims']} ({ids('open_claims')})")
    return f"{text}; note: {note}" if note else text

def seed_world(store: Store) -> dict[str, list[dict[str, Any]]]:
    """A seeded live world: every status, ordering ties, hostile text."""
    seed_fleet(store)
    rng = random.Random(20260204)  # noqa: S311 - seeded test data
    world: dict[str, list[dict[str, Any]]] = {
        "rentals": [], "maintenance": [], "deliveries": [], "notifications": [], "claims": []}
    due_hours = [-72, -25, -1, 0, 0, 1, 5, 11, 12, 12, 36, 96]
    with store.transaction() as conn:
        for rid in range(1, 15):
            customer = rng.choice([1, 2, 3])
            assets = rng.sample([1, 2, 3, 4], rng.choice([0, 1, 1, 2, 3]))
            due = ts(rng.choice(due_hours)) if rid > 4 else ts([-1, 0, 5, 36][rid - 1])
            status = "out" if rid <= 10 or rng.random() < 0.7 else "returned"
            deposit = rng.choice([0, 1, 999, 50000, 123456789])
            conn.execute(
                "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
                "quoted_cents, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
                (rid, customer, ts(-240), due, rng.choice(
                    ["draft", "confirmed", "fulfilled", "cancelled", "expired"]), CREATED))
            for asset in assets:
                conn.execute("INSERT INTO reservation_lines(reservation_id, asset_id, "
                             "daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 0)",
                             (rid, asset))
            conn.execute(
                "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
                "status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (rid, rid, ts(-120 + rid), due, ts(-2) if status == "returned" else None,
                 status, deposit, CREATED))
            world["rentals"].append({
                "id": rid, "reservation_id": rid, "customer_code": CUST[customer][0],
                "customer_name": CUST[customer][1], "checked_out_at": ts(-120 + rid),
                "due_at": due, "asset_codes": sorted(ASSET[a][0] for a in assets),
                "deposit_held_cents": deposit, "_status": status})
        for mid in range(1, 11):
            asset = rng.choice([1, 2, 3, 4])
            status = "in_progress" if mid <= 3 else rng.choice(
                ["scheduled", "in_progress", "done", "cancelled"])
            ends = ts(rng.choice([-5, 0, 3, 3, 9, 30]))
            note = rng.choice(["", "awaiting part", "=formula\nline", "caf\u00e9"])
            kind = rng.choice(["service", "repair"])
            cost = rng.choice([0, 3000, 12000])
            conn.execute(
                "INSERT INTO maintenance_orders(id, asset_id, kind, starts_at, ends_at, "
                "status, cost_cents, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (mid, asset, kind, ts(-48), ends, status, cost, note, CREATED))
            world["maintenance"].append({
                "id": mid, "asset_code": ASSET[asset][0], "asset_name": ASSET[asset][1],
                "depot_code": ASSET[asset][2], "kind": kind, "starts_at": ts(-48),
                "ends_at": ends, "cost_cents": cost, "note": note, "_status": status})
        for did in range(1, 13):
            rental = rng.choice(world["rentals"])
            status = ["scheduled", "en_route"][did - 1] if did <= 2 else rng.choice(
                ["scheduled", "en_route", "done", "failed", "cancelled"])
            scheduled = (ts(rng.choice([-30, -1, 0, 0, 2, 7, 40]))
                         if did > 2 else ts([-1, 2][did - 1]))
            kind = rng.choice(["delivery", "collection"])
            address = rng.choice(["1 Yard Road", "=2+2", "line\nbreak", ""])
            fee = rng.choice([0, 2500, 9999])
            conn.execute(
                "INSERT INTO deliveries(id, rental_id, kind, address, scheduled_at, status, "
                "fee_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (did, rental["id"], kind, address, scheduled, status, fee, CREATED))
            world["deliveries"].append({
                "id": did, "rental_id": rental["id"], "kind": kind, "address": address,
                "scheduled_at": scheduled, "status": status, "fee_cents": fee,
                "customer_code": rental["customer_code"]})
        for nid in range(1, 11):
            customer = rng.choice([1, 2, 3])
            created = ts(rng.choice([-50, -4, -4, 0, 6]))
            read_at = None if nid <= 3 or rng.random() < 0.6 else ts(-1)
            message = rng.choice(["hello", "=SUM(A1:A2)", "multi\nline", ""])
            conn.execute(
                "INSERT INTO notifications(id, customer_id, kind, message, created_at, "
                "read_at) VALUES (?, ?, 'waitlist_promoted', ?, ?, ?)",
                (nid, customer, message, created, read_at))
            world["notifications"].append({
                "id": nid, "customer_code": CUST[customer][0], "kind": "waitlist_promoted",
                "message": message, "created_at": created, "_read_at": read_at})
        for cid in range(1, 13):
            rental = rng.choice(world["rentals"])
            asset = rng.choice([1, 2, 3, 4])
            status = OPEN_CLAIMS[cid - 1] if cid <= 3 else rng.choice(
                ["open", "assessed", "approved", "settled", "rejected"])
            claimed = rng.choice([0, 5000, 10000, 777777])
            assessed = rng.choice([None, 0, 4000, claimed])
            created = ts(rng.choice([-90, -26, -26, -3, 0]))
            conn.execute(
                "INSERT INTO claims(id, rental_id, asset_id, status, claimed_cents, "
                "assessed_cents, insurer, created_at) VALUES (?, ?, ?, ?, ?, ?, 'Acme', ?)",
                (cid, rental["id"], asset, status, claimed, assessed, created))
            world["claims"].append({
                "id": cid, "rental_id": rental["id"], "asset_code": ASSET[asset][0],
                "status": status, "claimed_cents": claimed, "assessed_cents": assessed,
                "insurer": "Acme", "created_at": created})
    return world

def add_rental(store: Store, rid: int, customer: int, assets: list[int], due: str,
               *, status: str = "out", deposit: int = 0) -> None:
    with store.transaction() as conn:
        conn.execute("INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
                     "quoted_cents, created_at) VALUES (?, ?, ?, ?, 'fulfilled', 0, ?)",
                     (rid, customer, ts(-240), due, CREATED))
        for asset in assets:
            conn.execute("INSERT INTO reservation_lines(reservation_id, asset_id, "
                         "daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 0)",
                         (rid, asset))
        conn.execute("INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, "
                     "returned_at, status, deposit_held_cents, created_at) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (rid, rid, ts(-120), due, ts(-1) if status == "returned" else None,
                      status, deposit, CREATED))

def test_seeded_world_exact_model(store: Store) -> None:
    world = seed_world(store)
    before = audit_count(store)
    rng = random.Random(99)  # noqa: S311 - seeded test data
    instants = [BASE + timedelta(hours=h) for h in (-100, -72, -25, -1, 0, 1, 11, 12, 13, 36, 100)]
    instants += [datetime(2026, 2, 4, tzinfo=UTC), datetime(2026, 2, 5, tzinfo=UTC),
                 datetime(2026, 2, 5, tzinfo=UTC) - timedelta(seconds=1)]
    instants += [BASE + timedelta(seconds=rng.randint(-5 * 86400, 5 * 86400))
                 for _ in range(40)]
    for as_of in instants:
        assert shift_handover.handover_report(store, as_of) == expected(world, as_of)
    # as_of=None classifies against the real clock, consistently.
    live = shift_handover.handover_report(store)
    parsed = datetime.strptime(live["as_of"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    assert live == expected(world, parsed)
    at_base = expected(world, BASE)
    assert at_base["summary"]["overdue_rentals"] >= 1
    assert at_base["summary"]["due_today"] >= 2
    assert at_base["summary"]["maintenance_in_progress"] >= 3
    assert at_base["summary"]["pending_deliveries"] >= 2
    assert at_base["summary"]["overdue_deliveries"] >= 1
    assert at_base["summary"]["unread_notifications"] >= 3
    assert at_base["summary"]["open_claims"] >= 3
    # Returned rentals, finished work and settled claims never appear.
    out_ids = set(at_base["out_rentals"]["ids"])
    assert out_ids == {r["id"] for r in world["rentals"] if r["_status"] == "out"}
    assert audit_count(store) == before

def test_classification_boundaries_and_spellings(store: Store) -> None:
    seed_fleet(store)
    dues = [ts(-12, -1), ts(0, -1), ts(0), ts(11, 3599), ts(12), ts(36)]
    for rid, due in enumerate(dues, start=1):
        add_rental(store, rid, 1, [1], due, deposit=rid * 100)
    with store.transaction() as conn:
        for did, scheduled in enumerate([ts(0, -1), ts(0), ts(0, 1)], start=1):
            conn.execute("INSERT INTO deliveries(id, rental_id, kind, address, scheduled_at, "
                         "status, fee_cents, created_at) VALUES (?, 1, 'collection', 'Yard', "
                         "?, 'scheduled', 0, ?)", (did, scheduled, CREATED))
    report = shift_handover.handover_report(store, BASE)
    assert report["out_rentals"]["ids"] == [1, 2, 3, 4, 5, 6]
    # Due before as_of is overdue (even earlier today); due exactly at
    # as_of and up to the last second of the UTC day is due today; due
    # exactly at day end belongs to tomorrow. The two are disjoint.
    assert report["overdue_rentals"]["ids"] == [1, 2]
    assert report["due_today"]["ids"] == [3, 4]
    assert not set(report["overdue_rentals"]["ids"]) & set(report["due_today"]["ids"])
    assert report["day_ends_at"] == "2026-02-05T00:00:00Z"
    assert [d["overdue"] for d in report["pending_deliveries"]["items"]] == [True, False, False]
    assert report["summary"]["deposits_held_cents"] == 2100
    # Midnight: the whole day ahead is due today, nothing is overdue yet.
    midnight = shift_handover.handover_report(store, datetime(2026, 2, 4, tzinfo=UTC))
    assert midnight["overdue_rentals"]["ids"] == [1]
    assert midnight["due_today"]["ids"] == [2, 3, 4]
    # One second before day end the last rental is due today, not overdue.
    late = shift_handover.handover_report(
        store, datetime(2026, 2, 5, tzinfo=UTC) - timedelta(seconds=1))
    assert late["overdue_rentals"]["ids"] == [1, 2, 3]
    assert late["due_today"]["ids"] == [4]
    # as_of reclassifies the live state; it does not reconstruct history:
    # a past instant still lists today's rentals, none of them overdue.
    past = shift_handover.handover_report(store, BASE - timedelta(days=30))
    assert past["out_rentals"]["ids"] == [1, 2, 3, 4, 5, 6]
    assert past["overdue_rentals"]["ids"] == [] and past["due_today"]["ids"] == []
    future = shift_handover.handover_report(store, BASE + timedelta(days=30))
    assert future["overdue_rentals"]["ids"] == [1, 2, 3, 4, 5, 6]
    assert future["due_today"]["ids"] == []
    # Every spelling of the same instant gives the identical report.
    plus_two = timezone(timedelta(hours=2))
    for spelling in (BASE, "2026-02-04T12:00:00Z", "2026-02-04T12:00:00z",
                     "2026-02-04T14:00:00+02:00", " 2026-02-04T07:00:00-05:00 ",
                     datetime(2026, 2, 4, 14, 0, tzinfo=plus_two)):
        assert shift_handover.handover_report(store, spelling) == report

def test_validation_precedence_and_boundaries(store: Store) -> None:
    world = seed_world(store)
    before = audit_count(store)
    snapshot = shift_handover.handover_report(store, BASE)
    bad_as_of: list[Any] = [
        datetime(2026, 2, 4, 12, 0), datetime(2026, 2, 4, 12, tzinfo=OffsetlessTz()),
        BASE + timedelta(microseconds=1), "not-a-time", "", "2026-02-04",
        "2026-02-04T12:00:00", "2026-13-04T12:00:00Z", 20260204, 12.5, True, b"2026",
        # Fractional text is refused, never truncated to a whole second.
        "2026-02-04T12:00:00.500Z",
        # Broken/wide tzinfo refuse typed instead of crashing raw.
        datetime(2026, 2, 4, 12, tzinfo=BrokenTz()),
        datetime(2026, 2, 4, 12, tzinfo=WideTz()),
        # The last representable day has no representable day end.
        datetime(9999, 12, 31, 12, tzinfo=UTC), "9999-12-31T12:00:00Z"]
    for bad in bad_as_of:
        with raises_code(ValidationError, "bad_time"):
            shift_handover.handover_report(store, bad)
        with raises_code(ValidationError, "bad_time"):
            shift_handover.record_handover(store, "ada", bad)
    # Record precedence: actor, then note, then as_of.
    cases = [(("  ", 123, "junk"), "blank"), ((123, "", "junk"), "blank"),
             (("a" * 121, "", "junk"), "too_long"), (("ada", 123, "junk"), "bad_text"),
             (("ada", None, "junk"), "bad_text"),
             (("ada", "x" * 501, "junk"), "too_long"), (("ada", "", "junk"), "bad_time")]
    for (actor, note, as_of), code in cases:
        with raises_code(ValidationError, code):
            shift_handover.record_handover(store, actor, as_of, note=note)
    assert audit_count(store) == before
    assert shift_handover.handover_report(store, BASE) == snapshot == expected(world, BASE)
    # Exact boundaries admitted, padding stripped before storage.
    result = shift_handover.record_handover(
        store, " " + "a" * 120 + " ", BASE, note=" " + "n" * 500 + " ")
    assert result["actor"] == "a" * 120 and result["note"] == "n" * 500
    blank_note = shift_handover.record_handover(store, "ada", BASE, note="   ")
    assert blank_note["note"] == ""
    row = store.fetch_one("SELECT detail FROM audit_log WHERE id = ?",
                          (blank_note["audit_id"],))
    assert row is not None and "; note:" not in row["detail"]

def test_record_model_and_frozen_snapshot(store: Store) -> None:
    world = seed_world(store)
    before = audit_count(store)
    report = expected(world, BASE)
    result = shift_handover.record_handover(store, " ada ", BASE, note=" keys in office ")
    assert result == {**report, "recorded": True, "audit_id": before + 1,
                      "actor": "ada", "note": "keys in office"}
    row = store.fetch_one("SELECT * FROM audit_log WHERE id = ?", (result["audit_id"],))
    assert row is not None
    assert (row["actor"], row["action"], row["entity"], row["entity_id"]) == (
        "ada", "shift_handover.record", "shift_handover", None)
    assert row["detail"] == detail_of(report, "keys in office")
    # Recording with overdue work waiting is allowed: it is the point.
    assert report["summary"]["overdue_rentals"] >= 1
    # A second record at another instant carries its own exact snapshot.
    later = BASE + timedelta(hours=30)
    second = shift_handover.record_handover(store, "bob", later)
    assert second["audit_id"] == before + 2
    assert second == {**expected(world, later), "recorded": True,
                      "audit_id": before + 2, "actor": "bob", "note": ""}
    row2 = store.fetch_one("SELECT detail FROM audit_log WHERE id = ?", (before + 2,))
    assert row2 is not None and row2["detail"] == detail_of(expected(world, later))
    # The recorded snapshot is frozen: live state moves on, audit does not.
    with store.transaction() as conn:
        conn.execute("UPDATE rentals SET status = 'returned', returned_at = ? WHERE id = 1",
                     (ts(1),))
        conn.execute("UPDATE notifications SET read_at = ? WHERE read_at IS NULL", (ts(1),))
    row_again = store.fetch_one("SELECT detail FROM audit_log WHERE id = ?",
                                (result["audit_id"],))
    assert row_again is not None and row_again["detail"] == row["detail"]
    moved = shift_handover.handover_report(store, BASE)
    assert 1 not in moved["out_rentals"]["ids"]
    assert moved["summary"]["unread_notifications"] == 0
    assert audit_count(store) == before + 2

def test_current_register_attribution(store: Store) -> None:
    seed_fleet(store)
    add_rental(store, 1, 3, [3, 1], ts(-1), deposit=700)  # blocked customer, two assets
    add_rental(store, 2, 1, [], ts(3))  # line-less rental
    with store.transaction() as conn:
        conn.execute("INSERT INTO maintenance_orders(id, asset_id, kind, starts_at, ends_at, "
                     "status, cost_cents, note, created_at) VALUES (1, 3, 'repair', ?, ?, "
                     "'in_progress', 900, '', ?)", (ts(-5), ts(5), CREATED))
        conn.execute("INSERT INTO deliveries(id, rental_id, kind, address, scheduled_at, "
                     "status, fee_cents, created_at) VALUES (1, 1, 'collection', 'Yard', ?, "
                     "'en_route', 100, ?)", (ts(-2), CREATED))
        conn.execute("INSERT INTO notifications(id, customer_id, kind, message, created_at, "
                     "read_at) VALUES (1, 3, 'waitlist_promoted', 'hi', ?, NULL)",
                     (ts(-3),))
        conn.execute("INSERT INTO claims(id, rental_id, asset_id, status, claimed_cents, "
                     "assessed_cents, insurer, created_at) VALUES (1, 1, 3, 'assessed', "
                     "4000, NULL, 'Acme', ?)", (ts(-4),))
    first = shift_handover.handover_report(store, BASE)
    assert first["out_rentals"]["items"][0]["asset_codes"] == ["DRILL-1", "GEN-1"]
    assert first["out_rentals"]["items"][1]["asset_codes"] == []
    assert first["maintenance_in_progress"]["items"][0]["depot_code"] == "SOUTH"
    # Renames, a re-home and a cancelled reservation are reflected at
    # once; the out rental itself is the live truth either way.
    with store.transaction() as conn:
        conn.execute("UPDATE customers SET name = '=cmd\nBlocked' WHERE id = 3")
        conn.execute("UPDATE assets SET name = 'Drill X', depot_id = 1 WHERE id = 3")
        conn.execute("UPDATE depots SET code = 'NORTH-X' WHERE id = 1")
        conn.execute("UPDATE reservations SET status = 'cancelled' WHERE id = 1")
    moved = shift_handover.handover_report(store, BASE)
    assert moved["out_rentals"]["items"][0]["customer_name"] == "=cmd\nBlocked"
    assert moved["maintenance_in_progress"]["items"][0]["asset_name"] == "Drill X"
    assert moved["maintenance_in_progress"]["items"][0]["depot_code"] == "NORTH-X"
    assert moved["pending_deliveries"]["items"][0]["customer_code"] == "CUST-BAD"
    assert moved["open_claims"]["items"][0]["assessed_cents"] is None
    assert moved["summary"]["open_claims_assessed_cents"] == 0
    # Finishing each kind of work removes exactly that section entry.
    with store.transaction() as conn:
        conn.execute("UPDATE rentals SET status = 'returned', returned_at = ? WHERE id = 1",
                     (ts(0),))
        conn.execute("UPDATE maintenance_orders SET status = 'done' WHERE id = 1")
        conn.execute("UPDATE deliveries SET status = 'done' WHERE id = 1")
        conn.execute("UPDATE notifications SET read_at = ? WHERE id = 1", (ts(0),))
        conn.execute("UPDATE claims SET status = 'settled' WHERE id = 1")
    cleared = shift_handover.handover_report(store, BASE)
    assert cleared["out_rentals"]["ids"] == [2]
    for name in ("maintenance_in_progress", "pending_deliveries",
                 "unread_notifications", "open_claims"):
        assert cleared[name] == {"count": 0, "ids": [], "items": []}
    assert cleared["summary"]["deposits_held_cents"] == 0

def test_cli_handover_law(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    opened = Store.open(db)
    seed_fleet(opened)
    add_rental(opened, 1, 1, [1], ts(-2), deposit=5000)  # overdue at BASE
    add_rental(opened, 2, 2, [2], ts(30))
    with opened.transaction() as conn:
        conn.execute("INSERT INTO deliveries(id, rental_id, kind, address, scheduled_at, "
                     "status, fee_cents, created_at) VALUES (1, 1, 'collection', 'Yard', ?, "
                     "'scheduled', 0, ?)", (ts(-1), CREATED))
        conn.execute("INSERT INTO notifications(id, customer_id, kind, message, created_at, "
                     "read_at) VALUES (1, 1, 'waitlist_promoted', 'hi', ?, NULL)", (ts(-3),))
    opened.close()
    code, shown = run_cli_json(db, capsys, "handover", "show", "--at", stamp(BASE))
    assert code == 1  # overdue rental and delivery waiting
    assert shown["as_of"] == stamp(BASE) and shown["overdue_rentals"]["ids"] == [1]
    assert shown["summary"]["overdue_deliveries"] == 1
    assert shown["summary"]["unread_notifications"] == 1
    assert "recorded" not in shown
    code, recorded = run_cli_json(db, capsys, "handover", "record", "--at", stamp(BASE),
                                  "--note", "keys in office")
    assert code == 1 and recorded["recorded"] is True and recorded["actor"] == "tester"
    assert recorded["note"] == "keys in office" and recorded["audit_id"] >= 1
    reopened = Store.open(db)
    row = reopened.fetch_one("SELECT actor, detail FROM audit_log WHERE id = ?",
                             (recorded["audit_id"],))
    assert row is not None and row["actor"] == "tester"
    assert row["detail"].endswith("; note: keys in office")
    assert "overdue 1 (1)" in row["detail"]
    reopened.close()
    # Before anything was due the same live state exits clean.
    code, early = run_cli_json(db, capsys, "handover", "show", "--at", ts(-100))
    assert code == 0 and early["summary"]["overdue_rentals"] == 0
    assert early["out_rentals"]["ids"] == [1, 2]
    # A malformed --at is refused by the argument parser itself, exit 2.
    for args in (("handover", "show", "--at", "not-a-time"),
                 ("handover", "record", "--at", "2026-02-04")):
        with pytest.raises(SystemExit) as raised:
            run_cli_json(db, capsys, *args)
        assert raised.value.code == 2
# fmt: on
