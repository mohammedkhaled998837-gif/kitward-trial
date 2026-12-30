"""Property depot capacity: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from pathlib import Path; from typing import Any; import pytest
from conftest import (audit_count, cli_ok, insert_asset, insert_category, insert_depot,
    insert_transfer, raises_code, run_cli_json, seed_cli, write_json_file)
from kitward import depot_capacity as cap
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc
def present(fr):  # exact fraction presented half-up at 2dp (parts are never negative)
    s = fr * 100; return ((2 * s.numerator + s.denominator) // (2 * s.denominator)) / 100
def pct(part, limit): return present(Fraction(part * 100, limit)) if limit else None
DEPOTS = [("NORTH", "North depot", 1), ("SOUTH", "South depot", 1), ("EAST", "East depot", 0), ("WEST", "West depot", 1)]
CATS = [("POWER", "Power tools"), ("LIFT", "Lifting gear"), ("EMPTYCAT", "Empty category")]
# code, depot index, category index, status
ASSETS = [("GEN-1", 0, 0, "available"), ("GEN-2", 0, 0, "maintenance"), ("HOIST-1", 0, 1, "available"),
    ("aaa-1", 0, 1, "maintenance"), ("SAW-1", 1, 0, "available"), ("PUMP-1", 1, 0, "available"),
    ("CRANE-1", 1, 1, "maintenance"), ("VAN-1", 1, 1, "available"), ("OLD-1", 0, 0, "retired"),
    ("LOST-1", 2, 0, "lost"), ("MIX-1", 2, 1, "available"), ("GEN-3", 2, 0, "available")]
# asset index, from depot, to depot, ends day (Feb 2026), status; row order is id order
TRANS = [(0, 0, 1, 5, "planned"), (0, 1, 2, 9, "planned"), (4, 1, 0, 3, "in_transit"),
    (5, 1, 0, 3, "planned"), (5, 1, 2, 3, "planned"), (2, 0, 1, 4, "received"),
    (7, 1, 0, 4, "cancelled"), (8, 0, 1, 6, "planned"),
    (10, 2, 0, 7, "in_transit"), (11, 2, 3, 2, "planned"), (11, 2, 0, 8, "cancelled"),
    (1, 0, 1, 6, "planned"), (3, 0, 1, 4, "planned")]
COUNTED = ("available", "maintenance")
def seed(store):
    depots = [insert_depot(store, c, name=n, active=a) for c, n, a in DEPOTS]
    cats = [insert_category(store, c, name=n) for c, n in CATS]
    assets = [insert_asset(store, c, depots[d], cats[k], status=s) for c, d, k, s in ASSETS]
    for ai, frm, to, day, status in TRANS:
        end = datetime(2026, 2, day, 9, tzinfo=UTC)
        insert_transfer(store, assets[ai], end - timedelta(days=1), end, status,
            from_depot_id=depots[frm], to_depot_id=depots[to])
    return depots, cats, assets
def totals(rows):
    limited = [r for r in rows if r["limit"] is not None]
    limit = sum(r["limit"] for r in limited) if limited else None
    lc = sum(r["current"] for r in limited); lp = sum(r["projected"] for r in limited)
    return {"limit": limit, "current": sum(r["current"] for r in rows), "limited_current": lc,
        "transfers_in": sum(r["transfers_in"] for r in rows), "transfers_out": sum(r["transfers_out"] for r in rows),
        "projected": sum(r["projected"] for r in rows), "limited_projected": lp,
        "headroom": None if limit is None else limit - lc,
        "projected_headroom": None if limit is None else limit - lp,
        "over_capacity_categories": [r["category_code"] for r in rows if r["over_capacity"]],
        "projected_over_capacity_categories": [r["category_code"] for r in rows if r["projected_over_capacity"]]}
def model(limits, depots=DEPOTS, assets=ASSETS):
    checked = {d.strip(): {c.strip(): v for c, v in per.items()} for d, per in limits.items()}
    counted = [a for a in assets if a[3] in COUNTED]
    dest = {}
    for code, home, _cat, _ in counted:
        live = [(day, i, to) for i, (ai, _f, to, day, st) in enumerate(TRANS)
            if ASSETS[ai][0] == code and st in ("planned", "in_transit")]
        dest[code] = max(live)[2] if live else home
    reports, all_rows = [], []
    for di in sorted(range(len(depots)), key=lambda i: depots[i][0]):
        rows = []
        for ci in sorted(range(len(CATS)), key=lambda i: CATS[i][0]):
            here = [a for a in counted if a[1] == di and a[2] == ci]
            by_status = {s: sum(a[3] == s for a in here) for s in COUNTED}
            moving = sorted(a[0] for a in counted if a[2] == ci and dest[a[0]] != a[1])
            in_codes = [c for c in moving if dest[c] == di]
            out_codes = [c for c in moving if dict((a[0], a[1]) for a in counted)[c] == di]
            projected = sum(dest[a[0]] == di for a in counted if a[2] == ci)
            limit = checked.get(depots[di][0], {}).get(CATS[ci][0])
            if limit is None and not here and not projected and not in_codes and not out_codes: continue
            current = len(here)
            rows.append({"category_code": CATS[ci][0], "category_name": CATS[ci][1], "limit": limit,
                "current": current, "current_by_status": by_status, "transfers_in": len(in_codes),
                "transfers_in_codes": in_codes, "transfers_out": len(out_codes),
                "transfers_out_codes": out_codes, "projected": projected,
                "headroom": None if limit is None else limit - current,
                "projected_headroom": None if limit is None else limit - projected,
                "over_by": 0 if limit is None else max(0, current - limit),
                "projected_over_by": 0 if limit is None else max(0, projected - limit),
                "over_capacity": limit is not None and current > limit,
                "projected_over_capacity": limit is not None and projected > limit,
                "utilisation_percent": None if limit is None else pct(current, limit),
                "projected_utilisation_percent": None if limit is None else pct(projected, limit)})
        tot = totals(rows); all_rows.extend(rows)
        reports.append({"depot_code": depots[di][0], "depot_name": depots[di][1],
            "depot_active": bool(depots[di][2]), "categories": rows, "totals": tot,
            "over_capacity": bool(tot["over_capacity_categories"]),
            "projected_over_capacity": bool(tot["projected_over_capacity_categories"])})
    return {"depots": reports, "totals": totals(all_rows), "counted_statuses": list(COUNTED),
        "over_capacity": any(d["over_capacity"] for d in reports),
        "projected_over_capacity": any(d["projected_over_capacity"] for d in reports),
        "over_capacity_depots": [d["depot_code"] for d in reports if d["over_capacity"]],
        "projected_over_capacity_depots": [d["depot_code"] for d in reports if d["projected_over_capacity"]]}
def flat(report):
    return [{"depot_code": d["depot_code"], "category_code": r["category_code"], "limit": r["limit"],
        "current": r["current"], "transfers_in": r["transfers_in"], "transfers_out": r["transfers_out"],
        "projected": r["projected"], "headroom": r["headroom"], "projected_headroom": r["projected_headroom"],
        "over_capacity": r["over_capacity"], "projected_over_capacity": r["projected_over_capacity"]}
        for d in report["depots"] for r in d["categories"]]
def test_seeded_sweep_exact_model(store: Store) -> None:
    seed(store); rng = random.Random(20260214); before = audit_count(store)
    seen = dict.fromkeys(("over", "proj_over", "zero", "unlimited", "limit_only", "omitted",
        "neg_headroom", "inactive_row", "padded", "huge_limit"), 0)
    choices = [None, None, 0, 1, 2, 3, 5, 800, 1_000_000_000]
    for _ in range(160):
        limits: dict[str, dict[str, int]] = {}
        for code, _n, _a in DEPOTS:
            per = {c: v for c, _cn in CATS if (v := rng.choice(choices)) is not None}
            if per or rng.random() < 0.3:
                key = f" {code} " if rng.random() < 0.2 else code
                seen["padded"] += key != code; limits[key] = per
        expected = model(limits); report = cap.capacity_report(store, limits)
        assert report == expected; assert cap.capacity_rows(report) == flat(expected)
        assert cap.validate_limits(store, limits) == {d.strip(): p for d, p in limits.items()}
        rows = [r for d in expected["depots"] for r in d["categories"]]
        seen["over"] += expected["over_capacity"]; seen["proj_over"] += expected["projected_over_capacity"]
        seen["zero"] += any(r["limit"] == 0 for r in rows)
        seen["unlimited"] += any(r["limit"] is None for r in rows)
        seen["limit_only"] += any(r["limit"] is not None and not r["current"] and not r["projected"] for r in rows)
        seen["omitted"] += len(rows) < len(DEPOTS) * len(CATS)
        seen["neg_headroom"] += any((r["headroom"] or 0) < 0 for r in rows)
        seen["huge_limit"] += any(r["limit"] == 1_000_000_000 for r in rows)
        seen["inactive_row"] += any(d["depot_code"] == "EAST" and d["categories"] for d in expected["depots"])
        assert report["totals"]["current"] == report["totals"]["projected"] == 10
        assert report["totals"]["transfers_in"] == report["totals"]["transfers_out"]
    assert all(v >= 3 for v in seen.values()), seen; assert audit_count(store) == before
def test_boundaries_validation_rows_register(store: Store, tmp_path: Path) -> None:
    empty = cap.capacity_report(store, {})
    assert empty == {"depots": [], "totals": totals([]), "counted_statuses": list(COUNTED),
        "over_capacity": False, "projected_over_capacity": False, "over_capacity_depots": [],
        "projected_over_capacity_depots": []}
    assert cap.capacity_rows(empty) == []
    depots, _cats, _assets = seed(store)
    fixed = {"NORTH": {"POWER": 3, "LIFT": 800}, "EAST": {"LIFT": 800}, "SOUTH": {"POWER": 1}}
    report = cap.capacity_report(store, fixed); assert report == model(fixed)
    by = {(d["depot_code"], r["category_code"]): r for d in report["depots"] for r in d["categories"]}
    assert by[("EAST", "LIFT")]["utilisation_percent"] == 0.13  # 1 of 800, half-up tie
    assert by[("NORTH", "POWER")]["utilisation_percent"] == 66.67
    assert by[("SOUTH", "POWER")]["utilisation_percent"] == 200.0
    # Chained GEN-1 lands EAST once; same-end PUMP-1 tie goes to the later row (EAST);
    # received/cancelled/retired moves project nowhere; GEN-3 heads WEST.
    assert by[("EAST", "POWER")]["transfers_in_codes"] == ["GEN-1", "PUMP-1"]
    assert by[("WEST", "POWER")]["current"] == 0 and by[("WEST", "POWER")]["projected"] == 1
    assert by[("SOUTH", "LIFT")]["transfers_out_codes"] == []
    assert by[("NORTH", "LIFT")]["transfers_out_codes"] == ["aaa-1"]
    assert cap.validate_limits(store, {" NORTH ": {" POWER": 0, "LIFT": 1_000_000_000}}) == {
        "NORTH": {"POWER": 0, "LIFT": 1_000_000_000}}
    bad: list[tuple[Any, str]] = [([], "bad_limits"), (None, "bad_limits"), ("NORTH", "bad_limits"),
        ({"NORTH": 3}, "bad_limits"), ({"NORTH": [("POWER", 1)]}, "bad_limits"),
        ({"NORTH": {"POWER": 1}, " NORTH": {}}, "duplicate_depot"),
        ({"NORTH": {"POWER": 1, " POWER ": 2}}, "duplicate_category"),
        ({"north depot!": {}}, "bad_code"), ({"NORTH": {"pow er": 1}}, "bad_code"),
        ({"": {}}, "blank"), ({"NORTH": {"  ": 1}}, "blank"), ({1: {}}, "blank"),
        ({"N" * 65: {}}, "too_long"), ({"NOPE": {"POWER": -1}}, "bad_int"),
        ({" NOPE ": {}, "NOPE": {}}, "duplicate_depot")]
    bad += [({"NORTH": {"POWER": v}}, "bad_int")
        for v in (-1, True, 1.5, "3", None, 10**5000, 1_000_000_001)]
    for limits, code in bad:
        with raises_code(ValidationError, code) as caught: cap.capacity_report(store, limits)
        assert len(str(caught.value)) < 300
    for limits, code in [({"NOPE": {"ALSO_NOPE": 1}}, "depot_not_found"),
            ({"NORTH": {"ALSO_NOPE": 1}, "NOPE": {}}, "depot_not_found"),
            ({"NORTH": {"ALSO_NOPE": 1}}, "category_not_found"),
            ({"north": {"POWER": 1}}, "depot_not_found")]:
        with raises_code(NotFoundError, code) as caught: cap.capacity_report(store, limits)
        assert len(str(caught.value)) < 300
    for foreign in ({}, {"depots": "NORTH"}, [], {"depots": [{"categories": {}}]}, {"depots": ["x"]}):
        with raises_code(ValidationError, "bad_report"): cap.capacity_rows(foreign)  # type: ignore[arg-type]
    # Current register restates at once: rename, deactivate, re-home, retire.
    with store.transaction() as conn:
        conn.execute("UPDATE depots SET name = 'North yard' WHERE code = 'NORTH'")
        conn.execute("UPDATE depots SET active = 0 WHERE code = 'SOUTH'")
        conn.execute("UPDATE assets SET depot_id = ? WHERE code = 'SAW-1'", (depots[3],))
        conn.execute("UPDATE assets SET status = 'retired' WHERE code = 'GEN-2'")
    depots2 = [(c, "North yard" if c == "NORTH" else n, 0 if c == "SOUTH" else a) for c, n, a in DEPOTS]
    assets2 = [(c, 3 if c == "SAW-1" else d, k, "retired" if c == "GEN-2" else s) for c, d, k, s in ASSETS]
    assert cap.capacity_report(store, fixed) == model(fixed, depots2, assets2)
def test_cli_law(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=(("GEN-1", "Generator", "100.00", "500.00", "9000.00"),
        ("DRILL-1", "Rotary drill", "25.00", "100.00", "450.00")))
    cli_ok(db, capsys, "depot", "add", "--code", "SOUTH", "--name", "South depot")
    limits = write_json_file(tmp_path / "limits.json", {"MAIN": {"TOOLS": 1}, "SOUTH": {"TOOLS": 1}})
    code, doc = run_cli_json(db, capsys, "report", "capacity", "--limits-file", limits)
    assert code == 1 and doc["over_capacity_depots"] == ["MAIN"] and doc["totals"]["current"] == 2
    with Store.open(db) as store:
        assert doc == cap.capacity_report(store, {"MAIN": {"TOOLS": 1}, "SOUTH": {"TOOLS": 1}})
    code, rows = run_cli_json(db, capsys, "report", "capacity-rows", "--limits-file", limits)
    assert code == 1 and rows == cap.capacity_rows(doc)
    cli_ok(db, capsys, "transfer", "plan", "--asset", "DRILL-1", "--to-depot", "SOUTH",
        "--from", "2026-02-03T07:00:00Z", "--to", "2026-02-03T11:00:00Z")
    code, doc = run_cli_json(db, capsys, "report", "capacity", "--limits-file", limits)
    assert code == 1 and doc["projected_over_capacity_depots"] == []  # still over until received
    roomy = write_json_file(tmp_path / "roomy.json", {"MAIN": {"TOOLS": 2}, "SOUTH": {"TOOLS": 2}})
    code, doc = run_cli_json(db, capsys, "report", "capacity", "--limits-file", roomy)
    assert code == 0 and doc["totals"]["headroom"] == 2
    unknown = write_json_file(tmp_path / "unknown.json", {"NOPE": {"TOOLS": 1}})
    code, doc = run_cli_json(db, capsys, "report", "capacity", "--limits-file", unknown)
    assert code == 1 and doc["error"] == "depot_not_found"
    bad = write_json_file(tmp_path / "bad.json", {"MAIN": {"TOOLS": -1}})
    code, doc = run_cli_json(db, capsys, "report", "capacity", "--limits-file", bad)
    assert code == 2 and doc["error"] == "bad_int"
    code, doc = run_cli_json(db, capsys, "report", "capacity", "--limits-file", str(tmp_path / "gone.json"))
    assert code == 2 and doc["error"] == "bad_file"
    not_obj = write_json_file(tmp_path / "list.json", [1, 2])
    code, doc = run_cli_json(db, capsys, "report", "capacity", "--limits-file", not_obj)
    assert code == 2 and doc["error"] == "bad_file"
