"""Property laws for the asset lifecycle timeline.

The timeline merges table rows, audit rows and marker registers into
one chronological story; this suite builds a seeded life with ties at
shared instants and compares the whole result dict against a
first-principles model across random kind/window/limit combinations,
then pins ordering, validation precedence, the marker matrix, current
-register reflection and the CLI surface.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
# fmt: off
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import (
    BrokenTz,
    OffsetlessTz,
    WideTz,
    audit_count,
    raises_code,
    run_cli_json,
    seed_fleet,
)
from kitward import asset_lifecycle as life
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
BASE = datetime(2026, 1, 1, tzinfo=UTC)
KINDS = list(life.EVENT_KINDS)
RANK = {kind: rank for rank, kind in enumerate(KINDS)}
TITLES = {"registered": "Registered", "status_change": "Status changed",
          "meter_update": "Meter updated", "reservation": "Reservation",
          "rental_checkout": "Checked out", "rental_return": "Returned",
          "maintenance": "Maintenance", "inspection": "Inspection",
          "transfer": "Transfer", "document": "Document registered",
          "insurance": "Insurance policy recorded",
          "rate_change": "Daily rate changed",
          "warranty_claim_opened": "Warranty claim opened",
          "warranty_claim_resolved": "Warranty claim resolved",
          "fuel_purchase": "Fuel purchased",
          "disposal_proposed": "Disposal proposed",
          "disposal_approved": "Disposal approved",
          "disposal_rejected": "Disposal rejected",
          "disposal_completed": "Disposal completed"}
MARKERS = [("asset_document.registered", "document", None),
           ("insurance.policy_recorded", "insurance", None),
           ("asset.rate_change", "rate_change", "changed_at"),
           ("warranty_claim.opened", "warranty_claim_opened", "opened_at"),
           ("warranty_claim.resolved", "warranty_claim_resolved", "resolved_at"),
           ("fuel.purchase", "fuel_purchase", "bought_at"),
           ("asset_disposal.proposed", "disposal_proposed", "proposed_at"),
           ("asset_disposal.approved", "disposal_approved", "approved_at"),
           ("asset_disposal.rejected", "disposal_rejected", "rejected_at"),
           ("asset_disposal.completed", "disposal_completed", "completed_at")]


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def event(at, kind, source, source_id, detail):
    return {"at": at, "kind": kind, "source": source, "source_id": source_id,
            "title": TITLES[kind], "detail": detail}


def audit(store, action, detail, created_at, *, entity="asset", entity_id=1, actor="sam"):
    text = detail if isinstance(detail, str) else json.dumps(detail, sort_keys=True)
    cursor = store.connection.execute(
        "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)", (actor, action, entity, entity_id, text, created_at))
    return int(cursor.lastrowid or 0)


def expected(events, unreadable, *, kinds=None, start=None, end=None, limit=None):
    wanted = None if kinds is None else list(dict.fromkeys(kinds))
    matched = [e for e in events if wanted is None or e["kind"] in wanted]
    if start is not None:
        matched = [e for e in matched if e["at"] >= stamp(start)]
    if end is not None:
        matched = [e for e in matched if e["at"] < stamp(end)]
    matched = sorted(matched, key=lambda e: (e["at"], RANK[e["kind"]], e["source_id"]))
    counts = {k: 0 for k in KINDS if wanted is None or k in wanted}
    for e in matched:
        counts[e["kind"]] += 1
    shown = matched if limit is None else matched[:limit]
    return {"asset_code": "GEN-1", "asset_name": "Generator 5kW", "depot_code": "NORTH",
            "status": "available", "registered_at": stamp(BASE),
            "window": {"starts_at": stamp(start) if start else None,
                       "ends_at": stamp(end) if end else None},
            "events": shown, "event_count": len(shown), "total_events": len(matched),
            "truncated": len(shown) < len(matched), "counts_by_kind": counts,
            "first_event_at": shown[0]["at"] if shown else None,
            "last_event_at": shown[-1]["at"] if shown else None,
            "unreadable_records": unreadable}


def build_world(store: Store):
    """GEN-1's seeded life; returns (model events, unreadable count)."""
    seed_fleet(store)
    rng = random.Random(20260127)
    conn = store.connection
    pool = [BASE + timedelta(days=d, hours=h) for d, h in
            [(0, 0), (3, 9), (3, 9), (9, 8), (15, 10), (20, 7), (31, 9), (45, 9)]]
    events = [event(stamp(BASE), "registered", "table", 1,
                    {"asset_code": "GEN-1", "name": "Generator 5kW", "serial": "",
                     "depot_code": "NORTH", "daily_rate_cents": 10000,
                     "deposit_cents": 50000, "replacement_cents": 900000})]
    customers = {1: "CUST-1", 2: "CUST-2", 3: "CUST-BAD"}
    for i in range(7):
        start = rng.choice(pool[1:])
        end = start + timedelta(days=rng.randint(1, 5))
        customer = rng.choice([1, 2, 3])
        status = rng.choice(
            ["draft", "confirmed", "fulfilled", "cancelled"])
        quoted, rate, deposit = rng.randint(0, 90000), rng.randint(0, 20000), rng.randint(0, 60000)
        lines = [(1, rate, deposit)] + ([(2, 15000, 70000)] if i % 3 == 0 else [])
        cursor = conn.execute(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, "
            "deposit_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (customer, stamp(start), stamp(end), status, quoted, deposit, stamp(BASE)))
        rid = int(cursor.lastrowid or 0)
        for asset_id, line_rate, line_deposit in lines:
            conn.execute("INSERT INTO reservation_lines(reservation_id, asset_id, "
                         "daily_rate_cents, deposit_cents) VALUES (?, ?, ?, ?)",
                         (rid, asset_id, line_rate, line_deposit))
        events.append(event(stamp(start), "reservation", "table", rid,
                            {"reservation_id": rid, "customer_code": customers[customer],
                             "status": status, "starts_at": stamp(start), "ends_at": stamp(end),
                             "quoted_cents": quoted, "daily_rate_cents": rate,
                             "deposit_cents": deposit}))
        if i % 4 != 3:  # most reservations also produced a rental
            returned = end + timedelta(hours=rng.choice([-2, 0, 3])) if i % 2 == 0 else None
            held = rng.randint(0, 60000)
            cursor = conn.execute(
                "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
                "status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (rid, stamp(start), stamp(end),
                 stamp(returned) if returned else None,
                 "returned" if returned else "out", held, stamp(start)))
            rental_id = int(cursor.lastrowid or 0)
            detail = {"rental_id": rental_id, "reservation_id": rid,
                      "customer_code": customers[customer],
                      "status": "returned" if returned else "out",
                      "checked_out_at": stamp(start), "due_at": stamp(end),
                      "returned_at": stamp(returned) if returned else None,
                      "deposit_held_cents": held}
            events.append(event(stamp(start), "rental_checkout", "table", rental_id, detail))
            if returned:
                events.append(event(stamp(returned), "rental_return", "table", rental_id, detail))
    for i in range(4):
        start = rng.choice(pool[1:])
        end = start + timedelta(hours=rng.randint(1, 30))
        kind = rng.choice(["service", "repair", "inspection"])
        status = rng.choice(["scheduled", "in_progress", "done", "cancelled"])
        cost = rng.randint(0, 50000)
        meter, note = rng.choice([None, 0, 120, 9999]), f"job {i}\n=formula"
        cursor = conn.execute(
            "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
            "cost_cents, meter_at_service, note, created_at) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)",
            (kind, stamp(start), stamp(end), status, cost, meter, note, stamp(BASE)))
        mid = int(cursor.lastrowid or 0)
        events.append(event(stamp(start), "maintenance", "table", mid,
                            {"maintenance_id": mid, "kind": kind, "status": status,
                             "starts_at": stamp(start), "ends_at": stamp(end),
                             "cost_cents": cost, "meter_at_service": meter, "note": note}))
    for _i in range(3):
        at = rng.choice(pool[1:])
        result = rng.choice(["pass", "fail"])
        damage, note = rng.randint(0, 30000), rng.choice(["", "bent guard", "ok ✓"])
        cursor = conn.execute(
            "INSERT INTO inspections(asset_id, rental_id, result, damage_cents, note, created_at) "
            "VALUES (1, NULL, ?, ?, ?, ?)", (result, damage, note, stamp(at)))
        iid = int(cursor.lastrowid or 0)
        events.append(event(stamp(at), "inspection", "table", iid,
                            {"inspection_id": iid, "rental_id": None, "result": result,
                             "damage_cents": damage, "note": note}))
    for i, (frm, to) in enumerate([(1, 2), (2, 1), (1, 2)]):
        start = rng.choice(pool[1:])
        end = start + timedelta(hours=8)
        status = rng.choice(["planned", "in_transit", "received", "cancelled"])
        cursor = conn.execute(
            "INSERT INTO transfers(asset_id, from_depot_id, to_depot_id, starts_at, ends_at, "
            "status, note, created_at) VALUES (1, ?, ?, ?, ?, ?, ?, ?)",
            (frm, to, stamp(start), stamp(end), status, f"move {i}", stamp(BASE)))
        tid = int(cursor.lastrowid or 0)
        events.append(event(stamp(start), "transfer", "table", tid,
                            {"transfer_id": tid, "status": status,
                             "from_depot_code": "NORTH" if frm == 1 else "SOUTH",
                             "to_depot_code": "SOUTH" if to == 2 else "NORTH",
                             "starts_at": stamp(start), "ends_at": stamp(end),
                             "note": f"move {i}"}))
    for action, kind in [("asset.status", "status_change"), ("asset.meter", "meter_update")]:
        for i in range(2):
            at = rng.choice(pool[1:])
            text = f"GEN-1: move {kind} {i} ✓"
            aid = audit(store, action, text, stamp(at), actor=f"op{i}")
            events.append(event(stamp(at), kind, "audit", aid, {"actor": f"op{i}", "text": text}))
    unreadable = 0
    for action, kind, field in MARKERS:
        for i in range(2):
            at = rng.choice(pool[1:])
            recorded = at + timedelta(minutes=rng.randint(0, 90))
            detail: dict = {"seq": i, "amount_cents": rng.randint(0, 99999), "note": f"{kind} {i}"}
            if field:
                # Offset spelling of the same instant must normalise to UTC.
                detail[field] = (at + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S+02:00")
            aid = audit(store, action, detail, stamp(recorded), actor="pat")
            events.append(event(stamp(at if field else recorded), kind, "marker", aid,
                                {**detail, "recorded_by": "pat", "recorded_at": stamp(recorded)}))
    for action, detail in [("asset_document.registered", "not json"),
                           ("fuel.purchase", {"bought_at": "not-a-time"}),
                           ("asset.rate_change", {"changed_at": 42}),
                           ("warranty_claim.opened", ["a", "list"])]:
        audit(store, action, detail, stamp(pool[2]))
        unreadable += 1
    # Noise that must never appear: other asset, other entity, other action.
    audit(store, "asset.status", "GEN-2 move", stamp(pool[1]), entity_id=2)
    audit(store, "asset.status", "customer move", stamp(pool[1]), entity="customer")
    audit(store, "asset.photo_registered", {"kind": "checkout"}, stamp(pool[1]))
    conn.execute("INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
                 "created_at) VALUES (2, 'service', ?, ?, 'done', ?)",
                 (stamp(pool[1]), stamp(pool[3]), stamp(BASE)))
    return events, unreadable


def test_seeded_life_exact_model(store: Store) -> None:
    events, unreadable = build_world(store)
    before = audit_count(store)
    assert life.asset_timeline(store, "GEN-1") == expected(events, unreadable)
    rng = random.Random(99)
    for _ in range(120):
        kinds = rng.choice([None, rng.sample(KINDS, rng.randint(1, 6)),
                            [rng.choice(KINDS)] * 3, tuple(rng.sample(KINDS, 4))])
        start = rng.choice([None, BASE - timedelta(days=1)] +
                           [BASE + timedelta(days=d, hours=h)
                            for d, h in [(3, 9), (10, 0), (31, 9), (90, 0)]])
        end = rng.choice([None] + [BASE + timedelta(days=d, hours=h)
                                   for d, h in [(3, 9), (20, 7), (45, 9), (365, 0)]])
        if start and end and end <= start:
            continue
        limit = rng.choice([None, 1, 2, 5, 17, 10000])
        got = life.asset_timeline(store, " GEN-1 ", kinds=kinds, starts_at=start,
                                  ends_at=end, limit=limit)
        assert got == expected(events, unreadable, kinds=kinds, start=start, end=end, limit=limit)
    assert audit_count(store) == before  # reads write nothing
    quiet = life.asset_timeline(store, "GEN-2")
    # GEN-2 shares the multi-asset hires and has its own status/maintenance.
    assert quiet["events"][0]["kind"] == "registered"
    assert {"maintenance", "status_change", "reservation"} <= {
        e["kind"] for e in quiet["events"]}
    assert not {"document", "fuel_purchase", "transfer"} & {
        e["kind"] for e in quiet["events"]}
    assert quiet["unreadable_records"] == 0


def test_tie_ordering_and_unreadable_under_filters(store: Store) -> None:
    seed_fleet(store)
    at = "2026-02-02T09:00:00Z"
    # Insert in reverse rank order at one instant; output must follow rank.
    audit(store, "asset_disposal.completed", {"completed_at": at}, at)
    audit(store, "fuel.purchase", {"bought_at": at}, at)
    audit(store, "asset.meter", "100 -> 120", at)
    audit(store, "asset.status", "available -> maintenance", at)
    audit(store, "asset.status", "maintenance -> available", at)  # same kind: id order
    audit(store, "asset_document.registered", "garbage", at)
    timeline = life.asset_timeline(store, "GEN-1", starts_at=at)
    assert [(e["kind"], e["detail"].get("text")) for e in timeline["events"]] == [
        ("status_change", "available -> maintenance"),
        ("status_change", "maintenance -> available"),
        ("meter_update", "100 -> 120"), ("fuel_purchase", None),
        ("disposal_completed", None)]
    assert list(timeline["counts_by_kind"]) == KINDS  # canonical order, zeroes kept
    assert timeline["counts_by_kind"]["registered"] == 0  # before the window
    # Unreadable markers count even when kinds/window exclude their kind.
    narrowed = life.asset_timeline(store, "GEN-1", kinds=["meter_update"],
                                   starts_at="2027-01-01T00:00:00Z")
    assert narrowed["events"] == [] and narrowed["total_events"] == 0
    assert narrowed["counts_by_kind"] == {"meter_update": 0}
    assert narrowed["first_event_at"] is None and narrowed["last_event_at"] is None
    assert narrowed["unreadable_records"] == 1 and narrowed["truncated"] is False
    rows = life.timeline_rows(timeline)
    assert rows == [{"asset_code": "GEN-1", "at": e["at"], "kind": e["kind"],
                     "source": e["source"], "source_id": e["source_id"],
                     "title": e["title"]} for e in timeline["events"]]


def test_validation_precedence_and_boundaries(store: Store) -> None:
    seed_fleet(store)
    bad_window = {"starts_at": "2026-02-02T00:00:00Z", "ends_at": "2026-02-02T00:00:00Z"}
    cases = [
        ({"kinds": "maintenance", **bad_window}, "bad_kinds"),       # kinds first
        ({"kinds": [], "limit": 0}, "bad_kinds"),
        ({"kinds": {"maintenance"}, "limit": 0}, "bad_kinds"),       # set refused
        ({"kinds": (k for k in ["maintenance"])}, "bad_kinds"),      # generator refused
        ({"kinds": ["explosion"], **bad_window}, "bad_choice"),
        ({"kinds": [1]}, "bad_choice"), ({"kinds": [None]}, "bad_choice"),
        ({"kinds": [["maintenance"]]}, "bad_choice"),
        ({"kinds": ["x" * 5000]}, "bad_choice"),      # huge kind described, not echoed
        ({"kinds": [10**5000]}, "bad_choice"),        # absurd int never rendered
        ({**bad_window, "starts_at": "junk"}, "bad_time"),           # start before window
        ({"ends_at": "junk", "limit": 0}, "bad_time"),
        ({**bad_window, "limit": 0}, "bad_window"),                  # window before limit
        ({"starts_at": "2026-02-03T00:00:00Z", "ends_at": "2026-02-02T00:00:00Z"}, "bad_window"),
        ({"limit": 0}, "bad_int"), ({"limit": -1}, "bad_int"), ({"limit": True}, "bad_int"),
        ({"limit": 1.5}, "bad_int"), ({"limit": "3"}, "bad_int"),
        ({"limit": 10001}, "bad_int"), ({"limit": 10**5000}, "bad_int"),
        ({"starts_at": datetime(2026, 2, 2)}, "bad_time"),           # naive
        ({"starts_at": datetime(2026, 2, 2, tzinfo=OffsetlessTz())}, "bad_time"),
        ({"starts_at": datetime(2026, 2, 2, tzinfo=BrokenTz())}, "bad_time"),
        ({"starts_at": datetime(2026, 2, 2, tzinfo=WideTz())}, "bad_time"),
        ({"starts_at": "2026-02-02T00:00:00.500Z"}, "bad_time"),     # fractional text
        ({"starts_at": "x" * 5000}, "bad_time"), ({"starts_at": 42}, "bad_time"),
        ({"starts_at": ""}, "bad_time"), ({"ends_at": "2026-02-02"}, "bad_time"),
    ]
    for kwargs, code in cases:
        with raises_code(ValidationError, code) as caught:
            life.asset_timeline(store, "GEN-1", **kwargs)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 400  # bad_choice lists every kind
    # Every argument fault beats an unknown asset; asset shape beats existence.
    with raises_code(ValidationError, "bad_kinds"):
        life.asset_timeline(store, "NOPE-1", kinds=[])
    with raises_code(ValidationError, "bad_int"):
        life.asset_timeline(store, "NOPE-1", limit=0)
    with raises_code(ValidationError, "bad_code"):
        life.asset_timeline(store, "not a code!")
    with raises_code(NotFoundError, "asset_not_found"):
        life.asset_timeline(store, "gen-1")  # codes are case-sensitive
    # Exact boundaries admitted; duplicates collapse, counts stay canonical.
    assert life.asset_timeline(store, "GEN-1", limit=1)["event_count"] == 1
    assert life.asset_timeline(store, "GEN-1", limit=10000)["truncated"] is False
    dup = life.asset_timeline(store, "GEN-1", kinds=("transfer", "registered", "transfer"))
    assert list(dup["counts_by_kind"]) == ["registered", "transfer"]
    one_second = life.asset_timeline(store, "GEN-1", starts_at=stamp(BASE),
                                     ends_at=stamp(BASE + timedelta(seconds=1)))
    assert [e["kind"] for e in one_second["events"]] == ["registered"]


def test_marker_matrix(store: Store) -> None:
    seed_fleet(store)
    at = "2026-02-02T09:00:00Z"
    readable = [
        ("asset_document.registered", {"kind": "warranty", "title": "x" * 5000,
                                       "reference": " W-9 ", "expires_at": "garbage"}),
        ("insurance.policy_recorded", {"insurer": "Acme", "starts_at": "garbage",
                                       "recorded_by": "forged",
                                       "recorded_at": "1999-01-01T00:00:00Z"}),
        ("fuel.purchase", {"bought_at": "2026-02-02T11:00:00+02:00", "extra": [1, {"a": 2}]}),
        ("asset.rate_change", {"changed_at": at, "old_daily_rate_cents": 10**20}),
    ]
    for action, detail in readable:
        audit(store, action, detail, at, actor="real")
    unreadable = [
        ("asset_document.registered", "not json"), ("insurance.policy_recorded", "[1, 2]"),
        ("fuel.purchase", {"millilitres": 1}),                       # instant missing
        ("fuel.purchase", {"bought_at": None}), ("fuel.purchase", {"bought_at": 42}),
        ("fuel.purchase", {"bought_at": "2026-13-02T09:00:00Z"}),
        ("asset_disposal.approved", {"approved_at": ""}),
        ("warranty_claim.resolved", "42"), ("asset.rate_change", "null"),
    ]
    for action, detail in unreadable:
        audit(store, action, detail, at)
    timeline = life.asset_timeline(store, "GEN-1")
    assert timeline["unreadable_records"] == len(unreadable)
    by_kind = {e["kind"]: e for e in timeline["events"]}
    # Document/insurance sit at the recorded instant; windows are not re-judged.
    assert by_kind["document"]["at"] == at
    assert by_kind["document"]["detail"]["title"] == "x" * 5000  # verbatim beyond API limits
    assert by_kind["document"]["detail"]["reference"] == " W-9 "
    # The register's own recorded_by/at win over forged detail keys.
    assert by_kind["insurance"]["detail"]["recorded_by"] == "real"
    assert by_kind["insurance"]["detail"]["recorded_at"] == at
    assert by_kind["fuel_purchase"]["at"] == at  # offset normalised
    assert by_kind["fuel_purchase"]["detail"]["extra"] == [1, {"a": 2}]
    assert by_kind["rate_change"]["detail"]["old_daily_rate_cents"] == 10**20
    for foreign in [{"events": "nope"}, {"events": None}, [], "timeline", None]:
        with raises_code(ValidationError, "bad_timeline"):
            life.timeline_rows(foreign)  # type: ignore[arg-type]
    assert life.timeline_rows({"events": []}) == []


def test_current_register_reflection(store: Store) -> None:
    events, unreadable = build_world(store)
    before = life.asset_timeline(store, "GEN-1")
    assert before == expected(events, unreadable)
    conn = store.connection
    conn.execute("UPDATE assets SET code = 'GEN-9', name = 'Renamed ✓', depot_id = 2, "
                 "status = 'retired', daily_rate_cents = 1, serial = 'SN-9' WHERE id = 1")
    conn.execute("UPDATE customers SET code = 'CUST-9' WHERE id = 1")
    conn.execute("UPDATE depots SET code = 'EAST' WHERE id = 2")
    with raises_code(NotFoundError, "asset_not_found"):
        life.asset_timeline(store, "GEN-1")
    moved = life.asset_timeline(store, "GEN-9")
    assert (moved["asset_name"], moved["depot_code"], moved["status"]) == (
        "Renamed ✓", "EAST", "retired")
    registered = moved["events"][0]
    assert registered["kind"] == "registered"
    # The registered event reads the current register, not a snapshot.
    assert registered["detail"] == {"asset_code": "GEN-9", "name": "Renamed ✓",
                                    "serial": "SN-9", "depot_code": "EAST",
                                    "daily_rate_cents": 1, "deposit_cents": 50000,
                                    "replacement_cents": 900000}
    assert moved["total_events"] == before["total_events"]
    assert moved["unreadable_records"] == unreadable
    customers = {e["detail"]["customer_code"] for e in moved["events"]
                 if e["kind"] in ("reservation", "rental_checkout")}
    assert "CUST-9" in customers and "CUST-1" not in customers
    depots = {(e["detail"]["from_depot_code"], e["detail"]["to_depot_code"])
              for e in moved["events"] if e["kind"] == "transfer"}
    assert depots <= {("NORTH", "EAST"), ("EAST", "NORTH")} and depots


def test_cli_law(store: Store, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    events, unreadable = build_world(store)
    db = str(tmp_path / "kitward.db")
    code, doc = run_cli_json(db, capsys, "asset", "timeline", "GEN-1")
    assert code == 0 and doc == expected(events, unreadable)
    code, rows = run_cli_json(db, capsys, "asset", "timeline-rows", "GEN-1",
                              "--kind", "maintenance", "--kind", "transfer", "--limit", "2")
    assert code == 0 and len(rows) == 2
    assert {row["kind"] for row in rows} <= {"maintenance", "transfer"}
    code, windowed = run_cli_json(db, capsys, "asset", "timeline", "GEN-1",
                                  "--from", "2026-01-10T00:00:00Z",
                                  "--to", "2026-02-01T00:00:00Z")
    assert code == 0
    assert windowed == expected(events, unreadable, start=datetime(2026, 1, 10, tzinfo=UTC),
                                end=datetime(2026, 2, 1, tzinfo=UTC))
    for args, exit_code, error in [
            (("asset", "timeline", "NOPE-1"), 1, "asset_not_found"),
            (("asset", "timeline", "GEN-1", "--kind", "explosion"), 2, "bad_choice"),
            (("asset", "timeline", "GEN-1", "--limit", "0"), 2, "bad_int"),
            (("asset", "timeline", "GEN-1", "--from", "2026-02-02T00:00:00Z",
              "--to", "2026-02-02T00:00:00Z"), 2, "bad_window")]:
        code, doc = run_cli_json(db, capsys, *args)
        assert code == exit_code and doc["error"] == error, (args, doc)
