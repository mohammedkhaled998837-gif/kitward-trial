"""Property customer groups: exact membership, balance and exposure models."""

from __future__ import annotations

import json
import random
import re
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import pytest

from conftest import CREATED, audit_count, insert_customer, raises_code, run_cli_json
from kitward import customer_groups as groups
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

# fmt: off
STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
# code, name, limit, blocked, charges, payments, deposits held, group
WORLD: list[tuple[Any, ...]] = [
    ("ALPHA-1", "Alpha\nCo", 100_000, 0, [("rental", 80_000), ("late", -5_000),
     ("other", 1_234)], [("payment", 30_000, ""), ("writeoff", 1_234, ""),
     ("refund", 2_000, "goodwill"), ("refund", 5_000, "Deposit Refund returned"),
     ("deposit", 20_000, "")], [20_000, 3_000], "HOLDCO"),
    ("ALPHA-2", "Alpha Two", 50_000, 1, [("rental", 70_001)],
     [("payment", 10_000, "")], [0], "HOLDCO"),
    ("ALPHA-3", "Ünïcode Co", 0, 0, [("rental", 10_000)],
     [("payment", 25_000, ""), ("refund", 1, "deposit refunds")], [100], "HOLDCO"),
    ("BETA-1", "Beta One", 1, 0, [("rental", 1)], [], [], "BETA"),
    ("BETA-2", "", 0, 0, [("other", -999)], [("refund", 1, " deposit refund")], [], "BETA"),
    ("BETA-3", "Beta Three", 999_999_999, 0, [], [], [], "BETA"),
    ("SOLO-1", "Solo", 3, 0, [("rental", 2)], [], [], "SOLO"),
    ("OUT-1", "Outsider", 5, 0, [("rental", 999_999)], [], [7], None),
]

def money(entry: dict[str, Any]) -> tuple[int, int, int]:
    """Charges, settlements and deposit held from the raw seeded rows."""
    charges = sum(amount for _kind, amount in entry["charges"])
    settlements = deposit_refunds = 0
    for kind, amount, note in entry["payments"]:
        if kind == "refund" and note.lower().startswith("deposit refund"):
            deposit_refunds += amount
        elif kind in ("payment", "writeoff"):
            settlements += amount
        elif kind == "refund":
            settlements -= amount
    return charges, settlements, sum(entry["deposits"]) - deposit_refunds
def marker(store: Store, customer_id: int, detail: str, *, action: str =
           "customer_group.assigned", actor: str = "seeder",
           created: str = "2026-02-01T09:00:00Z", entity: str = "customer") -> None:
    with store.transaction() as conn:
        conn.execute("INSERT INTO audit_log(actor, action, entity, entity_id, detail, "
                     "created_at) VALUES (?, ?, ?, ?, ?, ?)",
                     (actor, action, entity, customer_id, detail, created))
def seed_world(store: Store) -> dict[str, dict[str, Any]]:
    world: dict[str, dict[str, Any]] = {}
    for index, (code, name, limit, blocked, charges, payments, deposits,
                group) in enumerate(WORLD):
        entry = {"code": code, "name": name, "limit": limit, "blocked": blocked,
                 "charges": list(charges), "payments": list(payments),
                 "deposits": list(deposits), "group": group,
                 "assigned_at": f"2026-02-{index + 1:02d}T09:00:00Z",
                 "assigned_by": "seeder"}
        entry["id"] = insert_customer(store, code, name=name,
                                      credit_limit_cents=limit, blocked=blocked)
        with store.transaction() as conn:
            if not name:  # the seeder defaults an empty name; store it verbatim
                conn.execute("UPDATE customers SET name = '' WHERE id = ?", (entry["id"],))
            for held in deposits or [0]:
                reservation = conn.execute(
                    "INSERT INTO reservations(customer_id, starts_at, ends_at, status, "
                    "created_at) VALUES (?, '2026-01-02T09:00:00Z', "
                    "'2026-01-04T09:00:00Z', 'fulfilled', ?)", (entry["id"], CREATED))
                conn.execute(
                    "INSERT INTO rentals(reservation_id, checked_out_at, due_at, "
                    "returned_at, status, deposit_held_cents, created_at) VALUES "
                    "(?, '2026-01-02T09:00:00Z', '2026-01-04T09:00:00Z', "
                    "'2026-01-04T09:00:00Z', 'returned', ?, ?)",
                    (reservation.lastrowid, held, CREATED))
                entry["rental_id"] = reservation.lastrowid
            for kind, amount in charges:
                conn.execute("INSERT INTO charges(rental_id, kind, amount_cents, "
                             "created_at) VALUES (?, ?, ?, ?)",
                             (entry["rental_id"], kind, amount, CREATED))
            for kind, amount, note in payments:
                conn.execute("INSERT INTO payments(customer_id, rental_id, kind, "
                             "amount_cents, note, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                             (entry["id"], entry["rental_id"], kind, amount, note, CREATED))
        if group is not None:
            marker(store, entry["id"], json.dumps({"group": group}),
                   created=entry["assigned_at"])
        world[code] = entry
    return world
def members_of(world: dict[str, dict[str, Any]], group: str) -> list[dict[str, Any]]:
    return sorted((e for e in world.values() if e["group"] == group),
                  key=lambda e: e["code"])
def expected_members(world: dict[str, dict[str, Any]], group: str,
                     unreadable: int = 0) -> dict[str, Any]:
    rows = [{"customer_id": e["id"], "customer_code": e["code"], "name": e["name"],
             "blocked": bool(e["blocked"]), "credit_limit_cents": e["limit"],
             "assigned_at": e["assigned_at"], "assigned_by": e["assigned_by"]}
            for e in members_of(world, group)]
    return {"group_code": group, "member_count": len(rows), "members": rows,
            "unreadable_records": unreadable}
def expected_balances(world: dict[str, dict[str, Any]], group: str,
                      unreadable: int = 0) -> dict[str, Any]:
    rows = []
    for e in members_of(world, group):
        charges, settlements, held = money(e)
        rows.append({"customer_code": e["code"], "name": e["name"],
                     "blocked": bool(e["blocked"]),
                     "balance_cents": charges - settlements, "charges_cents": charges,
                     "payments_cents": settlements, "deposit_held_cents": held,
                     "credit_limit_cents": e["limit"]})
    total = lambda field: sum(row[field] for row in rows)  # noqa: E731
    return {"group_code": group, "member_count": len(rows), "members": rows,
            "total_balance_cents": total("balance_cents"),
            "total_owed_cents": sum(max(r["balance_cents"], 0) for r in rows),
            "total_in_credit_cents": sum(min(r["balance_cents"], 0) for r in rows),
            "total_charges_cents": total("charges_cents"),
            "total_payments_cents": total("payments_cents"),
            "total_deposit_held_cents": total("deposit_held_cents"),
            "unreadable_records": unreadable}
def expected_exposure(world: dict[str, dict[str, Any]], group: str,
                      limit: int | None, unreadable: int = 0) -> dict[str, Any]:
    balances = expected_balances(world, group, unreadable)
    rows, exposure = balances["members"], balances["total_owed_cents"]
    limited = [r for r in rows if r["credit_limit_cents"] > 0]
    unlimited = [r for r in rows if r["credit_limit_cents"] == 0]
    member_limit = sum(r["credit_limit_cents"] for r in limited)
    limited_exposure = sum(max(r["balance_cents"], 0) for r in limited)
    utilisation = None
    if limit is not None and limit > 0:
        utilisation = float((Decimal(exposure * 100) / Decimal(limit)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP))
    return {"group_code": group, "member_count": len(rows),
            "exposure_cents": exposure,
            "total_balance_cents": balances["total_balance_cents"],
            "member_credit_limit_cents": member_limit,
            "limited_exposure_cents": limited_exposure,
            "members_without_limit": len(unlimited),
            "unlimited_exposure_cents": sum(max(r["balance_cents"], 0) for r in unlimited),
            "over_member_limits": limited_exposure > member_limit,
            "members_over_limit": [r["customer_code"] for r in limited
                                   if r["balance_cents"] > r["credit_limit_cents"]],
            "group_limit_cents": limit,
            "over_group_limit": limit is not None and exposure > limit,
            "headroom_cents": None if limit is None else limit - exposure,
            "utilisation_percent": utilisation, "unreadable_records": unreadable}

def test_seeded_world_exact_models(store: Store) -> None:
    world = seed_world(store)
    before = audit_count(store)
    assert groups.list_groups(store) == [
        {"group_code": "BETA", "member_count": 3},
        {"group_code": "HOLDCO", "member_count": 3},
        {"group_code": "SOLO", "member_count": 1}]
    for group in ("HOLDCO", "BETA", "SOLO", "GHOST"):
        assert groups.group_members(store, group) == expected_members(world, group)
        assert groups.group_balances(store, group) == expected_balances(world, group)
        for limit in (None, 0, 1, 2, 3, 6, 7, 9, 11, 1_000, 10**14):
            assert groups.group_credit_exposure(store, group, limit) == \
                expected_exposure(world, group, limit)
    holdco = groups.group_balances(store, "HOLDCO")
    assert (holdco["total_balance_cents"], holdco["total_owed_cents"],
            holdco["total_in_credit_cents"], holdco["total_charges_cents"],
            holdco["total_payments_cents"], holdco["total_deposit_held_cents"]) == \
        (92_001, 107_001, -15_000, 156_235, 64_234, 18_099)
    exposure = groups.group_credit_exposure(store, "HOLDCO")
    assert exposure["members_over_limit"] == ["ALPHA-2"]  # over by one cent
    assert exposure["over_member_limits"] is False  # the summed limit still covers
    beta = groups.group_credit_exposure(store, "BETA", 3)
    assert beta["members_over_limit"] == []  # BETA-1 sits exactly at its limit
    assert beta["utilisation_percent"] == 33.33
    assert groups.group_credit_exposure(store, "SOLO", 3)["utilisation_percent"] == 66.67
    # Exact ties round half-up, not half-even: 1/800 and 2/1600 are 0.125%.
    assert groups.group_credit_exposure(store, "BETA", 800)["utilisation_percent"] == 0.13
    assert groups.group_credit_exposure(store, "SOLO", 1_600)["utilisation_percent"] == 0.13
    for code, entry in world.items():
        lookup = groups.customer_group(store, f"  {code}  ")
        assert lookup == {"customer_code": code, "group_code": entry["group"],
                          "assigned_at": entry["assigned_at"] if entry["group"] else None,
                          "assigned_by": entry["assigned_by"] if entry["group"] else None,
                          "unreadable_records": 0}
    assert audit_count(store) == before  # every read above wrote nothing

def test_seeded_walk_exact_model(store: Store) -> None:
    rng = random.Random(20261227)  # noqa: S311 - seeded test data
    codes = [f"W-{index:02d}" for index in range(1, 11)]
    ids = {code: insert_customer(store, code) for code in codes}
    membership: dict[str, tuple[str, str] | None] = dict.fromkeys(codes)
    audit: list[tuple[str, str, int, str]] = []
    counts = {"assign": 0, "move": 0, "noop_assign": 0, "remove": 0,
              "noop_remove": 0, "fault": 0}
    for step in range(160):
        code, group = rng.choice(codes), rng.choice(("G-A", "G-B", "G-C"))
        actor = rng.choice(("alice", " bob ", "carol"))
        roll = rng.random()
        if roll < 0.08:  # faults write nothing and name their refusal
            counts["fault"] += 1
            fault = rng.randrange(3)
            if fault == 0:
                with raises_code(NotFoundError, "customer_not_found"):
                    groups.assign_group(store, actor, "GHOST-1", group)
            elif fault == 1:
                with raises_code(ValidationError, "bad_code"):
                    groups.assign_group(store, actor, code, "not a code!")
            else:
                with raises_code(ValidationError, "blank"):
                    groups.remove_group(store, "  ", code)
        elif roll < 0.72:
            previous = membership[code][0] if membership[code] else None
            result = groups.assign_group(store, actor, f" {code} ", f" {group} ")
            changed = previous != group
            assert result == {"customer_code": code, "group_code": group,
                              "previous_group_code": previous, "changed": changed}
            counts["noop_assign" if not changed else
                   "move" if previous else "assign"] += 1
            if changed:
                membership[code] = (group, actor.strip())
                audit.append((actor.strip(), "customer_group.assigned", ids[code],
                              json.dumps({"group": group}, sort_keys=True)))
        else:
            previous = membership[code][0] if membership[code] else None
            result = groups.remove_group(store, actor, code)
            assert result == {"customer_code": code, "group_code": None,
                              "previous_group_code": previous,
                              "changed": previous is not None}
            counts["remove" if previous else "noop_remove"] += 1
            if previous is not None:
                membership[code] = None
                audit.append((actor.strip(), "customer_group.removed", ids[code],
                              json.dumps({"group": previous}, sort_keys=True)))
        expected_list = [{"group_code": name, "member_count": sum(
            1 for held in membership.values() if held and held[0] == name)}
            for name in ("G-A", "G-B", "G-C")
            if any(held and held[0] == name for held in membership.values())]
        assert groups.list_groups(store) == expected_list
        lookup = groups.customer_group(store, code)
        held = membership[code]
        assert lookup["group_code"] == (held[0] if held else None)
        assert lookup["assigned_by"] == (held[1] if held else None)
        assert lookup["unreadable_records"] == 0
        assert (lookup["assigned_at"] is None) == (held is None)
        if held is not None:
            assert STAMP_RE.match(lookup["assigned_at"])
        if step % 20 == 19:
            for name in ("G-A", "G-B", "G-C", "G-GHOST"):
                rows = groups.group_members(store, name)["members"]
                assert [(r["customer_code"], r["assigned_by"]) for r in rows] == \
                    [(c, membership[c][1]) for c in codes  # type: ignore[index]
                     if membership[c] and membership[c][0] == name]  # type: ignore[index]
    assert all(value >= 3 for value in counts.values()), counts
    rows = store.fetch_all("SELECT actor, action, entity, entity_id, detail "
                           "FROM audit_log ORDER BY id")
    assert [(r["actor"], r["action"], r["entity_id"], r["detail"]) for r in rows] == audit
    assert all(r["entity"] == "customer" for r in rows)

def test_validation_precedence_and_boundaries(store: Store) -> None:
    insert_customer(store, "VAL-1")
    insert_customer(store, "VAL-2")
    cases: list[tuple[Any, str, type[Exception]]] = [
        (lambda: groups.assign_group(store, " ", "GHOST-1", "bad code!"), "blank",
         ValidationError),  # actor before group before customer
        (lambda: groups.assign_group(store, "tester", "GHOST-1", "bad code!"), "bad_code",
         ValidationError),
        (lambda: groups.assign_group(store, "tester", "GHOST-1", "HOLDCO"),
         "customer_not_found", NotFoundError),
        (lambda: groups.assign_group(store, None, "VAL-1", "HOLDCO"), "blank",  # type: ignore[arg-type]
         ValidationError),
        (lambda: groups.assign_group(store, 123, "VAL-1", "HOLDCO"), "blank",  # type: ignore[arg-type]
         ValidationError),
        (lambda: groups.assign_group(store, "x" * 121, "VAL-1", "HOLDCO"), "too_long",
         ValidationError),
        (lambda: groups.assign_group(store, "tester", "VAL-1", None), "blank",  # type: ignore[arg-type]
         ValidationError),
        (lambda: groups.assign_group(store, "tester", "VAL-1", 123), "blank",  # type: ignore[arg-type]
         ValidationError),
        (lambda: groups.assign_group(store, "tester", "VAL-1", "G" * 65), "too_long",
         ValidationError),
        (lambda: groups.assign_group(store, "tester", "not a code", "HOLDCO"), "bad_code",
         ValidationError),  # customer shape before existence
        (lambda: groups.assign_group(store, "tester", "val-1", "HOLDCO"),
         "customer_not_found", NotFoundError),  # codes are case-sensitive
        (lambda: groups.remove_group(store, " ", "GHOST-1"), "blank", ValidationError),
        (lambda: groups.remove_group(store, "tester", "GHOST-1"), "customer_not_found",
         NotFoundError),
        (lambda: groups.customer_group(store, "GHOST-1"), "customer_not_found",
         NotFoundError),
        (lambda: groups.group_members(store, "-HOLDCO"), "bad_code", ValidationError),
        (lambda: groups.group_balances(store, ".HOLDCO"), "bad_code", ValidationError),
        (lambda: groups.group_credit_exposure(store, "bad code!", -1), "bad_code",
         ValidationError),  # group before limit
    ]
    for bad in ("-ABC", ".ABC", "_ABC", "A B", "A/B", "éABC", "A" * 63 + "!"):
        cases.append((lambda bad=bad: groups.group_members(store, bad), "bad_code",
                      ValidationError))
    for limit in (-1, True, 1.5, "100", 10**14 + 1, 10**5000, -10**5000):
        cases.append((lambda limit=limit: groups.group_credit_exposure(
            store, "HOLDCO", limit), "bad_money", ValidationError))  # type: ignore[arg-type]
    before = audit_count(store)
    for call, code, error in cases:
        with pytest.raises(error) as caught:
            call()
        assert caught.value.code == code  # type: ignore[attr-defined]
        assert len(str(caught.value)) < 300
    assert audit_count(store) == before
    assert groups.list_groups(store) == []
    # Exact boundaries are admitted and stored stripped.
    actor = "a" * 120
    assert groups.assign_group(store, f" {actor} ", " VAL-1 ", "G" * 64)["changed"] is True
    assert groups.customer_group(store, "VAL-1")["assigned_by"] == actor
    assert groups.assign_group(store, "tester", "VAL-2", "a.b-c_d9")["changed"] is True
    assert groups.assign_group(store, "tester", "VAL-2", "Z")["previous_group_code"] == \
        "a.b-c_d9"
    exposure = groups.group_credit_exposure(store, "Z", 10**14)
    assert exposure["group_limit_cents"] == 10**14
    assert exposure["headroom_cents"] == 10**14
    assert groups.group_members(store, "  Z  ")["member_count"] == 1

def test_marker_matrix_and_latest_wins(store: Store) -> None:
    readable = [('{"group": "READ-1", "extra": [1, 2]}', "READ-1"),
                (' { "group" : "READ-2" } ', "READ-2"),
                ('{"group": "READ-3", "group": "READ-4"}', "READ-4")]
    unreadable = ["not json", "[1]", '"READ"', "42", "null", "true", "{}",
                  '{"group": null}', '{"group": 42}', '{"group": true}',
                  '{"group": ["X"]}', '{"group": {"x": 1}}', '{"group": ""}',
                  '{"group": "   "}']
    ids: dict[str, int] = {}
    for index, (detail, _group) in enumerate(readable):
        code = f"R-{index + 1}"
        ids[code] = insert_customer(store, code)
        marker(store, ids[code], detail, actor="hand",
               created=f"2026-03-0{index + 1}T09:00:00Z")
    for index, detail in enumerate(unreadable):
        code = f"U-{index + 1:02d}"
        ids[code] = insert_customer(store, code)
        marker(store, ids[code], detail, actor="hand")
    total_unreadable = len(unreadable)
    for index, (_detail, group) in enumerate(readable):
        assert groups.customer_group(store, f"R-{index + 1}") == {
            "customer_code": f"R-{index + 1}", "group_code": group,
            "assigned_at": f"2026-03-0{index + 1}T09:00:00Z", "assigned_by": "hand",
            "unreadable_records": total_unreadable}
    for index in range(len(unreadable)):
        lookup = groups.customer_group(store, f"U-{index + 1:02d}")
        assert lookup["group_code"] is None and lookup["assigned_at"] is None
        assert lookup["unreadable_records"] == total_unreadable
    assert groups.list_groups(store) == [
        {"group_code": "READ-1", "member_count": 1},
        {"group_code": "READ-2", "member_count": 1},
        {"group_code": "READ-4", "member_count": 1}]
    assert groups.group_balances(store, "READ-1")["unreadable_records"] == total_unreadable
    assert groups.group_credit_exposure(store, "READ-1")["unreadable_records"] == \
        total_unreadable
    # Latest marker by audit order wins, even backdated; other entities and
    # actions are invisible; a removal's detail is never read.
    seq = insert_customer(store, "SEQ-1")
    marker(store, seq, '{"group": "OLDGRP"}', created="2026-03-01T09:00:00Z")
    marker(store, seq, "garbage", action="customer_group.removed")
    marker(store, seq, '{"group": "NEWGRP"}', actor="late",
           created="2025-01-01T09:00:00Z")
    marker(store, seq, '{"group": "OTHER"}', entity="asset")
    marker(store, seq, '{"group": "OTHER"}', action="customer.note")
    lookup = groups.customer_group(store, "SEQ-1")
    assert (lookup["group_code"], lookup["assigned_by"], lookup["assigned_at"]) == \
        ("NEWGRP", "late", "2025-01-01T09:00:00Z")
    rem = insert_customer(store, "REM-1")
    marker(store, rem, "garbage", action="customer_group.removed")
    assert groups.customer_group(store, "REM-1")["unreadable_records"] == total_unreadable
    # Assigning the readable group again is a no-op keeping the hand marker;
    # an unreadable customer recovers by assignment, removal stays a no-op.
    before = audit_count(store)
    assert groups.assign_group(store, "tester", "R-1", "READ-1")["changed"] is False
    assert groups.customer_group(store, "R-1")["assigned_by"] == "hand"
    assert groups.remove_group(store, "tester", "U-02") == {
        "customer_code": "U-02", "group_code": None, "previous_group_code": None,
        "changed": False}
    assert audit_count(store) == before
    recovered = groups.assign_group(store, "tester", "U-01", "READ-1")
    assert recovered == {"customer_code": "U-01", "group_code": "READ-1",
                         "previous_group_code": None, "changed": True}
    assert groups.customer_group(store, "U-01")["unreadable_records"] == \
        total_unreadable - 1
    assert groups.group_members(store, "READ-1")["member_count"] == 2

def test_current_register_and_ordering(store: Store) -> None:
    world = seed_world(store)
    with store.transaction() as conn:  # rename, recode, block, raise a limit
        conn.execute("UPDATE customers SET code = 'ALPHA-9', name = 'Renamed Co' "
                     "WHERE code = 'ALPHA-1'")
        conn.execute("UPDATE customers SET blocked = 1 WHERE code = 'ALPHA-3'")
        conn.execute("UPDATE customers SET credit_limit_cents = 60001 "
                     "WHERE code = 'ALPHA-2'")
    entry = world.pop("ALPHA-1")
    entry.update(code="ALPHA-9", name="Renamed Co")
    world["ALPHA-9"] = entry
    world["ALPHA-3"]["blocked"] = 1
    world["ALPHA-2"]["limit"] = 60_001
    with raises_code(NotFoundError, "customer_not_found"):
        groups.customer_group(store, "ALPHA-1")
    assert groups.group_members(store, "HOLDCO") == expected_members(world, "HOLDCO")
    assert groups.group_balances(store, "HOLDCO") == expected_balances(world, "HOLDCO")
    assert groups.group_credit_exposure(store, "HOLDCO") == \
        expected_exposure(world, "HOLDCO", None)
    assert groups.group_credit_exposure(store, "HOLDCO")["members_over_limit"] == []
    # New money lands in the group figures at once.
    with store.transaction() as conn:
        conn.execute("INSERT INTO charges(rental_id, kind, amount_cents, created_at) "
                     "VALUES (?, 'damage', 15000, ?)",
                     (world["ALPHA-3"]["rental_id"], CREATED))
        conn.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, "
                     "note, created_at) VALUES (?, ?, 'payment', 1, '', ?)",
                     (world["ALPHA-3"]["id"], world["ALPHA-3"]["rental_id"], CREATED))
    world["ALPHA-3"]["charges"].append(("damage", 15_000))
    world["ALPHA-3"]["payments"].append(("payment", 1, ""))
    assert groups.group_balances(store, "HOLDCO") == expected_balances(world, "HOLDCO")
    assert groups.group_credit_exposure(store, "HOLDCO", 200_000) == \
        expected_exposure(world, "HOLDCO", 200_000)
    # Emptying a group removes it everywhere; unknown figures are exact zeros.
    for code in ("BETA-1", "BETA-2", "BETA-3"):
        assert groups.remove_group(store, "tester", code)["changed"] is True
        world[code]["group"] = None
    assert {"group_code": "BETA", "member_count": 3} not in groups.list_groups(store)
    assert groups.group_members(store, "BETA") == expected_members(world, "BETA")
    assert groups.group_balances(store, "BETA") == expected_balances(world, "BETA")
    assert groups.group_credit_exposure(store, "BETA", 10_000) == \
        expected_exposure(world, "BETA", 10_000)
    # Member order is by code bytes; group codes are case-distinct labels.
    for code in ("a-1", "B-1", "A-2"):
        insert_customer(store, code)
        groups.assign_group(store, "tester", code, "CaseGrp")
    rows = groups.group_members(store, "CaseGrp")["members"]
    assert [row["customer_code"] for row in rows] == ["A-2", "B-1", "a-1"]
    groups.assign_group(store, "tester", "B-1", "casegrp")
    listed = [row["group_code"] for row in groups.list_groups(store)]
    assert listed.index("CaseGrp") < listed.index("casegrp")
    assert groups.group_members(store, "CASEGRP")["member_count"] == 0

def test_cli_customer_group_law(tmp_path: Path,
                                capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    opened = Store.open(db)
    world = seed_world(opened)
    opened.close()
    code, listed = run_cli_json(db, capsys, "customer-group", "list")
    assert code == 0 and listed == [{"group_code": "BETA", "member_count": 3},
                                    {"group_code": "HOLDCO", "member_count": 3},
                                    {"group_code": "SOLO", "member_count": 1}]
    code, members = run_cli_json(db, capsys, "customer-group", "members", "HOLDCO")
    assert code == 0 and members == expected_members(world, "HOLDCO")
    code, balances = run_cli_json(db, capsys, "customer-group", "balances", "HOLDCO")
    assert code == 0 and balances == expected_balances(world, "HOLDCO")
    code, show = run_cli_json(db, capsys, "customer-group", "show", "OUT-1")
    assert code == 0 and show["group_code"] is None
    # A member over their own limit makes exposure exit 1; BETA is clean.
    code, exposure = run_cli_json(db, capsys, "customer-group", "exposure", "HOLDCO")
    assert code == 1 and exposure == expected_exposure(world, "HOLDCO", None)
    code, exposure = run_cli_json(db, capsys, "customer-group", "exposure", "BETA",
                                  "--group-limit", "0.03")
    assert code == 0 and exposure == expected_exposure(world, "BETA", 3)
    code, exposure = run_cli_json(db, capsys, "customer-group", "exposure", "SOLO",
                                  "--group-limit", "0.01")
    assert code == 1 and exposure == expected_exposure(world, "SOLO", 1)
    code, assigned = run_cli_json(db, capsys, "customer-group", "assign", "OUT-1",
                                  "HOLDCO")
    assert code == 0 and assigned == {"customer_code": "OUT-1", "group_code": "HOLDCO",
                                      "previous_group_code": None, "changed": True}
    code, show = run_cli_json(db, capsys, "customer-group", "show", "OUT-1")
    assert code == 0 and show["group_code"] == "HOLDCO"
    assert show["assigned_by"] == "tester" and STAMP_RE.match(show["assigned_at"])
    code, removed = run_cli_json(db, capsys, "customer-group", "remove", "OUT-1")
    assert code == 0 and removed == {"customer_code": "OUT-1", "group_code": None,
                                     "previous_group_code": "HOLDCO", "changed": True}
    code, error = run_cli_json(db, capsys, "customer-group", "assign", "GHOST-1",
                               "HOLDCO")
    assert code == 1 and error["error"] == "customer_not_found"
    code, error = run_cli_json(db, capsys, "customer-group", "assign", "OUT-1",
                               "not a code!")
    assert code == 2 and error["error"] == "bad_code"
    with pytest.raises(SystemExit) as exited:
        run_cli_json(db, capsys, "customer-group", "exposure", "HOLDCO",
                     "--group-limit", "abc")
    assert exited.value.code == 2
# fmt: on
