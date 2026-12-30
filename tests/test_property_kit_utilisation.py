"""Property kit utilisation: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702, SIM905, B905, RUF007 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import (audit_count, cli_ok, insert_asset, insert_category, insert_customer,
    insert_depot, insert_kit, insert_reservation, raises_code, run_cli_json, seed_cli)
from kitward import kit_utilization as ku; from kitward.store import Store
from kitward.errors import NotFoundError, ValidationError
UTC = timezone.utc
def M(d, h=9, mi=0, s=0, m=2): return datetime(2026, m, d, h, mi, s, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")  # stored spelling
def rnd(fr):  # exact fraction to 2dp, half up (all values non-negative)
    scaled = fr * 100; return ((2 * scaled.numerator + scaled.denominator) // (2 * scaled.denominator)) / 100
def pct(part, whole): return None if whole <= 0 else rnd(Fraction(part * 100, whole))
# code -> (depot, category, status, daily rate cents)
ASSETS = {"GEN-1": ("NORTH", "POWER", "available", 10000),
    "GEN-2": ("NORTH", "POWER", "available", 15000), "DRILL-1": ("SOUTH", "LIFT", "available", 4000),
    "SAW-1": ("SOUTH", "LIFT", "retired", 2500), "VAN-1": ("EAST", "POWER", "lost", 7000),
    "PUMP-1": ("NORTH", "LIFT", "maintenance", 6000),
    "LOOSE-1": ("SOUTH", "POWER", "available", 3000)}  # in no kit
KITS = {"KIT-A": ["GEN-1", "DRILL-1"], "KIT-B": ["GEN-2", "DRILL-1", "SAW-1"],
    "KIT-C": ["GEN-1"], "KIT-D": ["VAN-1", "PUMP-1"], "KIT-EMPTY": []}
# status, line assets, starts, ends
RES = [("confirmed", ["GEN-1", "DRILL-1"], M(2), M(6)),
    ("confirmed", ["GEN-1"], M(5), M(9)), ("fulfilled", ["DRILL-1", "SAW-1"], M(4), M(8)),
    ("confirmed", ["GEN-2"], M(3), M(20)), ("draft", ["GEN-1", "DRILL-1"], M(10), M(12)),
    ("cancelled", ["SAW-1"], M(2), M(20)), ("expired", ["GEN-2", "DRILL-1"], M(2), M(3)),
    ("confirmed", ["GEN-1", "GEN-2", "DRILL-1", "SAW-1"], M(15), M(17)),  # whole A and B
    ("confirmed", ["LOOSE-1"], M(2), M(20)), ("confirmed", [], M(2), M(5)),  # loose, line-less
    ("confirmed", ["VAN-1"], M(6), M(7)), ("fulfilled", ["PUMP-1"], M(6, 12), M(7, 12)),
    ("confirmed", ["GEN-1"], M(30, m=1), M(3)), ("confirmed", ["DRILL-1"], M(20), M(25)),
    ("confirmed", ["SAW-1"], M(18), M(19)), ("confirmed", ["GEN-1"], M(9), M(10)),  # touching
    ("confirmed", ["GEN-2", "SAW-1"], M(25), M(2, m=3)),  # partial B
    ("fulfilled", ["DRILL-1"], M(1, m=3), M(3, m=3))]
def world(store):
    depots = {c: insert_depot(store, c, active=int(c != "EAST"))
              for c in "NORTH SOUTH EAST".split()}  # EAST inactive
    cats = {c: insert_category(store, c) for c in "POWER LIFT".split()}
    assets = {code: insert_asset(store, code, depots[d], cats[c], status=st,
              daily_rate_cents=rate) for code, (d, c, st, rate) in ASSETS.items()}
    cust = insert_customer(store, "CUST-1"); [insert_kit(store, c, [assets[m] for m in ms]) for c, ms in KITS.items()]
    for status, lines, starts, ends in RES:
        insert_reservation(store, cust, [(assets[a], 10000) for a in lines],
            starts_at=stamp(starts), ends_at=stamp(ends), status=status, quoted_cents=10000)
def merge(stretches):
    out = []
    for start, end in sorted(stretches):
        if out and start <= out[-1][1]: out[-1][1] = max(out[-1][1], end)
        else: out.append([start, end])
    return [(s, e) for s, e in out]  # touching stretches merge
def model(start, end, kit_code=None, limit=None):
    window = int((end - start).total_seconds()); codes = sorted(KITS) if kit_code is None else [kit_code]
    components = {m for code in codes for m in KITS[code]}; raw, line_counts, reservations = {}, {}, []
    for status, lines, starts, ends in RES:
        if status not in ("confirmed", "fulfilled") or starts >= end or ends <= start: continue
        present = set()
        for asset in lines:
            if asset not in components: continue
            raw.setdefault(asset, []).append((max(starts, start), min(ends, end)))
            line_counts[asset] = line_counts.get(asset, 0) + 1; present.add(asset)
        if present: reservations.append(present)
    booked = {a: merge(s) for a, s in raw.items()}
    entries = []
    for code in codes:
        members = sorted(KITS[code]); rows = []
        for asset in members:
            stretches = booked.get(asset, []); depot, cat, status, rate = ASSETS[asset]
            seconds = sum(int((e - s).total_seconds()) for s, e in stretches)
            rows.append({"asset_code": asset, "asset_name": f"Asset {asset}", "category_code": cat,
                "depot_code": depot, "status": status, "daily_rate_cents": rate,
                "booked_seconds": seconds, "utilization_percent": pct(seconds, window),
                "reservation_lines": line_counts.get(asset, 0),
                "last_booked_end": stamp(stretches[-1][1]) if stretches else None})
        # Elementary segments between every boundary: count covering members.
        points = sorted({start, end} | {p for a in members for s, e in booked.get(a, []) for p in (s, e)})
        whole = any_s = peak = 0
        for lo, hi in zip(points, points[1:]):
            covering = sum(1 for a in members if any(s <= lo and hi <= e for s, e in booked.get(a, [])))
            span = int((hi - lo).total_seconds()); peak = max(peak, covering)
            if members and covering == len(members): whole += span
            if covering: any_s += span
        member_set, count = set(members), len(members); values = [r["booked_seconds"] for r in rows]
        booked_total = sum(values); capacity = count * window
        entries.append({"kit_code": code, "kit_name": f"Kit {code}", "rank": None,
            "component_count": count, "empty": count == 0,
            "has_unrentable_component": any(ASSETS[a][2] in ("retired", "lost") for a in members),
            "component_booked_seconds": booked_total, "component_capacity_seconds": capacity,
            "utilization_percent": pct(booked_total, capacity) if count else None,
            "whole_kit_seconds": whole, "whole_kit_percent": pct(whole, window) if count else None,
            "any_component_seconds": any_s,
            "any_component_percent": pct(any_s, window) if count else None,
            "partial_seconds": any_s - whole,
            "partial_percent": pct(any_s - whole, window) if count else None,
            "idle_seconds": window - any_s,
            "idle_percent": pct(window - any_s, window) if count else None,
            "peak_concurrent_components": peak,
            "whole_kit_reservations": sum(1 for p in reservations if member_set and p & member_set == member_set),
            "partial_reservations": sum(1 for p in reservations
                                        if member_set and p & member_set != member_set and p & member_set),
            "least_booked_components": [r["asset_code"] for r in rows if values and r["booked_seconds"] == min(values)],
            "most_booked_components": [r["asset_code"] for r in rows if values and r["booked_seconds"] == max(values)],
            "components": rows, "_u": Fraction(booked_total, capacity) if count else None,
            "_w": Fraction(whole, window) if count else None})
    ranked = sorted((e for e in entries if e["_u"] is not None),
                    key=lambda e: (-e["_u"], -e["_w"], e["kit_code"]))
    for rank, entry in enumerate(ranked, 1): entry["rank"] = rank
    ordered = ranked + [e for e in entries if e["_u"] is None]  # empty kits last, unranked
    totals = {"kit_count": len(entries), "empty_kit_count": sum(1 for e in entries if e["empty"]),
        "component_slots": sum(e["component_count"] for e in entries),
        "distinct_component_assets": len(components),
        "component_booked_seconds": sum(e["component_booked_seconds"] for e in entries),
        "component_capacity_seconds": sum(e["component_capacity_seconds"] for e in entries),
        "whole_kit_seconds": sum(e["whole_kit_seconds"] for e in entries),
        "any_component_seconds": sum(e["any_component_seconds"] for e in entries),
        "partial_seconds": sum(e["partial_seconds"] for e in entries),
        "whole_kit_reservations": sum(e["whole_kit_reservations"] for e in entries),
        "partial_reservations": sum(e["partial_reservations"] for e in entries),
        "idle_kit_count": sum(1 for e in entries
                              if not e["empty"] and e["any_component_seconds"] == 0),
        "fully_booked_kit_count": sum(1 for e in entries
                                      if not e["empty"] and e["whole_kit_seconds"] == window)}
    totals["utilization_percent"] = pct(totals["component_booked_seconds"], totals["component_capacity_seconds"])
    shown = ordered[:limit] if limit is not None else ordered
    for entry in ordered: del entry["_u"], entry["_w"]
    return {"starts_at": stamp(start), "ends_at": stamp(end), "window_seconds": window,
            "kits": shown, "totals": totals}
def test_seeded_sweep_exact_model(store: Store) -> None:
    world(store); before = audit_count(store); rng = random.Random(20260202)
    cases = [(M(1), M(1, m=3), None, None), (M(3), M(5), None, None),  # KIT-C fully booked
        (M(15), M(17), None, 2), (M(10), M(12), "KIT-D", None),  # idle kit
        (M(2), M(10), "KIT-EMPTY", None), (M(6), M(8), None, 1)]
    for _ in range(160):
        start = M(1) + timedelta(hours=rng.randrange(0, 650), seconds=rng.choice([0, 1, 3599]))
        end = start + timedelta(hours=rng.randrange(1, 520), seconds=rng.choice([0, 1]))
        cases.append((start, end, rng.choice([None, None, *KITS]),
                      rng.choice([None, None, 1, 2, 3, 1000])))
    cnt = dict.fromkeys("truncated filtered empty idle fully unrentable peak3 whole".split(), 0)
    for start, end, kit_code, limit in cases:
        report = ku.kit_utilization_report(store, start, end, kit_code=kit_code, limit=limit)
        assert report == model(start, end, kit_code, limit)
        for entry in report["kits"]:  # whole + partial + idle partitions the window
            assert (entry["whole_kit_seconds"] + entry["partial_seconds"] + entry["idle_seconds"]
                    == report["window_seconds"])
        cnt["truncated"] += limit is not None and len(report["kits"]) < report["totals"]["kit_count"]
        cnt["filtered"] += kit_code is not None; cnt["empty"] += any(e["empty"] for e in report["kits"])
        cnt["idle"] += report["totals"]["idle_kit_count"] > 0
        cnt["fully"] += report["totals"]["fully_booked_kit_count"] > 0
        cnt["unrentable"] += any(e["has_unrentable_component"] for e in report["kits"])
        cnt["peak3"] += any(e["peak_concurrent_components"] >= 3 for e in report["kits"])
        cnt["whole"] += report["totals"]["whole_kit_reservations"] > 0
    assert all(v >= 3 for v in cnt.values()), cnt  # every state exercised
    assert audit_count(store) == before  # reads write nothing
def test_boundaries_validation_rows_single(store: Store) -> None:
    empty = ku.kit_utilization_report(store, M(2), M(12))  # empty store first
    assert empty["kits"] == [] and empty["totals"]["kit_count"] == 0
    assert empty["totals"]["utilization_percent"] is None
    world(store); start, end = M(2), M(20)
    fleet = ku.kit_utilization_report(store, start, end); assert fleet == model(start, end)
    offset = ku.kit_utilization_report(store, "2026-02-02T11:00:00+02:00", "2026-02-20T11:00:00+02:00")
    assert offset == fleet  # offset spellings normalise identically
    for entry in fleet["kits"]:  # single keeps fleet rank; padded code cleaned
        single = ku.kit_utilization(store, f" {entry['kit_code']} ", start, end)
        assert single == {"starts_at": stamp(start), "ends_at": stamp(end),
                          "window_seconds": fleet["window_seconds"], **entry}  # exact entry
    rows = ku.kit_utilization_rows(fleet)
    assert rows == [{k: v for k, v in e.items() if k not in
                     ("least_booked_components", "most_booked_components", "components")}
                    for e in fleet["kits"]]
    for foreign in ({}, {"kits": "x"}, {"kits": [{"kit_code": "KIT-A"}]}, []):
        with raises_code(ValidationError, "bad_report"): ku.kit_utilization_rows(foreign)  # type: ignore[arg-type]
    far = start + timedelta(days=3660)  # exactly the cap, admitted model-exact
    assert ku.kit_utilization_report(store, start, far) == model(start, far)
    with raises_code(ValidationError, "bad_window"):
        ku.kit_utilization_report(store, start, far + timedelta(seconds=1))
    # One-second window, and a half-up percent tie: 1s booked of 800s is 0.13.
    assert ku.kit_utilization_report(store, M(15), M(15, 9, 0, 1)) == model(M(15), M(15, 9, 0, 1))
    tie_start, tie_end = M(10, 8, 59, 59), M(10, 8, 59, 59) + timedelta(seconds=800)
    tie = ku.kit_utilization(store, "KIT-C", tie_start, tie_end)
    assert tie["component_booked_seconds"] == 1 and tie["utilization_percent"] == 0.13
    assert ku.kit_utilization_report(store, tie_start, tie_end) == model(tie_start, tie_end)
    assert ku.kit_utilization(store, "KIT-C", M(10), M(11))["component_booked_seconds"] == 0  # touching
    # Precedence: start, end, window, limit, kit shape, kit existence.
    stacked = [(("junk", "junk"), {"limit": 0}, ValidationError, "bad_time"),
        ((start, "junk"), {"limit": 0}, ValidationError, "bad_time"),
        ((end, start), {"limit": 0}, ValidationError, "bad_window"),
        ((start, start), {}, ValidationError, "bad_window"),
        ((start, end), {"limit": 0, "kit_code": "NOPE"}, ValidationError, "bad_int"),
        ((start, end), {"kit_code": "not a kit!"}, ValidationError, "bad_code"),
        ((start, end), {"kit_code": "NOPE"}, NotFoundError, "kit_not_found"),
        ((start, end), {"kit_code": ""}, ValidationError, "blank"),
        ((start, end), {"kit_code": 7}, ValidationError, "blank")]
    for args, kwargs, error, code in stacked:
        with raises_code(error, code): ku.kit_utilization_report(store, *args, **kwargs)  # type: ignore[arg-type]
    for bad_limit in (0, -1, 1001, True, 1.5, "2", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            ku.kit_utilization_report(store, start, end, limit=bad_limit)  # type: ignore[arg-type]
    for limit in (1, 1000):  # admitted bounds, model-exact
        assert ku.kit_utilization_report(store, start, end, limit=limit) == model(start, end, limit=limit)
    bad_instants = ["2026-02-02T09:00:00.500Z", "2026-02-02T09:00:00", "2026-02-02", "",
        None, 20260202, b"2026-02-02T09:00:00Z", datetime(2026, 2, 2, 9, 0),
        datetime(2026, 2, 2, 9, 0, 0, 500000, tzinfo=UTC)]
    for bad in bad_instants:
        for args in ((bad, end), (start, bad)):
            with raises_code(ValidationError, "bad_time") as caught:
                ku.kit_utilization_report(store, *args)  # type: ignore[arg-type]
            assert len(str(caught.value)) < 300  # bounded refusal messages
    # Single view judges the code shape before the window, existence after it.
    with raises_code(ValidationError, "bad_code"): ku.kit_utilization(store, "not a kit!", end, start)
    with raises_code(ValidationError, "bad_window"): ku.kit_utilization(store, "NOPE", end, start)
    with raises_code(NotFoundError, "kit_not_found"): ku.kit_utilization(store, "NOPE", start, end)
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys, assets=(
        ("GEN-1", "Generator", "100.00", "500.00", "9000.00"),
        ("DRILL-1", "Drill", "40.00", "200.00", "1200.00")))
    cli_ok(db, capsys, "kit", "create", "--code", "KIT-A", "--name", "Gen and drill",
           "--asset", "GEN-1", "--asset", "DRILL-1")
    whole = cli_ok(db, capsys, "reservation", "create", "--customer", "CUST-1",
                   "--from", "2026-02-02T09:00:00Z", "--to", "2026-02-06T09:00:00Z", "--kit", "KIT-A")
    cli_ok(db, capsys, "reservation", "confirm", str(whole["id"]))
    part = cli_ok(db, capsys, "reservation", "create", "--customer", "CUST-1",
                  "--from", "2026-02-06T09:00:00Z", "--to", "2026-02-08T09:00:00Z", "--asset", "GEN-1")
    cli_ok(db, capsys, "reservation", "confirm", str(part["id"]))
    code, doc = run_cli_json(db, capsys, "report", "kit-utilization",
        "--from", "2026-02-02T09:00:00Z", "--to", "2026-02-10T09:00:00Z")
    assert code == 0 and doc["window_seconds"] == 8 * 86400; (kit,) = doc["kits"]
    assert (kit["rank"], kit["utilization_percent"], kit["whole_kit_percent"],
            kit["any_component_percent"], kit["partial_percent"], kit["idle_percent"],
            kit["peak_concurrent_components"], kit["whole_kit_reservations"],
            kit["partial_reservations"]) == (1, 62.5, 50.0, 75.0, 25.0, 25.0, 2, 1, 1)  # exact
    assert doc["totals"]["component_booked_seconds"] == 10 * 86400
    code, rows = run_cli_json(db, capsys, "report", "kit-utilization-rows",  # offset spelling
        "--from", "2026-02-02T11:00:00+02:00", "--to", "2026-02-10T11:00:00+02:00",
        "--kit", "KIT-A", "--limit", "1")
    assert code == 0 and rows == [{k: v for k, v in kit.items() if k not in
        ("least_booked_components", "most_booked_components", "components")}]
    for extra, status, error in ((("--kit", "NOPE"), 1, "kit_not_found"),
                                 (("--limit", "0"), 2, "bad_int")):
        code, err = run_cli_json(db, capsys, "report", "kit-utilization",
            "--from", "2026-02-02T09:00:00Z", "--to", "2026-02-10T09:00:00Z", *extra)
        assert code == status and err["error"] == error
    code, err = run_cli_json(db, capsys, "report", "kit-utilization",
        "--from", "2026-02-10T09:00:00Z", "--to", "2026-02-02T09:00:00Z")
    assert code == 2 and err["error"] == "bad_window"  # reversed window
    with pytest.raises(SystemExit) as caught:
        run_cli_json(db, capsys, "report", "kit-utilization",
                     "--from", "junk", "--to", "2026-02-10T09:00:00Z")
    assert caught.value.code == 2
