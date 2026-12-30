"""Property quote follow-up: exact log, conversion and chase models."""

from __future__ import annotations  # noqa: I001

import json
import random
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import pytest

from conftest import BrokenTz, OffsetlessTz, WideTz, at, audit_count, confirm_ok, raises_code
from conftest import run_cli_json, seed_cli, seed_fleet, set_asset_status, stamp
from kitward import bookings, quote_followup
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

# fmt: off
ACTOR = "tester"
STATUSES = ("open", "converted", "lost", "expired")
VE, NF, SE = ValidationError, NotFoundError, StateError

def base(qid: int, customer: str, assets: list[str], start: datetime, end: datetime,
         total: int, sent: datetime, note: str = "", actor: str = ACTOR) -> dict[str, Any]:
    return {"id": qid, "customer_code": customer, "asset_codes": sorted(assets),
            "starts_at": stamp(start), "ends_at": stamp(end), "total_cents": total,
            "sent_at": stamp(sent), "note": note, "sent_by": actor, "validity_hours": 48,
            "valid_until": stamp(sent + timedelta(hours=48)), "conversion": None,
            "lost_at": None, "lost_reason": None, "lost_by": None}
def send(store: Store, customer: str, assets: list[str], start: datetime, end: datetime,
         total: int, sent: datetime, note: str = "") -> dict[str, Any]:
    return quote_followup.record_quote_sent(store, ACTOR, customer, assets, (start, end),
                                            total, sent_at=sent, note=note, validity_hours=48)
def expected(quotes: list[dict[str, Any]], reservations: list[dict[str, Any]],
             as_of: datetime) -> list[dict[str, Any]]:
    ordered = sorted((dict(q) for q in quotes), key=lambda q: (q["sent_at"], q["id"]))
    used: set[int] = set()
    for quote in ordered:
        match = next((r for r in reservations if r["id"] not in used
                      and r["customer_code"] == quote["customer_code"]
                      and r["starts_at"] == quote["starts_at"] and r["ends_at"] == quote["ends_at"]
                      and r["asset_codes"] == quote["asset_codes"]), None)
        if match is not None:
            used.add(match["id"])
            quote["conversion"] = {"reservation_id": match["id"],
                "reservation_status": match["status"], "confirmed_at": match["confirmed_at"],
                "booked_cents": match["booked_cents"],
                "difference_cents": match["booked_cents"] - quote["total_cents"]}
        expiry = min(quote["valid_until"], quote["starts_at"])
        quote["status"] = ("converted" if quote["conversion"] else "lost" if quote["lost_at"]
                           else "expired" if stamp(as_of) >= expiry else "open")
    return ordered
def summary_of(entries: list[dict[str, Any]], as_of: datetime,
               customer: str | None = None, unreadable: int = 0) -> dict[str, Any]:
    chosen = [e for e in entries if customer is None or e["customer_code"] == customer]
    by_status = {status: {"count": 0, "total_cents": 0} for status in STATUSES}
    booked = 0
    for entry in chosen:
        by_status[entry["status"]]["count"] += 1
        by_status[entry["status"]]["total_cents"] += entry["total_cents"]
        booked += entry["conversion"]["booked_cents"] if entry["conversion"] else 0
    converted = by_status["converted"]
    rate = None if not chosen else float((Decimal(converted["count"] * 100)
        / Decimal(len(chosen))).quantize(Decimal("0.01"), ROUND_HALF_UP))
    return {"customer_code": customer, "as_of": stamp(as_of), "quote_count": len(chosen),
            "quoted_cents": sum(e["total_cents"] for e in chosen), "by_status": by_status,
            "converted_count": converted["count"], "booked_cents": booked,
            "difference_cents": booked - converted["total_cents"],
            "conversion_rate_percent": rate, "unreadable_records": unreadable}
def followup_of(entries: list[dict[str, Any]], as_of: datetime, due: int,
                customer: str | None = None, unreadable: int = 0) -> dict[str, Any]:
    due_entries = []
    for entry in entries:
        if entry["status"] != "open" or (customer and entry["customer_code"] != customer):
            continue
        sent = parse_stamp(entry["sent_at"])
        expiry_at = parse_stamp(min(entry["valid_until"], entry["starts_at"]))
        age = int((as_of - sent).total_seconds())
        if age < due * 3600:
            continue
        due_entries.append({**entry, "age_seconds": age,
                            "seconds_to_expiry": int((expiry_at - as_of).total_seconds())})
    due_entries.sort(key=lambda e: (e["seconds_to_expiry"], e["sent_at"], e["id"]))
    return {"quotes": due_entries, "count": len(due_entries), "due_after_hours": due,
            "total_cents": sum(e["total_cents"] for e in due_entries), "as_of": stamp(as_of),
            "unreadable_records": unreadable}
def parse_stamp(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
def confirmed_at(store: Store, reservation_id: int) -> str:
    row = store.fetch_one("SELECT MIN(created_at) AS at FROM audit_log WHERE entity = "
        "'reservation' AND entity_id = ? AND action = 'reservation.confirmed'", (reservation_id,))
    assert row is not None and row["at"]
    return str(row["at"])
def test_seeded_walk_exact_model(store: Store) -> None:
    seed_fleet(store)
    set_asset_status(store, "SAW-1", "retired")
    rng = random.Random(20260202)  # noqa: S311 - seeded test walk
    quotes: list[dict[str, Any]] = []
    reservations: list[dict[str, Any]] = []
    counts = dict.fromkeys(
        ("recorded", "booked", "conflict", "lost", "lost_refused", "cancelled", "fault"), 0)
    faults = [(VE, "blank", {"actor": " "}), (VE, "bad_code", {"customer": "bad code!"}),
        (NF, "not_found", {"customer": "NOPE"}),
        (VE, "duplicate_asset", {"assets": ["GEN-1", " GEN-1 "]}),
        (NF, "asset_not_found", {"assets": ["NOPE"]}),
        (SE, "asset_unavailable", {"assets": ["SAW-1"]}),
        (VE, "empty_selection", {"assets": []}), (VE, "bad_money", {"total": -5}),
        (VE, "bad_money", {"total": True}), (VE, "too_long", {"note": "x" * 501})]
    for _step in range(240):
        before = audit_count(store)
        roll = rng.random()
        if roll < 0.45 or not quotes:
            customer = rng.choice(["CUST-1", "CUST-2", "CUST-BAD"])
            assets = rng.sample(["GEN-1", "GEN-2", "DRILL-1"], rng.randint(1, 3))
            start = at(days=rng.randint(3, 20), hours=rng.choice([0, 6, 12]))
            end, sent = (start + timedelta(days=rng.randint(1, 3)),
                         at(days=rng.randint(-2, 2), hours=rng.randint(0, 23)))
            total, note = rng.randint(0, 90_000), rng.choice(["", " emailed ", "called"])
            got = send(store, customer, [f" {a} " for a in assets], start, end, total, sent, note)
            entry = base(got["id"], customer, assets, start, end, total, sent, note.strip())
            assert got == {k: v for k, v in entry.items()
                           if k not in ("conversion", "lost_at", "lost_reason", "lost_by")}
            quotes.append(entry)
            counts["recorded"] += 1
            assert audit_count(store) == before + 1
        elif roll < 0.65:
            quote = rng.choice([q for q in quotes if q["customer_code"] != "CUST-BAD"])
            draft = bookings.create_reservation(store, ACTOR, quote["customer_code"],
                parse_stamp(quote["starts_at"]), parse_stamp(quote["ends_at"]),
                asset_codes=quote["asset_codes"])
            created = audit_count(store)
            try:
                confirm_ok(store, ACTOR, draft["id"])
            except (StateError, ConflictError):
                counts["conflict"] += 1
                assert audit_count(store) == created
            else:
                reservations.append({"id": draft["id"],
                    "customer_code": quote["customer_code"], "starts_at": quote["starts_at"],
                    "ends_at": quote["ends_at"], "asset_codes": quote["asset_codes"],
                    "booked_cents": draft["quoted_cents"], "status": "confirmed",
                    "confirmed_at": confirmed_at(store, draft["id"])})
                counts["booked"] += 1
                assert audit_count(store) == created + 1
        elif roll < 0.80:
            quote = rng.choice(quotes)
            state = {e["id"]: e for e in expected(quotes, reservations, at(days=4))}
            lost_at = parse_stamp(quote["sent_at"]) + timedelta(hours=2)
            if state[quote["id"]]["conversion"]:
                with raises_code(StateError, "quote_converted"):
                    quote_followup.mark_quote_lost(store, ACTOR, quote["id"], "no", at=lost_at)
                counts["lost_refused"] += 1
                assert audit_count(store) == before
            elif quote["lost_at"]:
                with raises_code(StateError, "quote_already_lost"):
                    quote_followup.mark_quote_lost(store, ACTOR, quote["id"], "no", at=lost_at)
                counts["lost_refused"] += 1
                assert audit_count(store) == before
            else:
                got = quote_followup.mark_quote_lost(store, ACTOR, quote["id"],
                                                     " no budget ", at=lost_at)
                quote.update(lost_at=stamp(lost_at), lost_reason="no budget", lost_by=ACTOR)
                want = {e["id"]: e for e in expected(quotes, reservations, lost_at)}
                assert got == want[quote["id"]]
                counts["lost"] += 1
                assert audit_count(store) == before + 1
        elif roll < 0.90 and any(r["status"] == "confirmed" for r in reservations):
            reservation = rng.choice([r for r in reservations if r["status"] == "confirmed"])
            bookings.cancel_reservation(store, ACTOR, reservation["id"])
            reservation["status"] = "cancelled"
            counts["cancelled"] += 1
            assert audit_count(store) == before + 1
        else:
            error, code, override = rng.choice(faults)
            kwargs: dict[str, Any] = {"actor": ACTOR, "customer": "CUST-1",
                                      "assets": ["GEN-1"], "total": 1000, "note": ""}
            kwargs.update(override)
            with raises_code(error, code):
                quote_followup.record_quote_sent(store, kwargs["actor"], kwargs["customer"],
                    kwargs["assets"], (at(days=7), at(days=9)), kwargs["total"],
                    sent_at=at(), note=kwargs["note"])
            counts["fault"] += 1
            assert audit_count(store) == before
        entries = expected(quotes, reservations, at(days=4))
        assert quote_followup.list_quotes(store, as_of=at(days=4)) == {
            "quotes": entries, "count": len(entries), "unreadable_records": 0}
        assert quote_followup.conversion_summary(store, as_of=at(days=4)) == summary_of(
            entries, at(days=4))
    final = expected(quotes, reservations, at(days=4))
    assert counts["recorded"] >= 70 and counts["booked"] >= 3
    assert counts["lost"] >= 5 and counts["fault"] >= 10
    assert sum(e["status"] == "converted" for e in final) >= 3
    assert sum(e["status"] == "expired" for e in final) >= 3
def rich_world(store: Store) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    seed_fleet(store)
    quotes, reservations = [], []
    specs = [("CUST-1", ["GEN-1"], at(days=7), at(days=9), 19_000, at()),
        ("CUST-1", ["GEN-2"], at(days=7), at(days=9), 30_000, at()),
        ("CUST-2", ["DRILL-1"], at(days=3), at(days=5), 8_000, at()),
        ("CUST-2", ["SAW-1"], at(days=10), at(days=12), 5_000, at(days=2, hours=12)),
        ("CUST-1", ["GEN-1", "DRILL-1"], at(days=2), at(days=4), 28_000, at(hours=6)),
        ("CUST-2", ["GEN-2"], at(days=2), at(days=3), 15_000, at(days=1))]
    for customer, assets, start, end, total, sent in specs:
        got = send(store, customer, assets, start, end, total, sent)
        quotes.append(base(got["id"], customer, assets, start, end, total, sent))
    draft = bookings.create_reservation(store, ACTOR, "CUST-1", at(days=7), at(days=9),
                                        asset_codes=["GEN-1"])
    confirm_ok(store, ACTOR, draft["id"])
    reservations.append({"id": draft["id"], "customer_code": "CUST-1",
        "starts_at": stamp(at(days=7)), "ends_at": stamp(at(days=9)),
        "asset_codes": ["GEN-1"], "booked_cents": draft["quoted_cents"],
        "status": "confirmed", "confirmed_at": confirmed_at(store, draft["id"])})
    quote_followup.mark_quote_lost(store, ACTOR, quotes[1]["id"], "no budget", at=at(days=1))
    quotes[1].update(lost_at=stamp(at(days=1)), lost_reason="no budget", lost_by=ACTOR)
    return quotes, reservations
def test_list_followup_summary_models(store: Store) -> None:
    quotes, reservations = rich_world(store)
    before = audit_count(store)
    for as_of in (at(), at(days=1), at(days=1, hours=12), at(days=2), at(days=3), at(days=9)):
        entries = expected(quotes, reservations, as_of)
        assert quote_followup.list_quotes(store, as_of=as_of)["quotes"] == entries
        for customer in (None, "CUST-1", "CUST-2", "CUST-BAD"):
            assert quote_followup.conversion_summary(store, customer_code=customer,
                as_of=as_of) == summary_of(entries, as_of, customer)
            for status in STATUSES:
                chosen = [e for e in entries if e["status"] == status
                          and (customer is None or e["customer_code"] == customer)]
                assert quote_followup.list_quotes(store, customer, status=status,
                    as_of=as_of) == {"quotes": chosen, "count": len(chosen),
                                     "unreadable_records": 0}
        for due in (0, 1, 24, 48, 720):
            assert quote_followup.followup_list(store, as_of=as_of,
                due_after_hours=due) == followup_of(entries, as_of, due)
            assert quote_followup.followup_list(store, as_of=as_of, due_after_hours=due,
                customer_code="CUST-2") == followup_of(entries, as_of, due, "CUST-2")
    # Expiry tie at the window start: earlier sent chases first.
    due = quote_followup.followup_list(store, as_of=at(days=1, hours=12), due_after_hours=0)
    assert [q["id"] for q in due["quotes"][:3]] == [
        quotes[2]["id"], quotes[4]["id"], quotes[5]["id"]]
    assert len({q["seconds_to_expiry"] for q in due["quotes"][:3]}) == 1
    # A quote sent after as_of still lists open, but is never due.
    early = quote_followup.list_quotes(store, as_of=at(), status="open")["quotes"]
    assert quotes[3]["id"] in [q["id"] for q in early]
    assert quotes[3]["id"] not in [q["id"] for q in quote_followup.followup_list(
        store, as_of=at(), due_after_hours=0)["quotes"]]
    summary = quote_followup.conversion_summary(store, as_of=at(days=3))
    assert summary["conversion_rate_percent"] == 16.67 and audit_count(store) == before
def test_validation_precedence_and_boundaries(store: Store) -> None:
    seed_fleet(store)
    set_asset_status(store, "SAW-1", "retired")
    set_asset_status(store, "DRILL-1", "maintenance")
    window = (at(days=7), at(days=9))
    def record(**over: Any) -> Any:
        kwargs: dict[str, Any] = {"actor": ACTOR, "customer": "CUST-1", "assets": ["GEN-1"],
                                  "window": window, "total": 1000, "sent_at": at(), "note": ""}
        kwargs.update(over)
        return quote_followup.record_quote_sent(store, kwargs["actor"], kwargs["customer"],
            kwargs["assets"], kwargs["window"], kwargs["total"],
            sent_at=kwargs["sent_at"], note=kwargs["note"])
    cases = [(VE, "blank", {"actor": " ", "customer": "bad code!"}),
        (VE, "bad_code", {"customer": "bad code!", "window": "x"}),
        (VE, "bad_window", {"window": (at(days=7),)}), (VE, "bad_window", {"window": "2026-02-09"}),
        (VE, "bad_time", {"window": (at(days=7, seconds=0.5), at(days=9))}),
        (VE, "bad_time", {"window": ("2026-02-09T09:00:00", at(days=9))}),
        (VE, "bad_window", {"window": (at(days=9), at(days=7)), "total": -1}),
        (VE, "bad_money", {"total": -1, "sent_at": "junk"}),
        (VE, "bad_time", {"sent_at": "2026-02-02T09:00:00.500Z"}),
        (VE, "too_long", {"note": "x" * 501, "sent_at": at(days=7)}),
        (VE, "bad_text", {"note": None, "sent_at": at(days=7)}),
        (VE, "bad_time", {"sent_at": at(days=7), "customer": "NOPE"}),
        (NF, "not_found", {"customer": "NOPE", "assets": ["NOPE"]}),
        (VE, "bad_code", {"assets": "GEN-1"}),
        (VE, "selection_too_large", {"assets": ["GEN-1"] * 1001}),
        (VE, "bad_code", {"assets": ["GEN-1", "bad code!"]}),
        (VE, "empty_selection", {"assets": []}),
        (VE, "duplicate_asset", {"assets": ["NOPE", "NOPE"]}),
        (NF, "asset_not_found", {"assets": ["GEN-1", "NOPE", "SAW-1"]}),
        (SE, "asset_unavailable", {"assets": ["SAW-1", "NOPE"]})]
    before = audit_count(store)
    for error, code, over in cases:
        with raises_code(error, code):
            record(**over)
    assert audit_count(store) == before
    # Exact boundaries admitted; offset text normalised; maintenance quotable.
    got = quote_followup.record_quote_sent(store, "a" * 120, " CUST-BAD ",
        ("DRILL-1", "GEN-1"), ("2026-02-09T11:00:00+02:00", "2026-02-09T09:00:01Z"),
        10**14, sent_at="2026-02-09T08:59:59Z", note="n" * 500)
    assert got["asset_codes"] == ["DRILL-1", "GEN-1"]
    assert got["starts_at"] == "2026-02-09T09:00:00Z" and got["total_cents"] == 10**14
    assert send(store, "CUST-1", ["GEN-1"], at(days=7), at(days=9), 0, at())["total_cents"] == 0
    # Reader precedence: customer, then status, then as_of; due before customer.
    with raises_code(NotFoundError, "not_found"):
        quote_followup.list_quotes(store, "NOPE", status="pending")
    with raises_code(ValidationError, "bad_choice"):
        quote_followup.list_quotes(store, status="pending", as_of=at().replace(tzinfo=None))
    for bad_as_of in (at().replace(tzinfo=None), at().replace(tzinfo=OffsetlessTz()),
                      at().replace(tzinfo=BrokenTz()), at().replace(tzinfo=WideTz()),
                      "2026-02-02T09:00:00Z"):
        with raises_code(ValidationError, "bad_time"):
            quote_followup.list_quotes(store, as_of=bad_as_of)  # type: ignore[arg-type]
    for bad_due in (-1, 721, True, 1.5, "24", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            quote_followup.followup_list(store, due_after_hours=bad_due,  # type: ignore[arg-type]
                                         customer_code="NOPE")
    with raises_code(NotFoundError, "not_found"):
        quote_followup.conversion_summary(store, customer_code="NOPE",
                                          as_of=at().replace(tzinfo=None))
    # Evaluation instants truncate: half a second past expiry is expired.
    quote = send(store, "CUST-1", ["GEN-2"], at(days=7), at(days=9), 100, at())
    listed = quote_followup.list_quotes(store, as_of=at(days=2, seconds=0.5))["quotes"]
    assert {q["id"]: q["status"] for q in listed}[quote["id"]] == "expired"
    listed = quote_followup.list_quotes(store, as_of=at(days=2, seconds=-0.5))["quotes"]
    assert {q["id"]: q["status"] for q in listed}[quote["id"]] == "open"
    # Mark-lost precedence.
    mark_cases = [(VE, "blank", (" ", quote["id"], "x", at())),
        (VE, "bad_int", (ACTOR, True, "x", at())), (VE, "bad_int", (ACTOR, 0, "x", at())),
        (VE, "bad_text", (ACTOR, quote["id"], 123, at())),
        (VE, "bad_int", (ACTOR, 10**5000, None, at())),
        (VE, "bad_text", (ACTOR, quote["id"], None, "junk")),
        (VE, "blank", (ACTOR, quote["id"], "  ", "junk")),
        (VE, "bad_time", (ACTOR, quote["id"], "x", "junk")),
        (NF, "quote_not_found", (ACTOR, 999999, "x", at())),
        (VE, "bad_time", (ACTOR, quote["id"], "x", at(seconds=-1)))]
    before = audit_count(store)
    for error, code, args in mark_cases:
        with raises_code(error, code):
            quote_followup.mark_quote_lost(store, args[0], args[1], args[2], at=args[3])
    assert audit_count(store) == before
def insert_marker(store: Store, action: str, detail: Any, entity_id: int = 1) -> int:
    text = detail if isinstance(detail, str) else json.dumps(detail)
    with store.transaction() as conn:
        cursor = conn.execute("INSERT INTO audit_log(actor, action, entity, entity_id, "
            "detail, created_at) VALUES (?, ?, 'customer', ?, ?, '2026-02-02T09:00:00Z')",
            (ACTOR, action, entity_id, text))
    return int(cursor.lastrowid or 0)
def test_corrupt_marker_matrix(store: Store) -> None:
    seed_fleet(store)
    good = {"customer_code": "CUST-1", "asset_codes": ["GEN-1"], "total_cents": 12345,
            "starts_at": "2026-02-09T11:00:00+02:00", "ends_at": "2026-02-11T09:00:00Z",
            "sent_at": "2026-02-02T11:00:00+02:00", "extra": "ignored"}
    hand_id = insert_marker(store, "quote.sent", good)
    variants: list[Any] = ["not json", "[1, 2]", {**good, "customer_code": 7},
        {k: v for k, v in good.items() if k != "customer_code"},
        {**good, "asset_codes": []}, {**good, "asset_codes": "GEN-1"},
        {**good, "asset_codes": [7]}, {**good, "total_cents": True},
        {**good, "total_cents": -1}, {**good, "total_cents": 1.5},
        {**good, "total_cents": "100"},
        {k: v for k, v in good.items() if k != "starts_at"},
        {**good, "starts_at": "2026-02-09T09:00:00"},
        {**good, "ends_at": "junk"}, {**good, "ends_at": good["starts_at"]},
        {**good, "sent_at": "2026-02-02T09:00:00"}]
    corrupt_ids = [insert_marker(store, "quote.sent", v) for v in variants]
    insert_marker(store, "quote.sentx", good)  # wrong action: invisible
    listed = quote_followup.list_quotes(store, as_of=at(days=1))
    assert listed["unreadable_records"] == len(variants) and listed["count"] == 1
    entry = listed["quotes"][0]
    assert entry["id"] == hand_id and entry["note"] == "" and entry["status"] == "open"
    assert entry["starts_at"] == "2026-02-09T11:00:00+02:00"  # echoed verbatim
    assert entry["valid_until"] is None  # marker states no validity period
    assert entry["sent_at"] == "2026-02-02T11:00:00+02:00"
    with raises_code(StateError, "quote_record_corrupt"):
        quote_followup.mark_quote_lost(store, ACTOR, corrupt_ids[0], "x", at=at(days=1))
    lost_variants: list[Any] = ["not json",
        {"quote_id": True, "reason": "x", "lost_at": stamp(at(days=1))},
        {"quote_id": str(hand_id), "reason": "x", "lost_at": stamp(at(days=1))},
        {"reason": "x", "lost_at": stamp(at(days=1))},
        {"quote_id": hand_id, "reason": 7, "lost_at": stamp(at(days=1))},
        {"quote_id": hand_id, "reason": "x", "lost_at": 7}]
    for variant in lost_variants:
        insert_marker(store, "quote.lost", variant)
    insert_marker(store, "quote.lost", {"quote_id": 999999, "reason": "ghost",
                                        "lost_at": stamp(at(days=1))})
    insert_marker(store, "quote.lost", {"quote_id": hand_id, "reason": "  gone  ",
                                        "lost_at": stamp(at(days=1))})
    insert_marker(store, "quote.lost", {"quote_id": hand_id, "reason": "second",
                                        "lost_at": stamp(at(days=2))})
    listed = quote_followup.list_quotes(store, as_of=at(days=3))
    assert listed["unreadable_records"] == len(variants) + len(lost_variants)
    entry = listed["quotes"][0]
    assert entry["status"] == "lost" and entry["lost_reason"] == "  gone  "
    assert entry["lost_at"] == stamp(at(days=1)) and entry["lost_by"] == ACTOR
    summary = quote_followup.conversion_summary(store, as_of=at(days=3))
    assert summary["unreadable_records"] == listed["unreadable_records"]
    assert (summary["quote_count"], summary["by_status"]["lost"]["count"]) == (1, 1)
    assert quote_followup.followup_list(store, as_of=at(days=3), due_after_hours=0)[
        "unreadable_records"] == listed["unreadable_records"]
    with raises_code(StateError, "quote_already_lost"):
        quote_followup.mark_quote_lost(store, ACTOR, hand_id, "again", at=at(days=3))
def test_matching_greedy_and_current_register(store: Store) -> None:
    seed_fleet(store)
    def by_id(as_of: datetime) -> dict[int, dict[str, Any]]:
        return {q["id"]: q for q in quote_followup.list_quotes(store, as_of=as_of)["quotes"]}
    window = (at(days=7), at(days=9))
    later = send(store, "CUST-1", ["GEN-1"], *window, 10_000, at(days=1))
    earlier = send(store, "CUST-1", ["GEN-1"], *window, 11_000, at())
    first = bookings.create_reservation(store, ACTOR, "CUST-1", *window, asset_codes=["GEN-1"])
    with store.transaction() as conn:
        conn.execute("UPDATE assets SET daily_rate_cents = 12000 WHERE code = 'GEN-1'")
    second = bookings.create_reservation(store, ACTOR, "CUST-1", *window, asset_codes=["GEN-1"])
    assert (first["quoted_cents"], second["quoted_cents"]) == (20_000, 24_000)
    confirm_ok(store, ACTOR, second["id"])
    entries = by_id(at(days=2))
    # Earliest sent converts first, against the first confirmed booking.
    assert entries[earlier["id"]]["conversion"]["reservation_id"] == second["id"]
    assert entries[earlier["id"]]["conversion"]["difference_cents"] == 13_000
    assert entries[later["id"]]["status"] == "open"
    bookings.cancel_reservation(store, ACTOR, second["id"])
    confirm_ok(store, ACTOR, first["id"])
    entries = by_id(at(days=30))
    assert entries[earlier["id"]]["conversion"]["reservation_status"] == "cancelled"
    assert entries[later["id"]]["conversion"]["reservation_id"] == first["id"]
    assert entries[later["id"]]["conversion"]["difference_cents"] == 10_000
    # Lost and expired quotes still convert when the booking lands.
    lost = send(store, "CUST-1", ["GEN-2"], *window, 30_000, at())
    quote_followup.mark_quote_lost(store, ACTOR, lost["id"], "no", at=at(days=1))
    stale = send(store, "CUST-1", ["DRILL-1"], *window, 8_000, at())
    for asset in ("GEN-2", "DRILL-1"):
        draft = bookings.create_reservation(store, ACTOR, "CUST-1", *window, asset_codes=[asset])
        confirm_ok(store, ACTOR, draft["id"])
    entries = by_id(at(days=30))
    assert entries[lost["id"]]["status"] == entries[stale["id"]]["status"] == "converted"
    # Non-matching bookings never convert; the exact one does.
    target = send(store, "CUST-2", ["SAW-1"], at(days=14), at(days=16), 5_000, at())
    for customer, assets, span in [
            ("CUST-1", ["SAW-1"], (at(days=14), at(days=16))),
            ("CUST-2", ["SAW-1"], (at(days=16), at(days=18))),
            ("CUST-2", ["SAW-1", "DRILL-1"], (at(days=14), at(days=16)))]:
        draft = bookings.create_reservation(store, ACTOR, customer, *span, asset_codes=assets)
        confirm_ok(store, ACTOR, draft["id"])
        bookings.cancel_reservation(store, ACTOR, draft["id"])
    entry = by_id(at(days=1))[target["id"]]
    assert entry["status"] == "open" and entry["conversion"] is None
    draft = bookings.create_reservation(store, ACTOR, "CUST-2", at(days=14), at(days=16),
                                        asset_codes=["SAW-1"])
    confirm_ok(store, ACTOR, draft["id"])
    entry = by_id(at(days=30))[target["id"]]
    assert entry["status"] == "converted"
    # Current register codes judge matching: renames break, restoring heals.
    renamed = send(store, "CUST-2", ["DRILL-1"], at(days=20), at(days=22), 8_000, at())
    draft = bookings.create_reservation(store, ACTOR, "CUST-2", at(days=20), at(days=22),
                                        asset_codes=["DRILL-1"])
    with store.transaction() as conn:
        conn.execute("UPDATE customers SET code = 'CUST-2X' WHERE code = 'CUST-2'")
    confirm_ok(store, ACTOR, draft["id"])
    assert by_id(at(days=30))[renamed["id"]]["conversion"] is None
    with store.transaction() as conn:
        conn.execute("UPDATE customers SET code = 'CUST-2' WHERE code = 'CUST-2X'")
    entry = by_id(at(days=30))[renamed["id"]]
    assert entry["status"] == "converted"
    # Blocked customers can be quoted but cannot confirm into a conversion.
    blocked = send(store, "CUST-BAD", ["SAW-1"], at(days=24), at(days=26), 5_000, at())
    draft = bookings.create_reservation(store, ACTOR, "CUST-BAD", at(days=24), at(days=26),
                                        asset_codes=["SAW-1"])
    with raises_code(StateError, "customer_blocked"):
        bookings.confirm_reservation(store, ACTOR, draft["id"])
    assert by_id(at(days=1))[blocked["id"]]["status"] == "open"
def test_cli_quote_followup_law(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    sent, start, end = now - timedelta(hours=25), now + timedelta(days=10), now + timedelta(days=12)
    code, quote = run_cli_json(db, capsys, "quote-followup", "record", "CUST-1", "DRILL-1",
        "--from", stamp(start), "--to", stamp(end), "--total", "40.00",
        "--sent-at", stamp(sent), "--validity-hours", "48", "--note", "emailed")
    assert code == 0 and quote["total_cents"] == 4000 and quote["sent_by"] == ACTOR
    assert quote["valid_until"] == stamp(sent + timedelta(hours=48))
    code, listed = run_cli_json(db, capsys, "quote-followup", "list", "--status", "open")
    assert code == 0 and listed["count"] == 1 and listed["quotes"][0]["id"] == quote["id"]
    code, due = run_cli_json(db, capsys, "quote-followup", "due")
    assert code == 1 and due["count"] == 1 and due["total_cents"] == 4000
    assert due["quotes"][0]["age_seconds"] >= 25 * 3600
    code, summary = run_cli_json(db, capsys, "quote-followup", "summary")
    assert code == 0 and summary["quote_count"] == 1
    assert summary["by_status"]["open"] == {"count": 1, "total_cents": 4000}
    assert summary["conversion_rate_percent"] == 0.0
    code, listed = run_cli_json(db, capsys, "quote-followup", "list", "--customer", "CUST-1")
    assert code == 0 and listed["count"] == 1
    code, lost = run_cli_json(db, capsys, "quote-followup", "lost", str(quote["id"]),
                              "--reason", "went elsewhere")
    assert code == 0 and lost["status"] == "lost" and lost["lost_by"] == ACTOR
    code, due = run_cli_json(db, capsys, "quote-followup", "due")
    assert code == 0 and due["count"] == 0
    code, error = run_cli_json(db, capsys, "quote-followup", "record", "NOPE", "DRILL-1",
        "--from", stamp(start), "--to", stamp(end), "--total", "40.00",
        "--sent-at", stamp(sent))
    assert code == 1 and error["error"] == "not_found"
    code, error = run_cli_json(db, capsys, "quote-followup", "record", "CUST-1",
        "DRILL-1", "DRILL-1", "--from", stamp(start), "--to", stamp(end),
        "--total", "40.00", "--sent-at", stamp(sent))
    assert code == 2 and error["error"] == "duplicate_asset"
    code, error = run_cli_json(db, capsys, "quote-followup", "due", "--due-after-hours", "-1")
    assert code == 2 and error["error"] == "bad_int"
    code, error = run_cli_json(db, capsys, "quote-followup", "lost", "999999", "--reason", "x")
    assert code == 1 and error["error"] == "quote_not_found"
    code, error = run_cli_json(db, capsys, "quote-followup", "summary", "--customer", "NOPE")
    assert code == 1 and error["error"] == "not_found"
# fmt: on
