"""Property depot profitability: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import (OffsetlessTz, audit_count, cli_ok, insert_asset, insert_category, insert_customer, insert_depot,
    insert_charge, insert_maintenance_order, insert_payment, insert_returned_rental, raises_code, run_cli_json, seed_cli)
from kitward import depot_profitability as dp
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc
def D(m, d, h=9, y=2026): return datetime(y, m, d, h, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def present(fr):
    if fr is None: return None
    s = fr * 100; whole = (2 * abs(s.numerator) + s.denominator) // (2 * s.denominator); return (-whole if s < 0 else whole) / 100  # half away, 2dp
def pct(part, total): return present(Fraction(part * 100, total)) if total > 0 else None
def band(net, econ):
    if net <= 0: return "no_revenue"
    margin = Fraction(econ, net)
    return "strong" if margin >= Fraction(1, 4) else "healthy" if margin >= Fraction(1, 10) else "thin" if margin > 0 else "break_even" if margin == 0 else "loss_making"
DEPOTS = [("NORTH", 1), ("SOUTH", 1), ("EAST", 0), ("WEST", 1), ("YARD", 1)]
ASSETS = [("GEN-1", 0, "available", 3650000, D(6, 1, y=2025)), ("GEN-2", 0, "maintenance", 1825000, D(2, 15)), ("DRILL-1", 1, "available", 730000, D(6, 1, y=2025)),
    ("SAW-1", 1, "retired", 100000, D(6, 1, y=2025)), ("PUMP-1", 2, "maintenance", 200000, D(6, 1, y=2025)), ("MIX-1", 4, "lost", 50000, D(6, 1, y=2025)), ("NEW-1", 4, "available", 12345, D(4, 1)), ("GEN-3", 0, "available", 777, D(1, 20)), ("ZERO-1", 3, "available", 0, D(6, 1, y=2025))]
HIRES = [((0,), D(1, 5), D(1, 7)), ((2,), D(1, 6), D(1, 7)), ((0, 2), D(2, 2), D(2, 5)), ((1,), D(2, 16), D(2, 18)), ((4,), D(2, 3), D(2, 4)),
    ((6,), D(4, 2), D(4, 3)), ((), D(2, 10), D(2, 11)), ((0, 1, 2), D(3, 1), D(3, 4)), ((2,), D(3, 15), D(3, 16)), ((5,), D(2, 20), D(2, 21)),
    ((7,), D(1, 21), D(1, 22)), ((0,), D(5, 10), D(5, 12)), ((2,), D(12, 20, y=2025), D(12, 22, y=2025)), ((4,), D(3, 20), D(3, 21)), ((6,), D(5, 1), D(5, 2)), ((1, 2), D(4, 10), D(4, 12)), ((3,), D(2, 20), D(2, 21)), ((8,), D(2, 5), D(2, 6))]
EXTRA = [((0,), D(2, 3), D(2, 6), "confirmed"), ((0,), D(2, 4), D(2, 4, 21), "confirmed"), ((2,), D(2, 2), D(2, 9), "draft"),
    ((1,), D(3, 2), D(3, 3), "cancelled"), ((4,), D(1, 10), D(1, 12), "confirmed"), ((6,), D(3, 25), D(3, 27), "confirmed"), ((0, 2), D(4, 20), D(4, 22), "expired"), ((7,), D(2, 1), D(2, 28), "confirmed")]
CHARGES = [(0, 20000, D(1, 5)), (1, 10000, D(1, 6)), (2, 30001, D(2, 2)), (2, -3001, D(2, 4)), (3, 5000, D(2, 16)), (4, 8000, D(2, 3)),
    (5, 4000, D(4, 2)), (6, 777, D(2, 10)), (6, -77, D(3, 10)), (7, 10000, D(3, 1)), (8, 2000, D(3, 15)), (9, 3000, D(2, 20)),
    (10, 6000, D(1, 21)), (11, 10**12, D(5, 10)), (12, 9000, D(12, 20, y=2025)), (13, -9000, D(3, 20)), (14, 1000, D(5, 1)),
    (15, 7001, D(4, 10)), (0, 0, D(2, 1)), (1, -15000, D(3, 5)), (3, 45000, D(4, 15)), (8, 60000, D(5, 15)), (16, 3333, D(2, 20)), (17, 2500, D(2, 5)), (6, -2000, D(2, 12)), (2, 1, D(2, 3)), (7, -1, D(3, 2))]
MAINT = [(0, D(2, 5), "done", 10000), (1, D(2, 6), "scheduled", 7000), (2, D(2, 7), "done", 20000), (2, D(3, 10), "in_progress", 3000),
    (3, D(2, 8), "done", 4000), (4, D(1, 10), "done", 1500), (6, D(4, 5), "done", 500), (0, D(1, 15), "done", 5000), (5, D(2, 9), "cancelled", 9999), (7, D(2, 20), "done", 100), (8, D(2, 6), "scheduled", 250), (2, D(12, 21, y=2025), "done", 6000)]
WRITEOFFS = [(2, 8000, D(2, 15)), (1, 2000, D(1, 20)), (None, 1500, D(3, 12)), (11, 5000, D(5, 11))]
def seed(store):
    depots = [insert_depot(store, c, name=f"{c.title()} depot", active=a) for c, a in DEPOTS]; category = insert_category(store, "POWER")
    customers = [insert_customer(store, f"CUST-{i + 1}") for i in range(3)]; assets = [insert_asset(store, c, depots[d], category, status=s, replacement_cents=r) for c, d, s, r, _ in ASSETS]
    with store.transaction():
        ex = store.connection.execute
        for asset, (_, _, _, _, created) in zip(assets, ASSETS, strict=True): ex("UPDATE assets SET created_at = ? WHERE id = ?", (stamp(created), asset))  # registration instants
    for index, (lines, out, due) in enumerate(HIRES, 1):
        insert_returned_rental(store, index, customers[index % 3], [assets[line] for line in lines], checked_out_at=stamp(out), due_at=stamp(due), deposit_held_cents=0)
    with store.transaction():
        ex = store.connection.execute
        for lines, starts, ends, status in EXTRA:
            rid = int(ex("INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, ?, 0, 0, ?)",
                (customers[0], stamp(starts), stamp(ends), status, stamp(starts))).lastrowid)
            for line in lines: ex("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 0)", (rid, assets[line]))
    for rental, amount, at in CHARGES: insert_charge(store, rental + 1, "rental", amount, stamp(at))
    for asset, starts, status, cost in MAINT: insert_maintenance_order(store, assets[asset], stamp(starts), status, cost, ends_at=stamp(starts + timedelta(days=1)))
    for rental, amount, at in WRITEOFFS:
        if rental is None:
            with store.transaction() as conn: conn.execute("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, created_at) VALUES (?, NULL, 'writeoff', ?, ?)", (customers[0], amount, stamp(at)))
        else: insert_payment(store, customers[0], rental + 1, "writeoff", amount, stamp(at))
    insert_payment(store, customers[1], 3, "payment", 99999, stamp(D(2, 15))); return store  # ordinary cash is not profit
def blank(code, name, active):
    return {"depot_code": code, "name": name, "active": active, "gross": 0, "credits": 0, "net": 0, "charges": set(), "rentals": set(),
        "done": 0, "done_orders": 0, "committed": 0, "committed_orders": 0, "writeoff": 0, "writeoff_count": 0, "assets": 0,
        "replacement": 0, "excluded": 0, "excluded_cents": 0, "exposure": 0, "booked": 0, "wear": 0}
def raw(start, end, life):
    rows = {code: blank(code, f"{code.title()} depot", bool(active)) for code, active in DEPOTS}
    for index, (rental, amount, at) in enumerate(CHARGES):
        if not start <= at < end: continue
        lines = sorted((DEPOTS[ASSETS[line][1]][0], ASSETS[line][0]) for line in HIRES[rental][0])
        if lines:
            part = abs(amount) // len(lines); part = -part if amount < 0 else part; remainder = amount - part * len(lines)
            allocations = [(code, part + (remainder if i == 0 else 0)) for i, (code, _) in enumerate(lines)]
        else: allocations = [("unattributed", amount)]
        for code, cents in allocations:
            row = rows.setdefault(code, blank(code, "Unattributed", None)); row["net"] += cents
            if cents: row["gross" if cents > 0 else "credits"] += abs(cents)
            row["charges"].add(index); row["rentals"].add(rental)  # distinct touching counts
    for asset, starts, status, cost in MAINT:
        if status == "cancelled" or not start <= starts < end: continue
        row = rows[DEPOTS[ASSETS[asset][1]][0]]; key = "done" if status == "done" else "committed"; row[key] += cost; row[f"{key}_orders"] += 1
    writeoff = sum(amount for _, amount, at in WRITEOFFS if start <= at < end); count = sum(1 for _, _, at in WRITEOFFS if start <= at < end)
    if writeoff > 0: rows.setdefault("unattributed", blank("unattributed", "Unattributed", None))
    if "unattributed" in rows: rows["unattributed"]["writeoff"], rows["unattributed"]["writeoff_count"] = writeoff, count  # write-offs sit unattributed
    for _code, depot, status, replacement, created in ASSETS:
        row = rows[DEPOTS[depot][0]]
        if status not in ("available", "maintenance"): row["excluded"] += 1; row["excluded_cents"] += replacement; continue
        exposure = max(0, int((end - max(start, created)).total_seconds()))
        row["assets"] += 1; row["replacement"] += replacement; row["exposure"] += exposure; row["wear"] += replacement * exposure
    spans: dict[int, list] = {}
    for lines, starts, ends, status in [(h[0], h[1], h[2], "fulfilled") for h in HIRES] + EXTRA:
        if status not in ("confirmed", "fulfilled"): continue
        for line in lines:
            if ASSETS[line][2] not in ("available", "maintenance"): continue
            clipped = (max(start, ASSETS[line][4], starts), min(end, ends))
            if clipped[1] > clipped[0]: spans.setdefault(line, []).append(clipped)  # booked clips to registration
    for line, intervals in spans.items():
        total, current = 0, None
        for lo, hi in sorted(intervals):
            if current is None or lo > current[1]:
                if current: total += int((current[1] - current[0]).total_seconds())
                current = [lo, hi]
            else: current[1] = max(current[1], hi)
        if current: total += int((current[1] - current[0]).total_seconds())
        rows[DEPOTS[ASSETS[line][1]][0]]["booked"] += total
    for row in rows.values():
        wear = Fraction(row.pop("wear"), life * 365 * 86400); row["depreciation"] = (2 * wear.numerator + wear.denominator) // (2 * wear.denominator)
    return rows  # wear rounded half-up once per depot
def economic(row): return row["net"] - row["done"] - row["writeoff"] - row["depreciation"]
def entry(row, prior, seconds, fleet_net, fleet_econ):
    gross, credits, net = row["gross"], row["credits"], row["net"]; gross_profit = net - row["done"]
    operating, econ = gross_profit - row["writeoff"], economic(row); break_even = row["done"] + row["writeoff"] + row["depreciation"]
    shortfall = max(0, break_even - net); p_net = prior["net"] if prior else 0; p_maint = prior["done"] if prior else 0
    p_econ = economic(prior) if prior else 0; p_depr = prior["depreciation"] if prior else 0
    margin = Fraction(econ, net) if net > 0 else None; p_margin = Fraction(p_econ, p_net) if p_net > 0 else None
    checks = [(row["active"] is False, "inactive_depot"), (net <= 0 and row["replacement"] > 0, "capital_without_revenue"), (econ < 0, "economic_loss"),
        (net > 0 and row["done"] * 4 > net, "maintenance_heavy"), (gross > 0 and credits * 10 > gross, "credits_heavy"),
        (row["depreciation"] > gross_profit > 0, "wear_exceeds_gross_profit"), (row["exposure"] > 0 and row["booked"] * 10 < row["exposure"] * 3, "low_utilization"),
        (row["writeoff"] > 0, "writeoffs_present")]
    return {"depot_code": row["depot_code"], "name": row["name"], "active": row["active"], "gross_billed_revenue_cents": gross, "credits_cents": credits,
        "net_revenue_cents": net, "charge_count": len(row["charges"]), "rental_count": len(row["rentals"]), "share_of_net_revenue_percent": pct(net, fleet_net),
        "maintenance_cost_cents": row["done"], "maintenance_orders": row["done_orders"], "committed_maintenance_cents": row["committed"],
        "committed_maintenance_orders": row["committed_orders"], "gross_profit_cents": gross_profit, "gross_margin_percent": pct(gross_profit, net),
        "writeoff_cents": row["writeoff"], "writeoff_count": row["writeoff_count"], "operating_profit_cents": operating,
        "operating_margin_percent": pct(operating, net), "depreciation_cents": row["depreciation"], "economic_profit_cents": econ,
        "economic_margin_percent": present(margin * 100) if margin is not None else None, "share_of_economic_profit_percent": pct(econ, fleet_econ),
        "fleet_asset_count": row["assets"], "fleet_replacement_cents": row["replacement"], "excluded_asset_count": row["excluded"],
        "excluded_replacement_cents": row["excluded_cents"], "exposure_asset_days": present(Fraction(row["exposure"], 86400)),
        "booked_asset_days": present(Fraction(row["booked"], 86400)), "utilization_percent": pct(row["booked"], row["exposure"]),
        "net_revenue_per_asset_cents": present(Fraction(net, row["assets"])) if row["assets"] else None,
        "economic_profit_per_asset_cents": present(Fraction(econ, row["assets"])) if row["assets"] else None,
        "economic_profit_per_booked_day_cents": present(Fraction(econ * 86400, row["booked"])) if row["booked"] else None, "return_on_fleet_capital_percent": pct(econ, row["replacement"]),
        "annualised_return_percent": present(Fraction(econ * 100 * 365 * 86400, row["replacement"] * seconds)) if row["replacement"] > 0 else None,
        "break_even_net_revenue_cents": break_even, "break_even_shortfall_cents": shortfall,
        "required_uplift_percent": pct(shortfall, net) if shortfall else 0.0, "band": band(net, econ), "reasons": [n for a, n in checks if a],
        "prior": {"net_revenue_cents": p_net, "maintenance_cost_cents": p_maint, "gross_profit_cents": p_net - p_maint, "depreciation_cents": p_depr,
            "economic_profit_cents": p_econ, "economic_margin_percent": present(p_margin * 100) if p_margin is not None else None},
        "net_revenue_change_cents": net - p_net, "net_revenue_change_percent": pct(net - p_net, p_net), "economic_profit_change_cents": econ - p_econ,
        "margin_change_points": present((margin - p_margin) * 100) if margin is not None and p_margin is not None else None}
SUM_FIELDS = ("gross_billed_revenue_cents", "credits_cents", "net_revenue_cents", "charge_count", "maintenance_cost_cents", "maintenance_orders",
    "committed_maintenance_cents", "gross_profit_cents", "writeoff_cents", "writeoff_count", "operating_profit_cents", "depreciation_cents",
    "economic_profit_cents", "fleet_asset_count", "fleet_replacement_cents", "excluded_asset_count", "excluded_replacement_cents", "break_even_net_revenue_cents", "break_even_shortfall_cents")
def model(start, end, life=10, limit=None):
    prior_start = start - (end - start); current, prior = raw(start, end, life), raw(prior_start, start, life); seconds = int((end - start).total_seconds())
    fleet_net = sum(r["net"] for r in current.values()); fleet_econ = sum(economic(r) for r in current.values())
    entries = [entry(r, prior.get(code), seconds, fleet_net, fleet_econ) for code, r in current.items()]
    ranked = sorted(entries, key=lambda e: (-e["economic_profit_cents"], -e["net_revenue_cents"], e["depot_code"]))
    for rank, item in enumerate(ranked, 1): item["rank"] = rank
    selected = ranked[:limit] if limit is not None and len(ranked) > limit else ranked  # limit caps list only
    def total(field): return sum(e[field] for e in entries)
    net, econ, operating = total("net_revenue_cents"), total("economic_profit_cents"), total("operating_profit_cents")
    p_net = sum(e["prior"]["net_revenue_cents"] for e in entries); p_econ = sum(e["prior"]["economic_profit_cents"] for e in entries)
    real = [e for e in entries if e["depot_code"] != "unattributed"]; real_ranked = [e for e in ranked if e["depot_code"] != "unattributed"]
    flags = (["no_revenue"] if total("gross_billed_revenue_cents") == 0 else []) + (["operating_loss"] if operating < 0 else []) + \
        (["economic_loss"] if econ < 0 else []) + (["writeoffs_present"] if total("writeoff_cents") > 0 else [])
    totals = {field: total(field) for field in SUM_FIELDS}
    totals.update({"gross_margin_percent": pct(total("gross_profit_cents"), net), "operating_margin_percent": pct(operating, net),
        "economic_margin_percent": pct(econ, net), "return_on_fleet_capital_percent": pct(econ, total("fleet_replacement_cents")), "depot_count": len(real),
        "profitable_depot_count": sum(e["economic_profit_cents"] > 0 for e in real), "loss_making_depot_count": sum(e["economic_profit_cents"] < 0 for e in real),
        "best_depot_code": real_ranked[0]["depot_code"] if real_ranked else None, "worst_depot_code": real_ranked[-1]["depot_code"] if real_ranked else None,
        "prior_net_revenue_cents": p_net, "prior_economic_profit_cents": p_econ, "net_revenue_change_cents": net - p_net,
        "net_revenue_change_percent": pct(net - p_net, p_net), "economic_profit_change_cents": econ - p_econ})
    return {"starts_at": stamp(start), "ends_at": stamp(end), "prior_starts_at": stamp(prior_start), "life_years": life, "band": band(net, econ),
        "flags": flags, "depots": selected, "depot_count": len(selected), "truncated": limit is not None and len(ranked) > limit, "totals": totals}
def test_seeded_sweep_exact_model(store: Store) -> None:
    seed(store); before = audit_count(store); rng = random.Random(20260214)
    cases = [(D(2, 1), D(3, 1), 10, None), (D(3, 1), D(3, 29), 5, 2), (D(1, 1), D(4, 1), 1, None), (D(4, 1), D(5, 20), 100, 1),
        (D(6, 1), D(6, 8), 10, None), (D(12, 15, y=2025), D(1, 15), 10, 1000), (D(2, 2), D(2, 3), 10, None), (D(1, 1), D(1, 1, y=2027), 10, 3)]
    for _ in range(160):
        start = D(12, 15, y=2025) + timedelta(days=rng.randrange(170), hours=rng.choice((0, 1, 7, 23)))
        cases.append((start, start + timedelta(days=rng.choice((1, 3, 7, 14, 28, 45, 90, 120)), hours=rng.choice((0, 3, 11))),
            rng.choice((1, 5, 10, 100)), rng.choice((None, 1, 2, 3, 1000))))
    bands: set[str] = set(); reasons: set[str] = set(); cnt = dict.fromkeys(("truncated", "unattributed", "writeoffs", "negative_econ", "share_none", "prior_move"), 0)
    for start, end, life, limit in cases:
        expected = model(start, end, life, limit)
        assert dp.depot_profitability_report(store, start, end, life_years=life, limit=limit) == expected
        bands.update(e["band"] for e in expected["depots"]); reasons.update(x for e in expected["depots"] for x in e["reasons"])
        cnt["truncated"] += expected["truncated"]; cnt["unattributed"] += any(e["depot_code"] == "unattributed" for e in expected["depots"])
        cnt["writeoffs"] += "writeoffs_present" in expected["flags"]; cnt["negative_econ"] += any(e["economic_profit_cents"] < 0 for e in expected["depots"])
        cnt["share_none"] += any(e["share_of_net_revenue_percent"] is None for e in expected["depots"]); cnt["prior_move"] += expected["totals"]["prior_net_revenue_cents"] != 0
    assert audit_count(store) == before; assert {"strong", "healthy", "thin", "loss_making", "no_revenue"} <= bands, bands
    assert {"inactive_depot", "capital_without_revenue", "economic_loss", "maintenance_heavy", "credits_heavy",
        "wear_exceeds_gross_profit", "low_utilization", "writeoffs_present"} <= reasons, reasons; assert all(v >= 3 for v in cnt.values()), cnt
def test_boundaries_validation_rows_single(store: Store, tmp_path: Any) -> None:
    empty = dp.depot_profitability_report(store, D(2, 1), D(3, 1)); assert empty["depots"] == [] and empty["band"] == "no_revenue" and empty["flags"] == ["no_revenue"]
    assert empty["totals"]["depot_count"] == 0 and empty["totals"]["best_depot_code"] is None and dp.depot_profitability_rows(empty) == []
    bands_store = Store.open(tmp_path / "bands.db"); category = insert_category(bands_store, "POWER"); customer = insert_customer(bands_store, "CUST-1")  # margin edges
    for index, maint in enumerate((7500, 9000, 9999, 10000, 10001)):
        depot = insert_depot(bands_store, f"B{index + 1}"); asset = insert_asset(bands_store, f"A{index + 1}", depot, category, replacement_cents=0)
        insert_returned_rental(bands_store, index + 1, customer, [asset], checked_out_at=stamp(D(2, 2)), due_at=stamp(D(2, 3)), deposit_held_cents=0)
        insert_charge(bands_store, index + 1, "rental", 10000, stamp(D(2, 2)))
        insert_maintenance_order(bands_store, asset, stamp(D(2, 4)), "done", maint, ends_at=stamp(D(2, 5)))
    edge = {e["depot_code"]: (e["band"], e["economic_margin_percent"]) for e in dp.depot_profitability_report(bands_store, D(2, 1), D(3, 1))["depots"]}
    assert edge == {"B1": ("strong", 25.0), "B2": ("healthy", 10.0), "B3": ("thin", 0.01), "B4": ("break_even", 0.0), "B5": ("loss_making", -0.01)}
    bands_store.close(); seed(store); start, end = D(2, 1), D(3, 1); expected = model(start, end)
    for starts, ends in (("2026-02-01T11:00:00+02:00", stamp(end)), (stamp(start).lower(), stamp(end)), (f"  {stamp(start)}  ", stamp(end)),
            (start.astimezone(timezone(timedelta(hours=-5))), end)):
        assert dp.depot_profitability_report(store, starts, ends) == expected
    assert dp.depot_profitability_report(store, start, end, life_years=1, limit=1000) == model(start, end, 1, 1000); assert dp.depot_profitability_report(store, start, end, life_years=100, limit=1) == model(start, end, 100, 1)
    assert dp.depot_profitability_rows(expected) == [{k: v for k, v in e.items() if not isinstance(v, (dict, list))} |
        {"reasons": ",".join(e["reasons"])} | {f"prior_{k}": v for k, v in e["prior"].items()} for e in expected["depots"]]
    for foreign in ({}, {"depots": "x"}, {"depots": [{"depot_code": "NORTH"}]}, {"depots": [{"economic_profit_cents": 1}]}, []):
        with raises_code(ValidationError, "bad_report"): dp.depot_profitability_rows(foreign)  # type: ignore[arg-type]
    for item in expected["depots"]:
        assert dp.depot_profitability(store, f"  {item['depot_code']}  ", start, end) == {"starts_at": stamp(start), "ends_at": stamp(end),
            "life_years": 10, "fleet_economic_profit_cents": expected["totals"]["economic_profit_cents"], **item}
    with raises_code(NotFoundError, "depot_not_found"): dp.depot_profitability(store, "unattributed", D(6, 1), D(6, 8))
    for code, error, err_code in (("NOWHERE", NotFoundError, "depot_not_found"), ("north", NotFoundError, "depot_not_found"), ("", ValidationError, "blank"),
            ("x" * 65, ValidationError, "bad_code"), ("bad code!", ValidationError, "bad_code"), (10**5000, ValidationError, "bad_code"), (None, ValidationError, "bad_code")):
        with raises_code(error, err_code): dp.depot_profitability(store, code, start, end)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_time"): dp.depot_profitability_report(store, "junk", end, life_years=0, limit=0)  # precedence
    with raises_code(ValidationError, "bad_time"): dp.depot_profitability_report(store, start, "junk", life_years=0)
    with raises_code(ValidationError, "bad_window"): dp.depot_profitability_report(store, end, start, life_years=0)
    with raises_code(ValidationError, "bad_int") as caught: dp.depot_profitability_report(store, start, end, life_years=0, limit=0)
    assert "life_years" in str(caught.value)  # life judged before limit
    with raises_code(ValidationError, "bad_window"): dp.depot_profitability_report(store, datetime(1, 1, 10, tzinfo=UTC), datetime(1, 2, 9, tzinfo=UTC))  # prior before year 1
    with raises_code(ValidationError, "bad_window"): dp.depot_profitability_report(store, D(1, 1), D(1, 1, y=2080))  # 600-month cap
    for kwargs in ({"life_years": 0}, {"life_years": 101}, {"life_years": True}, {"life_years": 1.5}, {"life_years": "10"}, {"life_years": None},
            {"life_years": 10**5000}, {"limit": 0}, {"limit": -1}, {"limit": 1001}, {"limit": False}, {"limit": 1.5}, {"limit": "2"}, {"limit": 10**5000}):
        with raises_code(ValidationError, "bad_int"): dp.depot_profitability_report(store, start, end, **kwargs)  # type: ignore[arg-type]
    bad_instants = ("2026-02-01T09:00:00.500Z", "2026-02-01T09:00:00", "2026-02-01", "", "x" * 5000, None, 7, b"2026-02-01T09:00:00Z",
        start.replace(microsecond=1), start.replace(tzinfo=None), start.replace(tzinfo=OffsetlessTz()))
    for bad in bad_instants:
        for args in ((bad, end), (start, bad)):
            with raises_code(ValidationError, "bad_time") as caught: dp.depot_profitability_report(store, *args)  # type: ignore[arg-type]
            assert len(str(caught.value)) < 300
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys); cli_ok(db, capsys, "depot", "add", "--code", "EAST", "--name", "East depot")
    cli_ok(db, capsys, "asset", "add", "--code", "GEN-1", "--name", "Generator", "--category", "TOOLS", "--depot", "EAST",
        "--daily-rate", "100.00", "--deposit", "500.00", "--replacement", "9000.00")
    opened = Store.open(db)
    with opened.transaction():  # direct-inserted cross-depot hire, maintenance, write-off
        ex = opened.connection.execute
        for rid, out, due, amount in ((1, D(1, 10), D(1, 12), 10000), (2, D(2, 10), D(2, 13), 30001), (3, D(2, 15), D(2, 16), -2000)):
            ex("INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, quoted_cents, deposit_cents, created_at) VALUES (?, 1, ?, ?, 'fulfilled', 0, 0, ?)",
                (rid, stamp(out), stamp(due), stamp(out)))
            for asset in ((1,) if rid == 1 else (1, 2) if rid == 2 else (2,)):
                ex("INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 0)", (rid, asset))
            ex("INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, 'returned', 0, ?)",
                (rid, rid, stamp(out), stamp(due), stamp(due), stamp(out)))
            ex("INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, 'rental', ?, ?)", (rid, amount, stamp(out)))
        ex("INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, cost_cents, created_at) VALUES (1, 'service', ?, ?, 'done', 4000, ?)",
            (stamp(D(2, 5)), stamp(D(2, 6)), stamp(D(2, 5))))
        ex("INSERT INTO payments(customer_id, rental_id, kind, amount_cents, created_at) VALUES (1, 2, 'writeoff', 2500, ?)", (stamp(D(2, 20)),))
    expected = dp.depot_profitability_report(opened, D(2, 1), D(3, 1)); opened.close(); args = ("report", "depot-profitability", "--from", stamp(D(2, 1)), "--to", stamp(D(3, 1)))
    code, payload = run_cli_json(db, capsys, *args); assert (code, payload) == (0, expected); assert payload["flags"] == ["writeoffs_present"] and payload["totals"]["writeoff_cents"] == 2500
    code, payload = run_cli_json(db, capsys, "report", "depot-profitability-rows", "--from", "2026-02-01T11:00:00+02:00", "--to", stamp(D(3, 1)), "--limit", "1")
    assert code == 0 and payload == dp.depot_profitability_rows({**expected, "depots": expected["depots"][:1]})
    for extra in (("--limit", "0"), ("--life-years", "0"), ("--life-years", "101")):
        code, payload = run_cli_json(db, capsys, *args, *extra); assert code == 2 and payload["error"] == "bad_int"
    code, payload = run_cli_json(db, capsys, "report", "depot-profitability", "--from", stamp(D(3, 1)), "--to", stamp(D(2, 1))); assert code == 2 and payload["error"] == "bad_window"
    with pytest.raises(SystemExit) as caught: run_cli_json(db, capsys, "report", "depot-profitability", "--from", "junk", "--to", stamp(D(3, 1)))
    assert caught.value.code == 2
