"""Property margin analysis: exact totals model over random windows."""

# ruff: noqa: S311, I001, E701 -- seeded generators; packed unit under the line cap
# fmt: off
import random
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from math import ceil
from typing import Any

import pytest

from conftest import (BrokenTz, OffsetlessTz, WideTz, audit_count, insert_asset, insert_category,
    insert_charge, insert_customer, insert_depot, insert_maintenance_order, insert_payment,
    insert_returned_rental, raises_code)
from kitward import margin_analysis
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC, BASE = timezone.utc, datetime(2025, 12, 1, tzinfo=timezone.utc)
_report = margin_analysis.margin_analysis_report
CHARGES = [(1, 50000, 10, 9), (1, -5001, 12, 9), (2, 30000, 20, 9), (3, 10001, 32, 9),
    (4, 777, 33, 9), (5, -9999, 40, 9), (6, 0, 41, 9), (1, 60000, 62, 9), (2, -2000, 63, 9),
    (3, -10001, 70, 9), (4, -3000, 71, 9), (5, 10**12, 80, 9), (6, 12345, 85, 9), (2, 1, 90, 0),
    (1, -1, 90, 1), (3, 999, 100, 9), (4, 555, 110, 9), (5, -7777, 115, 9), (6, 8888, 121, 0),
    (2, 44444, 130, 9)]
MAINT = [(0, 15, "done", 9000), (1, 35, "done", 3000), (2, 65, "done", 12000),
    (3, 66, "done", 7000), (0, 67, "scheduled", 9999), (1, 95, "done", 25000),
    (2, 96, "cancelled", 1111), (3, 125, "done", 4000)]
WRITEOFFS = [(1000, 18), (4000, 68), (1000, 100), (999, 128)]  # (cents, day offset)
ASSETS = [("GEN-1", "NORTH", "POWER"), ("SAW-1", "SOUTH", "LIFT"), ("gen-2", "SOUTH", "POWER"),
    ("OLD-1", "EAST", "LIFT")]
LINES = {1: [0], 2: [1], 3: [0, 1], 4: [], 5: [2, 3], 6: [3]}
def _at(day: int, hour: int = 0) -> datetime: return BASE + timedelta(days=day, hours=hour)
def _stamp(moment: datetime) -> str: return moment.strftime("%Y-%m-%dT%H:%M:%SZ")
def _seed(store: Store) -> None:
    depots = {c: insert_depot(store, c, active=c != "EAST") for c in ("EAST", "NORTH", "SOUTH")}
    cats = {c: insert_category(store, c) for c in ("EMPTYCAT", "LIFT", "POWER")}
    assets = [insert_asset(store, code, depots[depot], cats[cat],
        status="retired" if code == "OLD-1" else "available") for code, depot, cat in ASSETS]
    alpha, beta = insert_customer(store, "ALPHA"), insert_customer(store, "BETA", blocked=1)
    for rental, lines in LINES.items():
        insert_returned_rental(store, rental, alpha if rental % 2 else beta,
            [assets[i] for i in lines], checked_out_at="2025-12-02T09:00:00Z",
            due_at="2025-12-09T09:00:00Z", deposit_held_cents=0)
    for rental, cents, day, hour in CHARGES:
        kind = "rental" if cents >= 0 else "damage"
        insert_charge(store, rental, kind, cents, _stamp(_at(day, hour)))
    for index, day, status, cents in MAINT:
        insert_maintenance_order(store, assets[index], _stamp(_at(day, 9)), status, cents,
            ends_at=_stamp(_at(day + 1, 9)))
    for cents, day in [*WRITEOFFS, (777777, 69)]:
        kind = "writeoff" if day != 69 else "payment"
        insert_payment(store, alpha, 1, kind, cents, _stamp(_at(day, 9)))
def _round(value: Fraction) -> float:
    scaled = value * 100
    units = (abs(scaled.numerator) * 2 + scaled.denominator) // (2 * scaled.denominator)
    return (-units if scaled < 0 else units) / 100
def _pct(part: int, total: int) -> float | None:
    return None if total <= 0 else _round(Fraction(part * 100, total))
def _change(current: int, prior: int) -> float | None:
    if prior <= 0:
        return 0.0 if prior == current == 0 else None
    return _round(Fraction((current - prior) * 100, prior))
def _fig(gross: int, credits: int, maint: int, writeoffs: int, target: int) -> dict[str, Any]:
    net, gross_profit = gross - credits, gross - credits - maint
    operating, costs = gross_profit - writeoffs, maint + writeoffs
    required, margin = (ceil(Fraction(net * target, 100)) if net > 0 else None,
        Fraction(operating * 100, net) if net > 0 else Fraction(0))
    band = ("no_revenue" if net <= 0 else "loss_making" if operating < 0 else
        "exceeds_target" if margin >= target + 10 else "meets_target" if margin >= target else
        "near_target" if margin >= target - 10 else "below_target")
    cents = ("gross_billed_revenue credits net_revenue maintenance_cost gross_profit writeoff "
        "operating_profit direct_cost")
    percents = ("credit_rate_percent maintenance_percent_of_net_revenue "
        "writeoff_percent_of_net_revenue gross_margin_percent operating_margin_percent "
        "markup_on_direct_cost_percent target_margin_percent")
    keys = [f"{s}_cents" for s in cents.split()] + percents.split()
    keys += ["required_operating_profit_cents", "margin_gap_cents", "margin_gap_points",
        "target_met", "band"]
    values = [gross, credits, net, maint, gross_profit, writeoffs, operating, costs,
        _pct(credits, gross), _pct(maint, net), _pct(writeoffs, net), _pct(gross_profit, net),
        _pct(operating, net), _pct(operating, costs), target, required,
        None if required is None else required - operating,
        None if net <= 0 else _round(Fraction(target) - Fraction(operating * 100, net)),
        None if required is None else operating >= required, band]
    return dict(zip(keys, values, strict=True))
def _window(start: datetime, end: datetime, target: int) -> dict[str, Any]:
    charges = [(r, c) for r, c, day, hour in CHARGES if start <= _at(day, hour) < end]
    gross, credits = sum(c for _r, c in charges if c > 0), -sum(c for _r, c in charges if c < 0)
    maint, writeoffs = ([m for m in MAINT if m[2] == "done" and start <= _at(m[1], 9) < end],
        [w for w in WRITEOFFS if start <= _at(w[1], 9) < end])
    figures = _fig(gross, credits, sum(m[3] for m in maint), sum(w[0] for w in writeoffs), target)
    return {**figures, "charge_count": len(charges), "rental_count": len({r for r, _c in charges}),
        "maintenance_orders": len(maint), "writeoff_count": len(writeoffs)}
def _months(start: datetime, end: datetime, target: int) -> list[dict[str, Any]]:
    rows, cursor = [], start.replace(day=1, hour=0, minute=0, second=0)
    while cursor < end:
        following = (cursor.replace(year=cursor.year + 1, month=1) if cursor.month == 12
            else cursor.replace(month=cursor.month + 1))
        mstart, mend = max(cursor, start), min(following, end)
        figures = _window(mstart, mend, target)
        del figures["maintenance_orders"], figures["writeoff_count"]
        rows.append({"month": cursor.strftime("%Y-%m"), "starts_at": _stamp(mstart),
            "ends_at": _stamp(mend), **figures})
        cursor = following
    return rows
def _expected(start: datetime, end: datetime, target: int) -> dict[str, Any]:
    prior_start = start - (end - start)
    cur, prior = _window(start, end, target), _window(prior_start, start, target)
    def d(key: str) -> int: return int(cur[key]) - int(prior[key])
    points = (_round(Fraction(cur["operating_profit_cents"] * 100, cur["net_revenue_cents"])
        - Fraction(prior["operating_profit_cents"] * 100, prior["net_revenue_cents"]))
        if cur["net_revenue_cents"] > 0 and prior["net_revenue_cents"] > 0 else None)
    stems = ("gross_revenue_delta credits_delta credits_impact net_revenue_delta maintenance_delta "
        "maintenance_impact writeoff_delta writeoff_impact operating_profit_delta")
    keys = [f"{s}_cents" for s in stems.split()]
    keys[4:4] = ["net_revenue_growth_percent"]
    keys += ["operating_profit_growth_percent", "operating_margin_change_points"]
    values = [d("gross_billed_revenue_cents"), d("credits_cents"), -d("credits_cents"),
        d("net_revenue_cents"), _change(cur["net_revenue_cents"], prior["net_revenue_cents"]),
        d("maintenance_cost_cents"), -d("maintenance_cost_cents"), d("writeoff_cents"),
        -d("writeoff_cents"), d("operating_profit_cents"),
        _change(cur["operating_profit_cents"], prior["operating_profit_cents"]), points]
    comparison = dict(zip(keys, values, strict=True))
    net, costs, gross = (cur["net_revenue_cents"], cur["direct_cost_cents"],
        cur["gross_billed_revenue_cents"])
    required_net = ((None if costs > 0 else net) if target >= 100
        else ceil(Fraction(costs * 100, 100 - target)))
    additional = None if required_net is None else max(0, required_net - net)
    sensitivity = {"required_net_revenue_cents": required_net,
        "additional_net_revenue_needed_cents": additional,
        "additional_net_revenue_percent_of_gross":
            None if additional is None else _pct(additional, gross),
        "cost_reduction_needed_cents":
            max(0, ceil(Fraction(costs) - Fraction(net * (100 - target), 100)))}
    checks = (("no_revenue", gross == 0), ("negative_net_revenue", net < 0),
        ("operating_loss", cur["operating_profit_cents"] < 0),
        ("below_target", cur["target_met"] is False),
        ("credits_high", gross > 0 and cur["credits_cents"] * 10 > gross),
        ("maintenance_heavy", net > 0 and cur["maintenance_cost_cents"] * 4 > net),
        ("writeoffs_present", cur["writeoff_cents"] > 0),
        ("margin_declining", isinstance(points, float) and points < 0),
        ("revenue_declining", comparison["net_revenue_delta_cents"] < 0))
    return {"starts_at": _stamp(start), "ends_at": _stamp(end),
        "prior_starts_at": _stamp(prior_start), "prior_ends_at": _stamp(start),
        "window_seconds": int((end - start).total_seconds()), "target_margin_percent": target,
        "band": cur["band"], "flags": [n for n, p in checks if p],
        "totals": {**cur, "category_count": 3, "depot_count": 3,
            "month_count": len(months := _months(start, end, target))},
        "prior_totals": prior, "comparison": comparison, "sensitivity": sensitivity,
        "by_month": months}
def _check(report: dict[str, Any], start: datetime, end: datetime, target: int,
        limit: int | None) -> None:
    expected = _expected(start, end, target)
    assert {k: report[k] for k in expected} == expected
    delta = expected["comparison"]["operating_profit_delta_cents"]
    for rows in (report["by_category"], report["by_depot"]):
        assert [row["rank"] for row in rows] == list(range(1, len(rows) + 1))
        assert limit is None or len(rows) <= limit
        for row in rows:
            share = _pct(row["operating_profit_delta_cents"], delta)
            bridge = (row["gross_revenue_delta_cents"] + row["credits_impact_cents"]
                + row["maintenance_impact_cents"] + row["writeoff_impact_cents"])
            assert row["share_of_operating_change_percent"] == share
            assert bridge == row["operating_profit_delta_cents"]
        if limit is None:  # segment rows reconcile to fleet totals exactly
            keys = ("net_revenue_cents", "maintenance_cost_cents",
                "operating_profit_cents", "writeoff_cents")
            assert all(sum(row[k] for row in rows) == report["totals"][k] for k in keys)
def _refuses(store: Store, code: str, start: Any, end: Any, **kwargs: Any) -> None:
    with raises_code(ValidationError, code) as caught:
        _report(store, start, end, **kwargs)
    assert len(str(caught.value)) < 300
def test_seeded_sweep_exact_model(store: Store) -> None:
    _seed(store)
    rng, before = random.Random(20261227), audit_count(store)
    seen = dict.fromkeys(["truncated", "unattributed", "loss", "no_revenue", "prior",
        "flags", "huge"], 0)
    for _ in range(140):
        start = _at(rng.randrange(0, 120), rng.choice([0, 9]))
        end = start + timedelta(days=rng.randrange(1, 75), hours=rng.choice([0, 3]))
        target, limit = rng.choice([0, 10, 50, 85, 100]), rng.choice([None, 1, 2, 1000])
        report = _report(store, start, end, target_margin_percent=target, limit=limit)
        _check(report, start, end, target, limit)
        unattributed = "unattributed" in [r["category_code"] for r in report["by_category"]]
        hits = [("truncated", report["segments_truncated"]), ("unattributed", unattributed),
            ("loss", report["band"] == "loss_making"),
            ("no_revenue", report["band"] == "no_revenue"),
            ("prior", report["prior_totals"]["net_revenue_cents"] != 0),
            ("flags", len(report["flags"]) >= 3),
            ("huge", report["totals"]["gross_billed_revenue_cents"] > 10**11)]
        for name, hit in hits: seen[name] += hit
    assert all(count >= 3 for count in seen.values()) and audit_count(store) == before, seen
def test_validation_boundaries_rows_single(store: Store) -> None:
    _seed(store)
    start, end = _at(62), _at(121)
    cases = [({"target_margin_percent": -1, "limit": 0}, (start, end), "bad_int"),
        ({"limit": 0}, ("junk", end), "bad_int"), ({}, ("junk", "also-junk"), "bad_time"),
        ({}, (start, "junk"), "bad_time"), ({}, (end, start), "bad_window"),
        ({}, (start, start), "bad_window")]
    for kwargs, bounds, code in cases:
        _refuses(store, code, bounds[0], bounds[1], **kwargs)
    for kwargs in ([{"target_margin_percent": bad} for bad in (-1, 101, True, 1.5, "50", 10**5000)]
            + [{"limit": bad} for bad in (0, 1001, True, 1.5, "2", 10**5000)]):
        _refuses(store, "bad_int", start, end, **kwargs)
    bad_bounds = ("2026-02-01T00:00:00.500Z", "2026-02-01", "", "x" * 5000, 7, datetime(2026, 2, 1),
        datetime(2026, 2, 1, tzinfo=OffsetlessTz()), datetime(2026, 2, 1, tzinfo=BrokenTz()),
        datetime(2026, 2, 1, tzinfo=WideTz()), datetime(2026, 2, 1, microsecond=500000, tzinfo=UTC))
    for bad_bound in bad_bounds: _refuses(store, "bad_time", bad_bound, end)
    for target, limit in ((0, None), (100, None), (50, 1), (50, 1000)):  # bounds admitted
        _check(_report(store, start, end, target_margin_percent=target, limit=limit),
            start, end, target, limit)
    plain = _report(store, start, end, target_margin_percent=50)
    assert _report(store, "2026-02-01T02:00:00+02:00", "2026-04-01T02:00:00+02:00",
        target_margin_percent=50) == plain
    _check(plain, start, end, 50, None)
    rows = margin_analysis.margin_rows(plain)
    assert rows == plain["by_category"] and rows[0] is not plain["by_category"][0]
    for foreign in ({}, {"by_category": "x"}, {"by_category": [{"category_code": "X"}]}, [], None):
        with raises_code(ValidationError, "bad_report"):
            margin_analysis.margin_rows(foreign)  # type: ignore[arg-type]
    single, expected = (margin_analysis.category_margin(store, " POWER ", start, end,
        target_margin_percent=50),
        next(r for r in plain["by_category"] if r["category_code"] == "POWER"))
    assert single == {"starts_at": plain["starts_at"], "ends_at": plain["ends_at"],
        "prior_starts_at": plain["prior_starts_at"],
        "fleet_operating_margin_percent": plain["totals"]["operating_margin_percent"], **expected}
    with raises_code(NotFoundError, "category_not_found"):
        margin_analysis.category_margin(store, "power", start, end)
    with raises_code(ValidationError, "bad_code"):
        margin_analysis.category_margin(store, "not a code!", start, end)
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    from cli_drivers import run_cli_json as run
    with Store.open(db := str(tmp_path / "kitward.db")) as opened: _seed(opened)
    window = ("--from", "2026-02-01T00:00:00Z", "--to", "2026-04-01T00:00:00Z")
    code, document = run(db, capsys, "report", "margin-analysis", *window,
        "--target-margin-percent", "50")
    assert code == 0
    _check(document, _at(62), _at(121), 50, None)
    code, rows = run(db, capsys, "report", "margin-analysis-rows",
        "--from", "2026-02-01T02:00:00+02:00",
        "--to", "2026-04-01T02:00:00+02:00", "--target-margin-percent", "50", "--limit", "2")
    assert code == 0 and rows == document["by_category"][:2]
    code, error = run(db, capsys, "report", "margin-analysis", "--from", "2026-04-01T00:00:00Z",
        "--to", "2026-02-01T00:00:00Z")
    assert code == 2 and error["error"] == "bad_window"
    code, error = run(db, capsys, "report", "margin-analysis", *window, "--limit", "0")
    assert code == 2 and error["error"] == "bad_int"
    with pytest.raises(SystemExit) as caught:
        run(db, capsys, "report", "margin-analysis", "--from", "junk", "--to", window[3])
    assert caught.value.code == 2
