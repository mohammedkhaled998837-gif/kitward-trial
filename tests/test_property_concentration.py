"""Property revenue concentration: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E701, E702, SIM905 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import (BrokenTz, OffsetlessTz, WideTz, audit_count, insert_asset,
    insert_category, insert_charge, insert_customer, insert_depot,
    insert_returned_rental, raises_code, run_cli_json, seed_cli)
from kitward import revenue_concentration as conc
from kitward.errors import ValidationError; from kitward.store import Store
UTC = timezone.utc; BASE = datetime(2026, 1, 1, tzinfo=UTC)
DIMS = "customer category depot".split()
def M(m, d, h=9): return datetime(2026, m, d, h, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def rnd(fr):  # exact fraction to 2dp, half away from zero
    scaled = abs(fr * 100)
    return (-1 if fr < 0 else 1) * ((2 * scaled.numerator + scaled.denominator)
                                    // (2 * scaled.denominator)) / 100
def pct(part, total): return None if total <= 0 else rnd(Fraction(part * 100, total))
ASSETS = {"GEN-1": ("NORTH", "POWER"), "DRILL-1": ("NORTH", "LIFT"),
          "SAW-1": ("SOUTH", "LIFT"), "VAN-1": ("SOUTH", "POWER"),
          "OLD-1": ("EAST", "POWER")}
RENTALS = [  # customer, line asset codes, (amount_cents, created) charges
    (1, ["GEN-1"], [(111, M(2, 1, 0)), (60000, M(2, 5)), (-10000, M(2, 6)), (0, M(2, 7))]),
    (2, ["SAW-1"], [(999999, M(1, 15)), (30000, M(2, 5)), (222, M(3, 1, 0))]),
    (3, ["GEN-1", "SAW-1"], [(10001, M(2, 10)), (-999, M(2, 11))]),
    (1, [], [(777, M(2, 11)), (-777, M(2, 12))]),
    (4, ["DRILL-1", "VAN-1", "OLD-1"], [(10000, M(3, 2)), (1, M(3, 3))]),
    (2, ["VAN-1"], [(-40000, M(3, 20))]),
    (4, ["OLD-1"], [(10**12, M(1, 20))]),
    (3, ["DRILL-1"], [(12345, M(2, 28)), (-20000, M(3, 1))]),
    (2, ["GEN-1", "DRILL-1"], [(333, M(3, 25))])]
CHARGES = [(rid, cust, lines, amount, at) for rid, (cust, lines, charges)
           in enumerate(RENTALS, 1) for amount, at in charges]
def world(store):
    depots = {c: insert_depot(store, c, active=c != "EAST") for c in "NORTH SOUTH EAST".split()}
    cats = {c: insert_category(store, c) for c in "POWER LIFT EMPTYCAT".split()}
    assets = {code: insert_asset(store, code, depots[d], cats[c])
              for code, (d, c) in ASSETS.items()}
    customers = {i: insert_customer(store, f"CUST-{i}", blocked=int(i == 3)) for i in range(1, 6)}
    for rid, (cust, lines, charges) in enumerate(RENTALS, 1):
        insert_returned_rental(store, rid, customers[cust], [assets[c] for c in lines],
        checked_out_at="2026-01-02T09:00:00Z", due_at="2026-01-09T09:00:00Z", deposit_held_cents=0)
        for amount, at in charges: insert_charge(store, rid, "rental", amount, stamp(at))
    return store
def bucket(): return {"gross": 0, "credits": 0, "net": 0, "charges": set(), "rentals": set()}
def add(box, amount, charge_id, rid):
    box["net"] += amount; box["charges"].add(charge_id); box["rentals"].add(rid)
    if amount > 0: box["gross"] += amount
    elif amount < 0: box["credits"] -= amount
def entities(window, dim):
    start, end = window; boxes: dict[str, Any] = {}
    def box(code): return boxes.setdefault(code, bucket())
    registered = {"customer": [f"CUST-{i}" for i in range(1, 6)],
                  "category": "POWER LIFT EMPTYCAT".split(),
                  "depot": "NORTH SOUTH EAST".split()}[dim]
    for code in registered: box(code)
    for cid, (rid, cust, lines, amount, at) in enumerate(CHARGES):
        if not start <= at < end: continue
        if dim == "customer": add(box(f"CUST-{cust}"), amount, cid, rid); continue
        if not lines: add(box("unattributed"), amount, cid, rid); continue
        ordered = sorted(lines, key=lambda c: (ASSETS[c][0], c))
        share = abs(amount) // len(ordered)
        if amount < 0: share = -share
        for index, code in enumerate(ordered):
            cents = share + (amount - share * len(ordered) if index == 0 else 0)
            add(box(ASSETS[code][0 if dim == "depot" else 1]), cents, cid, rid)
    rows = []
    for code, box_ in boxes.items():
        row = {"code": code, "name": ("Unattributed" if code == "unattributed" else
               f"{dim.title()} {code}"), "gross_cents": box_["gross"],
               "credits_cents": box_["credits"], "net_cents": box_["net"],
               "charge_count": len(box_["charges"]), "rental_count": len(box_["rentals"])}
        if dim == "customer": row["blocked"] = code == "CUST-3"
        if dim == "depot": row["active"] = None if code == "unattributed" else code != "EAST"
        rows.append(row)
    return rows
def dimension(window, dim, limit):
    ranked = sorted(entities(window, dim),
                    key=lambda r: (-r["gross_cents"], -r["net_cents"], r["code"]))
    gross = sum(r["gross_cents"] for r in ranked); net = sum(r["net_cents"] for r in ranked)
    credits = sum(r["credits_cents"] for r in ranked); cumulative = 0
    for position, row in enumerate(ranked, 1):
        cumulative += row["gross_cents"]; row["rank"] = position
        row["gross_share_percent"] = pct(row["gross_cents"], gross)
        row["cumulative_gross_share_percent"] = pct(cumulative, gross)
        row["net_share_percent"] = pct(row["net_cents"], net)
    hhi = (Fraction(sum(r["gross_cents"]**2 for r in ranked) * 10000, gross**2)
           if gross > 0 else None)
    if net <= 0: net_hhi, reason = None, "non_positive_total"
    elif any(r["net_cents"] < 0 for r in ranked): net_hhi, reason = None, "negative_entity_net"
    else: net_hhi, reason = rnd(Fraction(
        sum(r["net_cents"]**2 for r in ranked) * 10000, net**2)), None
    active = [r for r in ranked if r["gross_cents"] > 0]
    if hhi is None: effective = normalised = None
    else:
        squares = hhi / 10000; effective = rnd(1 / squares)
        normalised = 100.0 if len(active) <= 1 else rnd(
            (squares - Fraction(1, len(active))) / (1 - Fraction(1, len(active))) * 100)
    gini = None
    if ranked and gross > 0:
        ordered = sorted(r["gross_cents"] for r in ranked)
        weighted = sum((i + 1) * v for i, v in enumerate(ordered))
        gini = rnd((Fraction(2 * weighted, len(ordered) * gross)
                    - Fraction(len(ordered) + 1, len(ordered))) * 100)
    top = {}
    for count in (1, 3, 5, 10):
        leaders = ranked[:count]; leader_gross = sum(r["gross_cents"] for r in leaders)
        top[f"top_{count}"] = {"entity_count": len(leaders),
            "codes": [r["code"] for r in leaders], "gross_cents": leader_gross,
            "gross_share_percent": pct(leader_gross, gross)}
    pareto = {}
    for percent in (50, 80, 90):
        needed, running = None, 0
        if gross > 0:
            for position, row in enumerate(ranked, 1):
                running += row["gross_cents"]
                if Fraction(running, gross) >= Fraction(percent, 100):
                    needed = position; break
        pareto[f"entities_to_{percent}_percent"] = needed
    shown = ranked if limit is None else ranked[:limit]
    band = ("no_revenue" if hhi is None else "unconcentrated" if hhi < 1500 else
            "moderately_concentrated" if hhi <= 2500 else "highly_concentrated")
    summary = {"dimension": dim, "registered_count": {"customer": 5, "category": 3,
        "depot": 3}[dim], "entity_count": len(ranked), "active_count": len(active),
        "zero_gross_count": sum(r["gross_cents"] == 0 for r in ranked),
        "negative_net_count": sum(r["net_cents"] < 0 for r in ranked),
        "gross_cents": gross, "credits_cents": credits, "net_cents": net,
        "hhi": None if hhi is None else rnd(hhi), "band": band,
        "effective_entity_count": effective, "normalised_hhi_percent": normalised,
        "gini_percent": gini, "net_hhi": net_hhi, "net_hhi_reason": reason,
        "top": top, "pareto": pareto, "entities": shown, "shown_count": len(shown),
        "truncated": len(shown) < len(ranked)}
    return summary, hhi
def model(start, end, limit=None):
    dims, exact = {}, {}
    for dim in DIMS: dims[dim], exact[dim] = dimension((start, end), dim, limit)
    inside = [c for c in CHARGES if start <= c[4] < end]
    most = None
    for dim in DIMS:
        if exact[dim] is not None and (most is None or exact[dim] > exact[most]): most = dim
    return {"starts_at": stamp(start), "ends_at": stamp(end), "totals": {
        "gross_cents": sum(c[3] for c in inside if c[3] > 0),
        "credits_cents": sum(-c[3] for c in inside if c[3] < 0),
        "net_cents": sum(c[3] for c in inside), "charge_count": len(inside),
        "rental_count": len({c[0] for c in inside}),
        "unattributed_cents": sum(c[3] for c in inside if not c[2])},
        "dimensions": dims, "most_concentrated_dimension": most}
def test_seeded_sweep_exact_model(store: Store) -> None:
    world(store); before = audit_count(store); rng = random.Random(20260214)
    windows = [(M(2, 1, 0), M(3, 1, 0)), (M(3, 20, 0), M(3, 21, 0)), (M(4, 1, 0), M(4, 2, 0)),
               (BASE, M(4, 1, 0)), (M(3, 1, 0), M(3, 26, 0))]
    for _ in range(160):
        start = BASE + timedelta(days=rng.randrange(96), hours=rng.choice((0, 9)))
        windows.append((start, start + timedelta(days=rng.randrange(1, 51))))
    seen: dict[str, Any] = {"truncated": 0, "no_revenue": 0, "negative": 0,
        "non_positive": 0, "unattributed": 0, "bands": set(), "most": set()}
    for start, end in windows:
        limit = rng.choice((None, 1, 2, 3, 1000))
        report = conc.concentration_report(store, start, end, limit=limit)
        assert report == model(start, end, limit), (start, end, limit)
        seen["truncated"] += any(d["truncated"] for d in report["dimensions"].values())
        seen["no_revenue"] += report["most_concentrated_dimension"] is None
        seen["most"].add(report["most_concentrated_dimension"])
        for dim in report["dimensions"].values():
            seen["bands"].add(dim["band"])
            seen["negative"] += dim["net_hhi_reason"] == "negative_entity_net"
            seen["non_positive"] += dim["net_hhi_reason"] == "non_positive_total"
            seen["unattributed"] += any(r["code"] == "unattributed"
                                         for r in dim["entities"])
    for key in ("truncated", "no_revenue", "negative", "non_positive", "unattributed"):
        assert seen[key] >= 3, (key, seen)  # sweep really reached every state
    assert len(seen["bands"]) >= 2 and len(seen["most"]) >= 2
    assert audit_count(store) == before
def test_boundaries_validation_rows_single(store: Store) -> None:
    empty = conc.concentration_report(store, M(2, 1, 0), M(3, 1, 0))
    assert empty["totals"] == {"gross_cents": 0, "credits_cents": 0, "net_cents": 0,
        "charge_count": 0, "rental_count": 0, "unattributed_cents": 0}
    assert empty["most_concentrated_dimension"] is None
    assert all(d["entity_count"] == 0 and d["band"] == "no_revenue"
               for d in empty["dimensions"].values()); assert conc.concentration_rows(empty) == []
    world(store); start, end = M(2, 1, 0), M(3, 1, 0)  # boundary charges in/out
    report = conc.concentration_report(store, start, end)
    assert report == model(start, end)
    assert conc.concentration_report(store, "2026-02-01T02:00:00+02:00",
                                     "2026-03-01T02:00:00+02:00") == report
    assert conc.concentration_report(store, start, end, limit=1000) == model(start, end, 1000)
    for dim in DIMS:
        single = conc.dimension_concentration(store, dim, start, end, limit=2)
        assert single == {"starts_at": report["starts_at"], "ends_at": report["ends_at"],
            "totals": report["totals"], **model(start, end, 2)["dimensions"][dim]}
    rows = conc.concentration_rows(report)
    assert rows == [{"dimension": dim, **row} for dim in DIMS
                    for row in report["dimensions"][dim]["entities"]]
    for foreign in ({}, {"dimensions": {}}, [], None,
                    {"dimensions": {d: {"entities": "x"} for d in DIMS}},
                    {"dimensions": {d: {"entities": [{"code": "X"}]} for d in DIMS}}):
        with raises_code(ValidationError, "bad_report"):
            conc.concentration_rows(foreign)  # type: ignore[arg-type]
    for bad_dim in ("asset", "CUSTOMER", "", None, "x" * 5000, ["customer"]):
        with raises_code(ValidationError, "bad_choice") as caught:
            conc.dimension_concentration(store, bad_dim, start, end, limit=0)  # type: ignore
        assert len(str(caught.value)) < 300
    for bad_limit in (0, -1, 1001, True, 1.5, "2", 10**5000):
        with raises_code(ValidationError, "bad_int"):  # limit judged before window
            conc.concentration_report(store, end, start, limit=bad_limit)  # type: ignore
    for args in ((end, start), (start, start), (start, datetime(2080, 1, 1, tzinfo=UTC))):
        with raises_code(ValidationError, "bad_window"):
            conc.concentration_report(store, *args)
    for bad in ("2026-02-01T09:00:00.500Z", "2026-02-01T09:00:00", "2026-02-01", "",
                "x" * 5000, 20260201, datetime(2026, 2, 1),
                *(datetime(2026, 2, 1, tzinfo=t()) for t in (OffsetlessTz, BrokenTz, WideTz)),
                datetime(2026, 2, 1, 9, 0, 0, 500000, tzinfo=UTC)):
        for args in ((bad, end), (start, bad)):
            with raises_code(ValidationError, "bad_time") as caught:
                conc.concentration_report(store, *args)  # type: ignore[arg-type]
            assert len(str(caught.value)) < 300
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys)
    opened = Store.open(db)
    cust = int(opened.fetch_one("SELECT id FROM customers", ())["id"])  # type: ignore
    asset = int(opened.fetch_one("SELECT id FROM assets", ())["id"])  # type: ignore
    insert_returned_rental(opened, 900, cust, [asset], checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-09T09:00:00Z", deposit_held_cents=0)
    insert_charge(opened, 900, "rental", 10001, "2026-02-05T09:00:00Z")
    insert_returned_rental(opened, 901, cust, [], checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-09T09:00:00Z", deposit_held_cents=0)
    insert_charge(opened, 901, "other", -999, "2026-02-06T09:00:00Z")
    expected = conc.concentration_report(opened, M(2, 1, 0), M(3, 1, 0)); opened.close()
    window = "--from 2026-02-01T00:00:00Z --to 2026-03-01T00:00:00Z".split()
    code, payload = run_cli_json(db, capsys, "report", "revenue-concentration", *window)
    assert code == 0 and payload == expected
    code, rows = run_cli_json(db, capsys, "report", "revenue-concentration-rows",
                              *window, "--limit", "1")
    assert code == 0 and rows == conc.concentration_rows(
        {**expected, "dimensions": {d: {**v, "entities": v["entities"][:1]}
                                     for d, v in expected["dimensions"].items()}})
    for extra, error in ((("--limit", "0"), "bad_int"), (("--limit", "1001"), "bad_int")):
        code, payload = run_cli_json(db, capsys, "report", "revenue-concentration",
                                     *window, *extra)
        assert code == 2 and payload["error"] == error
    code, payload = run_cli_json(db, capsys, "report", "revenue-concentration",
        "--from", "2026-03-01T00:00:00Z", "--to", "2026-02-01T00:00:00Z")
    assert code == 2 and payload["error"] == "bad_window"  # reversed window
    with pytest.raises(SystemExit) as caught:
        run_cli_json(db, capsys, "report", "revenue-concentration",
                     "--from", "junk", "--to", "2026-03-01T00:00:00Z")
    assert caught.value.code == 2
