"""Property depot growth: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702 -- packed size cap
# fmt: off
import math; import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import (OffsetlessTz, audit_count, cli_ok, insert_asset, insert_category, insert_customer, insert_depot, insert_charge, raises_code, run_cli_json, seed_cli)
from kitward import depot_growth as growth
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc
def D(m, d, h=9, y=2026): return datetime(y, m, d, h, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def present(fr):
    if fr is None: return None
    s = fr * 100; whole = (2 * abs(s.numerator) + s.denominator) // (2 * s.denominator); return (-whole if s < 0 else whole) / 100
def growth_pct(cur, prior): return present(Fraction((cur - prior) * 100, prior)) if prior > 0 else None
def share(part, whole): return present(Fraction(part * 100, whole)) if whole > 0 else None
def band(cur, prior):
    if prior == 0 and cur == 0: return "dormant"
    if prior <= 0 and cur > 0: return "new"
    if cur < 0: return "negative"
    rate = Fraction(cur - prior, prior) * 100
    for threshold, name in ((50, "surging"), (10, "growing"), (-10, "steady"), (-50, "shrinking")):
        if rate > threshold or (threshold > 0 and rate >= threshold): return name
    return "collapsing"
def annualised(cur, prior, days):
    if prior <= 0 or cur <= 0 or days < 90: return None
    rate = (cur / prior) ** (365 / float(days)) - 1; return present(Fraction(rate).limit_denominator(10**12) * 100) if math.isfinite(rate) else None
DEPOTS = [("NORTH", 1), ("SOUTH", 1), ("EAST", 0), ("WEST", 1), ("YARD", 1)]
ASSETS = [("GEN-1", 0, "available", 900000, D(6, 1, y=2025)), ("GEN-2", 0, "available", 33333, D(2, 15)),
    ("DRILL-1", 1, "available", 450000, D(6, 1, y=2025)), ("SAW-1", 1, "retired", 100000, D(6, 1, y=2025)),
    ("PUMP-1", 2, "maintenance", 200000, D(6, 1, y=2025)), ("MIX-1", 4, "lost", 50000, D(6, 1, y=2025)),
    ("NEW-1", 4, "available", 12345, D(4, 1)), ("GEN-3", 0, "maintenance", 777, D(1, 20))]
HIRES = [((0,), 0, D(1, 5), D(1, 7)), ((2,), 1, D(1, 6), D(1, 7)), ((0, 2), 0, D(2, 2), D(2, 5)), ((1,), 2, D(2, 16), D(2, 18)),
    ((4,), 1, D(2, 3), D(2, 4)), ((6,), 0, D(4, 2), D(4, 3)), ((), 1, D(2, 10), D(2, 11)), ((0, 1, 2), 2, D(3, 1), D(3, 4)),
    ((2,), 0, D(3, 15), D(3, 16)), ((5,), 1, D(2, 20), D(2, 21)), ((7,), 0, D(1, 21), D(1, 22)), ((0,), 1, D(5, 10), D(5, 12)),
    ((2,), 2, D(12, 20, y=2025), D(12, 22, y=2025)), ((4,), 0, D(3, 20), D(3, 21)), ((6,), 2, D(5, 1), D(5, 2)), ((1, 2), 1, D(4, 10), D(4, 12))]
EXTRA = [((0,), D(2, 3), D(2, 6), "confirmed"), ((0,), D(2, 4), D(2, 4, 21), "confirmed"), ((2,), D(2, 2), D(2, 9), "draft"),
    ((1,), D(3, 2), D(3, 3), "cancelled"), ((4,), D(1, 10), D(1, 12), "confirmed"), ((6,), D(3, 25), D(3, 27), "confirmed"),
    ((0, 2), D(4, 20), D(4, 22), "expired"), ((7,), D(2, 1), D(2, 28), "confirmed")]
CHARGES = [(0, 20000, D(1, 5)), (1, 10000, D(1, 6)), (2, 30001, D(2, 2)), (2, -3001, D(2, 4)), (3, 5000, D(2, 16)),
    (4, 8000, D(2, 3)), (5, 4000, D(4, 2)), (6, 777, D(2, 10)), (6, -77, D(3, 10)), (7, 10000, D(3, 1)),
    (8, 2000, D(3, 15)), (9, 3000, D(2, 20)), (10, 6000, D(1, 21)), (11, 10**12, D(5, 10)), (12, 9000, D(12, 20, y=2025)),
    (13, -9000, D(3, 20)), (14, 1000, D(5, 1)), (15, 7001, D(4, 10)), (0, 0, D(2, 1)), (1, -15000, D(3, 5)),
    (3, 45000, D(4, 15)), (8, 60000, D(5, 15))]
def seed(store):
    depots = [insert_depot(store, c, name=f"{c.title()} depot", active=a) for c, a in DEPOTS]
    category = insert_category(store, "POWER"); customers = [insert_customer(store, f"CUST-{i + 1}") for i in range(3)]
    assets = [insert_asset(store, c, depots[d], category, status=s, replacement_cents=r) for c, d, s, r, _ in ASSETS]
    rentals = []
    with store.transaction():
        ex = store.connection.execute
        for asset, (_, _, _, _, created) in zip(assets, ASSETS, strict=True):
            ex("UPDATE assets SET created_at = ? WHERE id = ?", (stamp(created), asset))
        def reservation(lines, customer, starts, ends, status):
            rid = int(ex("INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, ?, 0, 0, ?)",
                (customers[customer], stamp(starts), stamp(ends), status, stamp(starts))).lastrowid)
            for line in lines: ex("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 0)", (rid, assets[line]))
            return rid
        for lines, customer, out, due in HIRES:
            rid = reservation(lines, customer, out, due, "fulfilled")
            rentals.append(int(ex("INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)",
                (rid, stamp(out), stamp(due), stamp(due), stamp(out))).lastrowid))
        for lines, starts, ends, status in EXTRA: reservation(lines, 0, starts, ends, status)
    for rental, amount, at in CHARGES: insert_charge(store, rentals[rental], "rental", amount, stamp(at))
    return store
def merged(intervals):
    total = 0; current = None
    for lo, hi in sorted(intervals):
        if current is None or lo > current[1]:
            if current: total += int((current[1] - current[0]).total_seconds())
            current = [lo, hi]
        else: current[1] = max(current[1], hi)
    if current: total += int((current[1] - current[0]).total_seconds())
    return total
def model(start, end, limit=None):
    prior_start = start - (end - start); bounds = [(prior_start, start), (start, end)]
    days = Fraction(int((end - start).total_seconds()), 86400)
    gross = [[0, 0] for _ in DEPOTS]; credits = [[0, 0] for _ in DEPOTS]; unattributed = [[0, 0], [0, 0]]
    months = {}; cursor = prior_start.replace(day=1, hour=0, minute=0, second=0)
    while cursor < end:
        months[cursor.strftime("%Y-%m")] = [0, 0, 0]; cursor = (cursor + timedelta(days=32)).replace(day=1)
    for rental, amount, at in CHARGES:
        if not prior_start <= at < end: continue
        period = 0 if at < start else 1; bucket = months[at.strftime("%Y-%m")]
        bucket[0 if amount > 0 else 1] += abs(amount); bucket[2] += 1
        lines = sorted((DEPOTS[ASSETS[line][1]][0], ASSETS[line][0], ASSETS[line][1]) for line in HIRES[rental][0])
        if not lines: unattributed[0 if amount > 0 else 1][period] += abs(amount); continue
        part = abs(amount) // len(lines); part = -part if amount < 0 else part; remainder = amount - part * len(lines)
        for index, (_, _, depot) in enumerate(lines):
            value = part + (remainder if index == 0 else 0)
            (gross if value > 0 else credits)[depot][period] += abs(value)
    booked = [[{}, {}] for _ in DEPOTS]  # depot -> period -> asset -> intervals
    reservations = [(lines, out, due, "fulfilled") for lines, _, out, due in HIRES] + EXTRA
    for lines, starts, ends, status in reservations:
        if status not in ("confirmed", "fulfilled"): continue
        for line in lines:
            for period, (lo, hi) in enumerate(bounds):
                clipped = (max(starts, lo), min(ends, hi))
                if clipped[1] > clipped[0]: booked[ASSETS[line][1]][period].setdefault(line, []).append(clipped)
    hires = [[set(), set()] for _ in DEPOTS]; custs = [[set(), set()] for _ in DEPOTS]
    distinct_hires = [set(), set()]; distinct_custs = [set(), set()]
    for index, (lines, customer, out, _) in enumerate(HIRES):
        if not prior_start <= out < end: continue
        period = 0 if out < start else 1; distinct_hires[period].add(index); distinct_custs[period].add(customer)
        for depot in {ASSETS[line][1] for line in lines}: hires[depot][period].add(index); custs[depot][period].add(customer)
    fleet = [[[0, 0], [0, 0]] for _ in DEPOTS]; unrentable = [0] * len(DEPOTS)
    for _, depot, status, replacement, created in ASSETS:
        if status not in ("available", "maintenance"): unrentable[depot] += 1; continue
        for period, (_, hi) in enumerate(bounds):
            if created < hi: fleet[depot][period][0] += 1; fleet[depot][period][1] += replacement
    net = [[gross[d][p] - credits[d][p] for p in (0, 1)] for d in range(len(DEPOTS))]
    totals_net = [sum(net[d][p] for d in range(len(DEPOTS))) + unattributed[0][p] - unattributed[1][p] for p in (0, 1)]
    change_total = totals_net[1] - totals_net[0]; entries = []
    for d, (code, active) in enumerate(DEPOTS):
        seconds = [sum(merged(v) for v in booked[d][p].values()) for p in (0, 1)]; change = net[d][1] - net[d][0]
        reasons = ((not active, "inactive"), (fleet[d][1][0] == 0, "no_fleet"), (net[d][0] <= 0 < net[d][1], "new_revenue"),
            (change < 0, "revenue_declining"), (fleet[d][1][0] > fleet[d][0][0], "fleet_growing"),
            (seconds[1] == 0 and fleet[d][1][0] > 0, "no_bookings"))
        entries.append({"depot_code": code, "depot_name": f"{code.title()} depot", "active": bool(active), "band": band(net[d][1], net[d][0]),
            "gross_cents": gross[d][1], "credits_cents": credits[d][1], "net_cents": net[d][1], "prior_gross_cents": gross[d][0],
            "prior_credits_cents": credits[d][0], "prior_net_cents": net[d][0], "net_change_cents": change,
            "net_growth_percent": growth_pct(net[d][1], net[d][0]), "annualised_growth_percent": annualised(net[d][1], net[d][0], days),
            "contribution_percent": present(Fraction(change * 100, change_total)) if change_total else None,
            "revenue_share_percent": share(net[d][1], totals_net[1]), "prior_revenue_share_percent": share(net[d][0], totals_net[0]),
            "share_change_points": present(Fraction(net[d][1] * 100, totals_net[1]) - Fraction(net[d][0] * 100, totals_net[0]))
                if totals_net[0] > 0 and totals_net[1] > 0 else None,
            "booked_seconds": seconds[1], "booked_days": present(Fraction(seconds[1], 86400)),
            "prior_booked_seconds": seconds[0], "prior_booked_days": present(Fraction(seconds[0], 86400)),
            "booked_growth_percent": growth_pct(seconds[1], seconds[0]), "hires": len(hires[d][1]), "prior_hires": len(hires[d][0]),
            "customers": len(custs[d][1]), "prior_customers": len(custs[d][0]), "rentable_asset_count": fleet[d][1][0],
            "prior_rentable_asset_count": fleet[d][0][0], "fleet_change": fleet[d][1][0] - fleet[d][0][0],
            "fleet_growth_percent": growth_pct(fleet[d][1][0], fleet[d][0][0]), "replacement_cents": fleet[d][1][1],
            "prior_replacement_cents": fleet[d][0][1], "unrentable_asset_count": unrentable[d],
            "revenue_per_asset_cents": present(Fraction(net[d][1], fleet[d][1][0])) if fleet[d][1][0] else None,
            "prior_revenue_per_asset_cents": present(Fraction(net[d][0], fleet[d][0][0])) if fleet[d][0][0] else None,
            "reasons": [name for flagged, name in reasons if flagged]})
    entries.sort(key=lambda e: (-e["net_change_cents"], -e["net_cents"], e["depot_code"]))
    for rank, entry in enumerate(entries, 1): entry["rank"] = rank
    totals = {"depot_count": len(entries), "gross_cents": sum(e["gross_cents"] for e in entries) + unattributed[0][1],
        "credits_cents": sum(e["credits_cents"] for e in entries) + unattributed[1][1], "net_cents": totals_net[1],
        "prior_gross_cents": sum(e["prior_gross_cents"] for e in entries) + unattributed[0][0],
        "prior_credits_cents": sum(e["prior_credits_cents"] for e in entries) + unattributed[1][0], "prior_net_cents": totals_net[0],
        "net_change_cents": change_total, "net_growth_percent": growth_pct(totals_net[1], totals_net[0]),
        "annualised_growth_percent": annualised(totals_net[1], totals_net[0], days),
        "unattributed_net_cents": unattributed[0][1] - unattributed[1][1],
        "prior_unattributed_net_cents": unattributed[0][0] - unattributed[1][0],
        "booked_seconds": sum(e["booked_seconds"] for e in entries), "prior_booked_seconds": sum(e["prior_booked_seconds"] for e in entries),
        "distinct_hires": len(distinct_hires[1]), "prior_distinct_hires": len(distinct_hires[0]),
        "distinct_customers": len(distinct_custs[1]), "prior_distinct_customers": len(distinct_custs[0]),
        "rentable_asset_count": sum(e["rentable_asset_count"] for e in entries),
        "prior_rentable_asset_count": sum(e["prior_rentable_asset_count"] for e in entries),
        "fastest_growing_depot_code": entries[0]["depot_code"] if entries else None,
        "band_counts": {name: sum(1 for e in entries if e["band"] == name) for name in
            ("surging", "growing", "steady", "shrinking", "collapsing", "new", "negative", "dormant")}}
    return {"starts_at": stamp(start), "ends_at": stamp(end), "prior_starts_at": stamp(prior_start), "prior_ends_at": stamp(start),
        "window_days": present(days), "depots": entries[:limit] if limit is not None else entries, "totals": totals,
        "by_month": [{"month": name, "gross_cents": v[0], "credits_cents": v[1], "net_cents": v[0] - v[1], "charge_count": v[2]}
            for name, v in sorted(months.items())]}
def test_seeded_sweep_exact_model(store: Store) -> None:
    seed(store); before = audit_count(store); rng = random.Random(20260214)
    fixed = [(D(2, 1), D(3, 1)), (D(3, 1), D(3, 29)), (D(1, 1), D(4, 1)), (D(4, 1), D(5, 20)), (D(6, 1), D(6, 8)),
        (D(12, 15, y=2025), D(1, 15)), (D(2, 2), D(2, 3)), (D(1, 1), D(1, 1, y=2027))]
    cases = [(s, e, limit) for (s, e), limit in zip(fixed, (None, 1, None, 2, None, 1000, None, None), strict=True)]
    for _ in range(160):
        start = D(12, 15, y=2025) + timedelta(days=rng.randrange(170), hours=rng.choice((0, 1, 7, 23)))
        cases.append((start, start + timedelta(days=rng.choice((1, 3, 7, 14, 28, 45, 90, 120)), hours=rng.choice((0, 3, 11))),
            rng.choice((None, 1, 2, 3, 1000))))
    bands: set[str] = set(); reasons: set[str] = set()
    cnt = dict.fromkeys(("truncated", "annualised", "share_none", "unattributed", "negative_net", "fleet_growing", "empty_months"), 0)
    for start, end, limit in cases:
        expected = model(start, end, limit)
        assert growth.growth_report(store, start, end, limit=limit) == expected
        bands.update(e["band"] for e in expected["depots"]); reasons.update(x for e in expected["depots"] for x in e["reasons"])
        cnt["truncated"] += limit is not None and limit < len(DEPOTS)
        cnt["annualised"] += expected["totals"]["annualised_growth_percent"] is not None
        cnt["share_none"] += any(e["revenue_share_percent"] is None for e in expected["depots"])
        cnt["unattributed"] += expected["totals"]["unattributed_net_cents"] != 0 or expected["totals"]["prior_unattributed_net_cents"] != 0
        cnt["negative_net"] += any(e["net_cents"] < 0 for e in expected["depots"])
        cnt["fleet_growing"] += any(e["fleet_change"] > 0 for e in expected["depots"])
        cnt["empty_months"] += any(m["charge_count"] == 0 for m in expected["by_month"])
    assert audit_count(store) == before
    assert {"surging", "growing", "steady", "shrinking", "collapsing", "new", "negative", "dormant"} <= bands, bands
    assert {"inactive", "no_fleet", "new_revenue", "revenue_declining", "fleet_growing", "no_bookings"} <= reasons, reasons; assert all(value >= 3 for value in cnt.values()), cnt
def test_boundaries_validation_rows_single(store: Store) -> None:
    empty = growth.growth_report(store, D(2, 1), D(3, 1))
    assert empty["depots"] == [] and empty["totals"]["depot_count"] == 0 and empty["totals"]["net_cents"] == 0
    assert empty["totals"]["fastest_growing_depot_code"] is None and empty["totals"]["net_growth_percent"] is None
    assert [m["month"] for m in empty["by_month"]] == ["2026-01", "2026-02", "2026-03"]; seed(store); start, end = D(2, 1), D(3, 29); expected = model(start, end)
    for starts, ends in (("2026-02-01T11:00:00+02:00", stamp(end)), (stamp(start).lower(), stamp(end)),
            (f"  {stamp(start)}  ", stamp(end)), (start.astimezone(timezone(timedelta(hours=-5))), end)):
        assert growth.growth_report(store, starts, ends) == expected
    assert growth.growth_report(store, start, start + timedelta(days=3660)) == model(start, start + timedelta(days=3660))
    with raises_code(ValidationError, "bad_window"): growth.growth_report(store, start, start + timedelta(days=3661))
    with raises_code(ValidationError, "bad_window"):  # prior window before year 1
        growth.growth_report(store, datetime(1, 1, 10, tzinfo=UTC), datetime(1, 2, 9, tzinfo=UTC))
    keys = ("rank", "depot_code", "band", "net_cents", "prior_net_cents", "net_change_cents", "net_growth_percent",
        "contribution_percent", "revenue_share_percent", "booked_days", "prior_booked_days", "hires", "prior_hires",
        "rentable_asset_count", "prior_rentable_asset_count")
    rows = growth.growth_rows(expected); assert rows == [{key: e[key] for key in keys} | {"reasons": ";".join(e["reasons"])} for e in expected["depots"]]
    for foreign in ({}, {"depots": "x"}, {"depots": [42]}, [], {"depots": [{"name": "x"}]}):
        with raises_code(ValidationError, "bad_report"): growth.growth_rows(foreign)  # type: ignore[arg-type]
    for entry in expected["depots"]:
        assert growth.depot_growth(store, f"  {entry['depot_code']}  ", start, end) == {
            "starts_at": stamp(start), "ends_at": stamp(end), "prior_starts_at": expected["prior_starts_at"],
            "depot": entry, "totals": expected["totals"]}
    # Precedence: limit, then starts, then ends, then window order.
    with raises_code(ValidationError, "bad_int"): growth.growth_report(store, "junk", end, limit=0)
    with raises_code(ValidationError, "bad_time"): growth.growth_report(store, "junk", "also junk")
    with raises_code(ValidationError, "bad_window"): growth.growth_report(store, end, start)
    for args, error, code in ((("bad code!", end, start), ValidationError, "bad_code"),
            (("NOWHERE", end, start), ValidationError, "bad_window"), (("north", start, end), NotFoundError, "depot_not_found")):
        with raises_code(error, code): growth.depot_growth(store, *args)
    for bad_limit in (0, -1, 1001, True, 1.5, "2", 10**5000):
        with raises_code(ValidationError, "bad_int"): growth.growth_report(store, start, end, limit=bad_limit)  # type: ignore[arg-type]
    for args in ((end, start), (start, start)):
        with raises_code(ValidationError, "bad_window"): growth.growth_report(store, *args)
    bad_instants = ("2026-02-01T09:00:00.500Z", "2026-02-01T09:00:00", "2026-02-01", "", "x" * 5000, None, 7,
        b"2026-02-01T09:00:00Z", start.replace(microsecond=1), start.replace(tzinfo=None), start.replace(tzinfo=OffsetlessTz()))
    for bad in bad_instants:
        for args in ((bad, end), (start, bad)):
            with raises_code(ValidationError, "bad_time") as caught: growth.growth_report(store, *args)  # type: ignore[arg-type]
            assert len(str(caught.value)) < 300
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys)
    cli_ok(db, capsys, "depot", "add", "--code", "EAST", "--name", "East depot")
    cli_ok(db, capsys, "asset", "add", "--code", "GEN-1", "--name", "Generator", "--category", "TOOLS",
        "--depot", "EAST", "--daily-rate", "100.00", "--deposit", "500.00", "--replacement", "9000.00")
    opened = Store.open(db)
    with opened.transaction():
        ex = opened.connection.execute
        for rid, out, due, amount in ((1, D(1, 10), D(1, 12), 10000), (2, D(2, 10), D(2, 13), 30001), (3, D(2, 15), D(2, 16), -2000)):
            ex("INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, quoted_cents, deposit_cents, created_at) VALUES (?, 1, ?, ?, 'fulfilled', 0, 0, ?)",
                (rid, stamp(out), stamp(due), stamp(out)))
            for asset in ((1,) if rid == 1 else (1, 2) if rid == 2 else (2,)):
                ex("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 0)", (rid, asset))
            ex("INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, 'returned', 0, ?)",
                (rid, rid, stamp(out), stamp(due), stamp(due), stamp(out)))
            ex("INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, 'rental', ?, ?)", (rid, amount, stamp(out)))
    expected = growth.growth_report(opened, D(2, 1), D(3, 1)); opened.close(); args = ("report", "depot-growth", "--from", stamp(D(2, 1)), "--to", stamp(D(3, 1)))
    code, payload = run_cli_json(db, capsys, *args); assert (code, payload) == (0, expected)
    code, payload = run_cli_json(db, capsys, "report", "depot-growth-rows", "--from",
        "2026-02-01T11:00:00+02:00", "--to", stamp(D(3, 1)), "--limit", "1")
    assert code == 0 and payload == growth.growth_rows({**expected, "depots": expected["depots"][:1]})
    code, payload = run_cli_json(db, capsys, *args, "--limit", "0"); assert code == 2 and payload["error"] == "bad_int"
    code, payload = run_cli_json(db, capsys, "report", "depot-growth", "--from", stamp(D(3, 1)), "--to", stamp(D(2, 1)))
    assert code == 2 and payload["error"] == "bad_window"
    with pytest.raises(SystemExit) as caught: run_cli_json(db, capsys, "report", "depot-growth", "--from", "junk", "--to", stamp(D(3, 1)))
    assert caught.value.code == 2
