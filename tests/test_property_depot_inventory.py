"""Property depot inventory: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import (OffsetlessTz, audit_count, cli_ok, insert_asset, insert_category, insert_customer, insert_depot, raises_code, run_cli_json, seed_cli)
from kitward import depot_inventory as inv
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc
def D(m, d, h=9, y=2026): return datetime(y, m, d, h, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def present(fr):  # exact fraction presented half away from zero at 2dp
    s = fr * 100; whole = (2 * abs(s.numerator) + s.denominator) // (2 * s.denominator); return whole / 100
def pct(part, whole): return present(Fraction(part * 100, whole)) if whole > 0 else None
DEPOTS = [("NORTH", 1), ("SOUTH", 1), ("EAST", 0), ("WEST", 1)]; CATS = ["POWER", "TOOL", "EMPTYCAT"]
# code, depot, category, status, daily rate, replacement, created
ASSETS = [("GEN-1", 0, 0, "available", 10000, 900000, D(1, 1, 0)), ("GEN-2", 0, 0, "available", 15000, 1200000, D(1, 1, 0)),
    ("DRILL-1", 0, 1, "available", 4000, 300000, D(1, 1, 0)), ("SAW-1", 1, 1, "maintenance", 2500, 200000, D(1, 1, 0)),
    ("PUMP-1", 1, 0, "available", 8000, 500000, D(1, 1, 0)), ("LIFT-1", 1, 0, "available", 20000, 2000000, D(1, 1, 0)),
    ("OLD-1", 0, 1, "retired", 1000, 100000, D(1, 1, 0)), ("LOST-1", 2, 0, "lost", 3000, 150000, D(1, 1, 0)),
    ("NEW-1", 0, 0, "available", 7000, 700000, D(8, 1, 0)), ("MIX-1", 2, 1, "available", 6000, 400000, D(1, 1, 0)),
    ("VAN-1", 1, 1, "available", 3333, 33333, D(1, 1, 0)), ("GEN-3", 0, 0, "available", 11000, 900000, D(1, 1, 0))]
RENT = [((1,), D(6, 28), D(7, 3), None), ((2,), D(6, 25), D(6, 30), None), ((0,), D(6, 20), D(6, 22), D(6, 21)),  # lines, out, due, returned
    ((5, 10), D(6, 29), D(7, 1), None), ((9,), D(7, 2), D(7, 4), D(7, 3)), ((3,), D(6, 27), D(6, 29), D(6, 30)),
    ((11,), D(6, 30), D(7, 2), D(7, 1)), ((4,), D(6, 26), D(6, 28), None), ((), D(6, 28), D(6, 29), None),
    ((6,), D(6, 28), D(7, 2), None), ((0,), D(7, 5), D(7, 6), None), ((1,), D(7, 20), D(7, 22), D(7, 21))]
TRANS = [(4, 1, 0, D(6, 30), D(7, 2), "in_transit"), (5, 1, 0, D(7, 5), D(7, 6), "planned"),  # asset, from, to, starts, ends, status
    (0, 0, 1, D(7, 10), D(7, 11), "planned"), (0, 0, 2, D(7, 12), D(7, 13), "planned"),
    (9, 2, 0, D(6, 29), D(7, 1), "in_transit"), (2, 0, 1, D(6, 20), D(6, 21), "received"),
    (10, 1, 0, D(6, 25), D(6, 26), "cancelled"), (3, 1, 0, D(7, 3), D(7, 4), "planned"),
    (8, 0, 1, D(7, 6), D(7, 7), "planned"), (6, 0, 1, D(7, 6), D(7, 7), "planned")]
MAINT = [(3, D(6, 29), D(7, 5), "in_progress"), (0, D(6, 30), D(7, 2), "scheduled"), (5, D(6, 20), D(6, 25), "in_progress"),
    (10, D(7, 8), D(7, 9), "scheduled"), (11, D(6, 15), D(6, 16), "done"), (2, D(6, 28), D(7, 10), "cancelled")]
PILES = ("homed", "on_hand", "out_on_hire", "in_transit_out", "inbound", "planned_inbound", "planned_outbound",
    "on_hand_available", "on_hand_maintenance"); POS = ("on_hand", "out_on_hire", "in_transit_out")
def seed(store):
    depots = [insert_depot(store, c, name=f"{c.title()} depot", active=a) for c, a in DEPOTS]
    cats = [insert_category(store, c) for c in CATS]; customer = insert_customer(store, "CUST-1")
    assets = [insert_asset(store, c, depots[d], cats[k], status=s, daily_rate_cents=r, replacement_cents=v) for c, d, k, s, r, v, _ in ASSETS]
    with store.transaction():
        ex = store.connection.execute
        ex("UPDATE assets SET created_at = ? WHERE code = 'NEW-1'", (stamp(D(8, 1, 0)),))
        for lines, out, due, returned in RENT:
            rid = int(ex("INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, 'fulfilled', 0, 0, ?)",
                (customer, stamp(out), stamp(max(due, out + timedelta(hours=1))), stamp(out))).lastrowid)
            for line in lines: ex("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 0)", (rid, assets[line]))
            ex("INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
                (rid, stamp(out), stamp(due), stamp(returned) if returned else None, "returned" if returned else "out", stamp(out)))
        for asset, source, target, starts, ends, status in TRANS:
            ex("INSERT INTO transfers(asset_id, from_depot_id, to_depot_id, starts_at, ends_at, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (assets[asset], depots[source], depots[target], stamp(starts), stamp(ends), status, stamp(starts)))
        for asset, starts, ends, status in MAINT:
            ex("INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, cost_cents, created_at) VALUES (?, 'service', ?, ?, ?, 0, ?)",
                (assets[asset], stamp(starts), stamp(ends), status, stamp(starts)))
    return store
def blank(): return {"count": 0, "replacement_cents": 0, "daily_rate_cents": 0}
def add(pile, asset): pile["count"] += 1; pile["replacement_cents"] += asset[5]; pile["daily_rate_cents"] += asset[4]
def model(as_of, depot=None, category=None, limit=None):
    found: dict[int, dict[str, Any]] = {}
    for lines, out, due, returned in RENT:
        if out > as_of or (returned is not None and returned <= as_of): continue
        for line in lines: found[line] = {"position": "out_on_hire", "since": out, "expected_back": due, "overdue": due < as_of, "peer_depot": None}
    for asset, source, target, starts, ends, status in TRANS:
        if status not in ("planned", "in_transit"): continue
        entry = found.setdefault(asset, {"position": "on_hand"})
        if status == "in_transit" and starts <= as_of:
            entry.update(position="in_transit_out", since=starts, expected_back=ends, overdue=ends < as_of,
                peer_depot=DEPOTS[target][0], from_depot=DEPOTS[source][0])
        elif status == "planned" and starts > as_of:
            entry.setdefault("planned_moves", []).append({"from_depot": DEPOTS[source][0], "to_depot": DEPOTS[target][0], "starts_at": starts, "ends_at": ends})
    covering = {a for a, s, e, st in MAINT if st in ("scheduled", "in_progress") and (s <= as_of < e or (st == "in_progress" and s <= as_of))}
    depots = {c: {"code": c, "name": f"{c.title()} depot", "active": bool(a), **{p: blank() for p in PILES},
        "overdue_out_count": 0, "overdue_transit_count": 0, "by_category": {}} for c, a in DEPOTS}
    cats = {c: {"code": c, **{p: blank() for p in ("homed", *POS)}} for c in CATS}
    listed = []; excluded = {"retired_lost_count": 0, "retired_lost_replacement_cents": 0}
    future = {"not_in_service_count": 0, "not_in_service_replacement_cents": 0}
    for index in sorted(range(len(ASSETS)), key=lambda i: ASSETS[i][0]):
        code, d, k, status, rate, repl, created = ASSETS[index]
        if category is not None and CATS[k] != category: continue
        if created > as_of: future["not_in_service_count"] += 1; future["not_in_service_replacement_cents"] += repl; continue
        if status not in ("available", "maintenance"):
            excluded["retired_lost_count"] += 1; excluded["retired_lost_replacement_cents"] += repl; continue
        home, cat = depots[DEPOTS[d][0]], cats[CATS[k]]; entry = found.get(index, {"position": "on_hand"}); position = entry["position"]
        for pile in (home["homed"], home[position], cat["homed"], cat[position]): add(pile, ASSETS[index])
        cell = home["by_category"].setdefault(CATS[k], {"code": CATS[k], "homed": blank(), "on_hand": blank()}); add(cell["homed"], ASSETS[index])
        reasons = []
        if position == "on_hand":
            add(cell["on_hand"], ASSETS[index])
            if status == "maintenance" or index in covering: add(home["on_hand_maintenance"], ASSETS[index]); reasons.append("in_maintenance")
            else: add(home["on_hand_available"], ASSETS[index])
        elif position == "out_on_hire":
            if entry.get("overdue"): home["overdue_out_count"] += 1; reasons.append("overdue_return")
        else:
            add(depots[entry["peer_depot"]]["inbound"], ASSETS[index])
            if entry.get("overdue"): home["overdue_transit_count"] += 1; reasons.append("overdue_transit")
        for move in entry.get("planned_moves", []):
            add(depots[move["from_depot"]]["planned_outbound"], ASSETS[index]); add(depots[move["to_depot"]]["planned_inbound"], ASSETS[index]); reasons.append("planned_move")
        if depot is None or DEPOTS[d][0] == depot:
            listed.append({"code": code, "name": f"Asset {code}", "depot_code": DEPOTS[d][0], "category_code": CATS[k], "status": status,
                "position": position, "peer_depot": entry.get("peer_depot"),
                "since": stamp(entry["since"]) if entry.get("since") else None,
                "expected_back": stamp(entry["expected_back"]) if entry.get("expected_back") else None,
                "overdue": bool(entry.get("overdue", False)), "replacement_cents": repl, "daily_rate_cents": rate, "reasons": reasons})
    rows = sorted(depots.values(), key=lambda r: (-r["on_hand"]["replacement_cents"], r["code"]))
    for rank, row in enumerate(rows, 1):
        row["rank"] = rank; row["on_hand_share_percent"] = pct(row["on_hand"]["count"], row["homed"]["count"])
        row["by_category"] = sorted(row["by_category"].values(), key=lambda c: c["code"])
        row["reasons"] = [name for flagged, name in ((not row["active"], "inactive_depot"),
            (bool(row["homed"]["count"]) and not row["on_hand"]["count"], "shelf_empty"),
            (bool(row["overdue_out_count"]), "overdue_returns"), (bool(row["inbound"]["count"]), "inbound_in_transit")) if flagged]
    if depot is not None: rows = [r for r in rows if r["code"] == depot]
    listed.sort(key=lambda a: (POS.index(a["position"]), -a["replacement_cents"], a["code"]))
    totals = {name: blank() for name in ("homed", *POS, "inbound", "on_hand_available", "on_hand_maintenance")}
    for row in depots.values():
        for name in totals:
            for key in totals[name]: totals[name][key] += row[name][key]
    return {"as_of": stamp(as_of), "depots": rows, "categories": [cats[c] for c in sorted(CATS)],
        "assets": listed[:limit] if limit is not None else listed, "asset_count": len(listed),
        "totals": {**totals, "on_hand_share_percent": pct(totals["on_hand"]["count"], totals["homed"]["count"]),
            "overdue_out_count": sum(r["overdue_out_count"] for r in depots.values()),
            "overdue_transit_count": sum(r["overdue_transit_count"] for r in depots.values()), **excluded, **future}}
def test_seeded_sweep_exact_model(store: Store) -> None:
    seed(store); before = audit_count(store); rng = random.Random(20260701)
    fixed = [(D(6, 19), None, None, None), (D(7, 1), None, None, None), (D(7, 1), "NORTH", None, 1),
        (D(7, 6), None, "POWER", None), (D(7, 11), "EAST", None, None), (D(8, 2), None, None, 1000),
        (D(6, 26), None, "EMPTYCAT", None), (D(7, 21), None, "TOOL", 2)]
    cases = list(fixed)
    for _ in range(160):
        cases.append((D(6, 18) + timedelta(days=rng.randrange(50), hours=rng.choice((0, 1, 7, 23))),
            rng.choice((None, None, "NORTH", "SOUTH", "EAST", "WEST")),
            rng.choice((None, None, "POWER", "TOOL", "EMPTYCAT")), rng.choice((None, 1, 2, 3, 1000))))
    cnt = dict.fromkeys(("truncated", "depot_filtered", "category_filtered", "shelf_empty", "inactive", "overdue_out",
        "overdue_transit", "inbound", "planned", "maintenance_pile", "excluded", "future", "share_none", "transit", "out"), 0)
    reasons: set[str] = set()
    for as_of, depot, category, limit in cases:
        expected = model(as_of, depot, category, limit)
        assert inv.inventory_report(store, as_of=as_of, depot_code=depot, category_code=category, limit=limit) == expected
        totals = expected["totals"]; reasons.update(x for r in expected["depots"] for x in r["reasons"])
        cnt["truncated"] += limit is not None and limit < expected["asset_count"]; cnt["depot_filtered"] += depot is not None
        cnt["category_filtered"] += category is not None; cnt["shelf_empty"] += "shelf_empty" in reasons
        cnt["inactive"] += any(not r["active"] for r in expected["depots"]); cnt["overdue_out"] += totals["overdue_out_count"] > 0
        cnt["overdue_transit"] += totals["overdue_transit_count"] > 0; cnt["inbound"] += totals["inbound"]["count"] > 0
        cnt["planned"] += any(r["planned_outbound"]["count"] for r in expected["depots"])
        cnt["maintenance_pile"] += totals["on_hand_maintenance"]["count"] > 0; cnt["excluded"] += totals["retired_lost_count"] > 0
        cnt["future"] += totals["not_in_service_count"] > 0; cnt["share_none"] += any(r["on_hand_share_percent"] is None for r in expected["depots"])
        cnt["transit"] += totals["in_transit_out"]["count"] > 0; cnt["out"] += totals["out_on_hire"]["count"] > 0
    assert audit_count(store) == before
    assert {"inactive_depot", "shelf_empty", "overdue_returns", "inbound_in_transit"} <= reasons, reasons
    assert all(value >= 3 for value in cnt.values()), cnt
def test_boundaries_validation_rows_single(store: Store) -> None:
    empty = inv.inventory_report(store, as_of=D(7, 1))
    assert empty["depots"] == [] and empty["categories"] == [] and empty["assets"] == [] and empty["asset_count"] == 0
    assert empty["totals"]["homed"] == blank() and empty["totals"]["on_hand_share_percent"] is None
    seed(store); as_of = D(7, 1); expected = model(as_of)
    for spelling in ("2026-07-01T11:00:00+02:00", stamp(as_of).lower(), f"  {stamp(as_of)}  ",
            as_of.astimezone(timezone(timedelta(hours=-5)))):
        assert inv.inventory_report(store, as_of=spelling) == expected
    # Exact edges: checkout/transfer start inclusive, return/due/maintenance-end/planned-start boundaries.
    for edge in (D(6, 28), D(7, 1), D(7, 1) + timedelta(seconds=1), D(6, 30), D(7, 2), D(7, 5), D(8, 1, 0), D(7, 3)):
        assert inv.inventory_report(store, as_of=edge) == model(edge)
    assert inv.inventory_report(store, as_of=as_of, limit=1000) == model(as_of, limit=1000)
    now = inv.inventory_report(store)
    assert now == model(datetime.strptime(now["as_of"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC))
    rows = inv.inventory_rows(expected)
    assert rows == [{**{k: v for k, v in r.items() if k not in ("name", "active", "by_category", "reasons", *PILES)},
        **{f"{p}_{k}": v for p in PILES for k, v in r[p].items()}} for r in expected["depots"]]
    for foreign in ({}, {"nope": []}, []):
        with raises_code(ValidationError, "bad_report"): inv.inventory_rows(foreign)  # type: ignore[arg-type]
    for entry in expected["depots"]:
        assert inv.depot_inventory(store, f"  {entry['code']}  ", as_of=as_of) == {**entry, "as_of": stamp(as_of),
            "fleet_on_hand_count": expected["totals"]["on_hand"]["count"],
            "fleet_homed_count": expected["totals"]["homed"]["count"],
            "assets": [a for a in expected["assets"] if a["depot_code"] == entry["code"]]}
    # Precedence: as_of, then limit, then depot, then category; single judges depot first.
    with raises_code(ValidationError, "bad_time"): inv.inventory_report(store, as_of="junk", limit=0, depot_code="NOWHERE")
    with raises_code(ValidationError, "bad_int"): inv.inventory_report(store, as_of=as_of, limit=0, depot_code="NOWHERE")
    with raises_code(NotFoundError, "depot_not_found"): inv.inventory_report(store, as_of=as_of, depot_code="NOWHERE", category_code="NOWHERE")
    with raises_code(ValidationError, "bad_code"): inv.inventory_report(store, as_of=as_of, depot_code="bad code!")
    with raises_code(NotFoundError, "category_not_found"): inv.inventory_report(store, as_of=as_of, category_code="north")
    with raises_code(NotFoundError, "depot_not_found"): inv.depot_inventory(store, "NOWHERE", as_of="junk")
    with raises_code(ValidationError, "bad_code"): inv.depot_inventory(store, "bad code!", as_of="junk")
    for bad_limit in (0, -1, 1001, True, 1.5, "2", 10**5000):
        with raises_code(ValidationError, "bad_int"): inv.inventory_report(store, as_of=as_of, limit=bad_limit)  # type: ignore[arg-type]
    bad_instants = ("2026-07-01T09:00:00.500Z", "2026-07-01T09:00:00", "2026-07-01", "", "x" * 5000, 7,
        b"2026-07-01T09:00:00Z", as_of.replace(microsecond=1), as_of.replace(tzinfo=None),
        as_of.replace(tzinfo=OffsetlessTz()))
    for bad in bad_instants:
        with raises_code(ValidationError, "bad_time") as caught: inv.inventory_report(store, as_of=bad)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys)
    cli_ok(db, capsys, "depot", "add", "--code", "EAST", "--name", "East depot")
    cli_ok(db, capsys, "asset", "add", "--code", "GEN-1", "--name", "Generator", "--category", "TOOLS",
        "--depot", "EAST", "--daily-rate", "100.00", "--deposit", "500.00", "--replacement", "9000.00")
    opened = Store.open(db)
    with opened.transaction():
        ex = opened.connection.execute
        ex("UPDATE assets SET created_at = ?", (stamp(D(1, 1, 0)),))
        rid = int(ex("INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, deposit_cents, created_at) VALUES (1, ?, ?, 'fulfilled', 0, 0, ?)",
            (stamp(D(6, 28)), stamp(D(6, 30)), stamp(D(6, 28)))).lastrowid)
        ex("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (?, 1, 2500, 0)", (rid,))
        ex("INSERT INTO rentals(reservation_id, checked_out_at, due_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, 'out', 0, ?)",
            (rid, stamp(D(6, 28)), stamp(D(6, 30)), stamp(D(6, 28))))
        ex("INSERT INTO transfers(asset_id, from_depot_id, to_depot_id, starts_at, ends_at, status, created_at) VALUES (2, 2, 1, ?, ?, 'in_transit', ?)",
            (stamp(D(6, 30)), stamp(D(7, 2)), stamp(D(6, 30))))
        ex("INSERT INTO transfers(asset_id, from_depot_id, to_depot_id, starts_at, ends_at, status, created_at) VALUES (1, 1, 2, ?, ?, 'planned', ?)",
            (stamp(D(7, 5)), stamp(D(7, 6)), stamp(D(7, 5))))
    expected = inv.inventory_report(opened, as_of=D(7, 1)); opened.close()
    args = ("report", "depot-inventory", "--at", stamp(D(7, 1)))
    code, payload = run_cli_json(db, capsys, *args); assert (code, payload) == (0, expected)
    code, payload = run_cli_json(db, capsys, "report", "depot-inventory-rows", "--at",
        "2026-07-01T11:00:00+02:00", "--depot", "EAST", "--limit", "1")
    assert code == 0 and payload == inv.inventory_rows({**expected,
        "depots": [r for r in expected["depots"] if r["code"] == "EAST"]})
    code, payload = run_cli_json(db, capsys, *args, "--category", "TOOLS")
    assert code == 0 and payload["totals"]["homed"]["count"] == 2
    code, payload = run_cli_json(db, capsys, *args, "--depot", "NOWHERE")
    assert code == 1 and payload["error"] == "depot_not_found"
    code, payload = run_cli_json(db, capsys, *args, "--category", "NOWHERE")
    assert code == 1 and payload["error"] == "category_not_found"
    code, payload = run_cli_json(db, capsys, *args, "--limit", "0")
    assert code == 2 and payload["error"] == "bad_int"
    with pytest.raises(SystemExit) as caught: run_cli_json(db, capsys, "report", "depot-inventory", "--at", "junk")
    assert caught.value.code == 2
