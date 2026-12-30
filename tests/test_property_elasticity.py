# fmt: off
"""Deep property tests for rate-change elasticity, exact-model throughout."""
# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
from __future__ import annotations  # noqa: I001
import json
import random
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any
import pytest
from conftest import (
    BrokenTz, OffsetlessTz, WideTz, ensure_depot_category, insert_asset, insert_category,
    insert_customer, insert_depot, insert_reservation, raises_code, run_cli_json,
)
from kitward import price_elasticity, price_history
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.store import Store
UTC = timezone.utc
REG = datetime(2026, 1, 1, tzinfo=UTC)
DAY = timedelta(days=1)
def dt(text: str) -> datetime:
    fmt = "%Y-%m-%dT%H:%M:%SZ" if "T" in text else "%Y-%m-%d"
    return datetime.strptime(text, fmt).replace(tzinfo=UTC)
def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")
def rounded(value: Fraction) -> float:
    quotient = Decimal(value.numerator) / Decimal(value.denominator)
    return float(quotient.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
def percent(part: Fraction, whole: Fraction) -> float | None:
    return None if whole == 0 else rounded(part * 100 / whole)
# code, depot, category, initial rate, [(changed date, new rate, reason, actor)]
ASSETS = [
    ("GEN-1", "DEP-1", "CAT-1", 10000, [("2026-02-01", 12500, "spring", "tester"),
                                         ("2026-03-01", 10000, "spring ends", "ops")]),
    ("SAW-1", "DEP-1", "CAT-1", 8000, [("2026-02-15", 10000, "demand", "tester")]),
    ("FREE-1", "EAST", "TOOL", 0, [("2026-02-10", 5000, "start charging", "tester")]),
    ("IDLE-1", "DEP-1", "TOOL", 6000, [("2026-03-10", 6600, "test", "tester")]),
    ("QUIET-1", "EAST", "CAT-1", 7000, []),
]
# codes, status, start date, end date, [(kind, cents, created date)]
BOOKINGS = [
    (["GEN-1"], "confirmed", "2026-01-05", "2026-01-19",
     [("rental", 140000, "2026-01-05"), ("late", 1001, "2026-01-18")]),
    (["GEN-1"], "fulfilled", "2026-01-12", "2026-02-03", [("rental", 220000, "2026-01-12")]),
    (["GEN-1", "SAW-1"], "confirmed", "2026-02-03", "2026-02-10",
     [("rental", 10001, "2026-02-03"), ("damage", -1001, "2026-02-09")]),
    (["SAW-1"], "confirmed", "2026-01-20", "2026-01-27", [("rental", 56000, "2026-01-20")]),
    (["SAW-1"], "confirmed", "2026-02-15", "2026-03-01", [("rental", 140000, "2026-02-15")]),
    (["SAW-1"], "draft", "2026-02-16", "2026-02-23", [("rental", 99999, "2026-02-16")]),
    (["GEN-1"], "cancelled", "2026-02-05", "2026-02-12", [("other", 777, "2026-02-06")]),
    (["FREE-1"], "confirmed", "2026-01-25", "2026-02-12",
     [("rental", 0, "2026-01-25"), ("cleaning", 2500, "2026-02-11")]),
    (["FREE-1"], "confirmed", "2026-02-10", "2026-02-17", [("rental", 35000, "2026-02-10")]),
    (["GEN-1"], "confirmed", "2026-03-01", "2026-03-08", [("rental", 70000, "2026-03-01")]),
    (["GEN-1"], "confirmed", "2026-03-08", "2026-03-22", [("rental", 140000, "2026-03-08")]),
    (["QUIET-1"], "confirmed", "2026-02-01", "2026-02-08", [("rental", 49000, "2026-02-01")]),
    ([], "confirmed", "2026-02-04", "2026-02-06", [("rental", 12345, "2026-02-04")]),
    (["SAW-1", "FREE-1"], "confirmed", "2026-02-20", "2026-02-27",
     [("rental", 10001, "2026-02-20")]),
    (["GEN-1"], "confirmed", "2025-12-28", "2026-01-03", [("rental", 60000, "2025-12-28")]),
    (["GEN-1"], "fulfilled", "2026-02-28", "2026-03-02", [("rental", 20000, "2026-02-28")]),
]
def _seed(store: Store) -> dict[str, Any]:
    depot_id, category_id = ensure_depot_category(store)
    east_id, tool_id = insert_depot(store, "EAST", active=0), insert_category(store, "TOOL")
    dmap, cmap = {"DEP-1": depot_id, "EAST": east_id}, {"CAT-1": category_id, "TOOL": tool_id}
    customer_id, ids, assets = insert_customer(store, "CUST-1"), {}, {}
    for code, depot, category, rate, _changes in ASSETS:
        ids[code] = insert_asset(store, code, dmap[depot], cmap[category],
                                 daily_rate_cents=rate)
        assets[code] = {"depot": depot, "category": category, "changes": []}
    with store.transaction():
        for codes, status, starts, ends, charges in BOOKINGS:
            reservation_id = insert_reservation(
                store, customer_id, [(ids[c], 10000) for c in codes],
                starts_at=stamp(dt(starts)), ends_at=stamp(dt(ends)), status=status,
                quoted_cents=sum(c[1] for c in charges))
            if charges:
                cursor = store.connection.execute(
                    "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at,"
                    " status, created_at) VALUES (?, ?, ?, ?, 'returned', ?)",
                    (reservation_id, stamp(dt(starts)), stamp(dt(ends)), stamp(dt(ends)),
                     stamp(dt(starts))))
                for kind, cents, created in charges:
                    store.connection.execute(
                        "INSERT INTO charges(rental_id, kind, amount_cents, created_at)"
                        " VALUES (?, ?, ?, ?)",
                        (int(cursor.lastrowid or 0), kind, cents, stamp(dt(created))))
    for code, _depot, _category, rate, changes in ASSETS:
        old = rate
        for changed, new, reason, actor in changes:
            made = price_history.record_rate_change(
                store, actor, code, new, reason, at=stamp(dt(changed)))
            assets[code]["changes"].append(
                {"id": made["id"], "recorded_at": made["recorded_at"], "actor": actor,
                 "reason": reason, "changed_at": dt(changed), "old": old, "new": new})
            old = new
    return {"assets": assets, "ids": ids}
def _side(code: str, assets: dict[str, Any], start: datetime, end: datetime,
          complete: bool) -> dict[str, Any]:
    spans = sorted((dt(s), dt(e)) for codes, status, s, e, _c in BOOKINGS
                   if code in codes and status in ("confirmed", "fulfilled"))
    merged: list[list[datetime]] = []
    for span_start, span_end in spans:
        if span_end <= span_start:
            continue
        if merged and span_start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], span_end)
        else:
            merged.append([span_start, span_end])
    window = max(int((end - start).total_seconds()), 0)
    booked = sum(int((min(e, end) - max(s, start)).total_seconds())
                 for s, e in merged if min(e, end) > max(s, start))
    revenue = rental = 0
    for codes, _status, _s, _e, charges in BOOKINGS:
        if code not in codes:
            continue
        ordered = sorted(codes, key=lambda c: (assets[c]["depot"], c))
        for kind, cents, created in charges:
            if not start <= dt(created) < end:
                continue
            share = abs(cents) // len(ordered) * (1 if cents >= 0 else -1)
            mine = share + (cents - share * len(ordered) if ordered[0] == code else 0)
            revenue, rental = revenue + mine, rental + (mine if kind == "rental" else 0)
    return {"starts_at": stamp(start), "ends_at": stamp(end), "window_seconds": window,
            "complete": complete, "booked_seconds": booked,
            "utilization_percent": percent(Fraction(booked), Fraction(window)),
            "bookings_started": sum(1 for s, _e in spans if start <= s < end),
            "revenue_cents": revenue, "rental_revenue_cents": rental,
            "revenue_per_booked_day_cents": rounded(Fraction(revenue * 86400, booked))
            if booked else None}
def _model(world: dict[str, Any], window: int, as_of: datetime, asset_code: str | None = None,
           category_code: str | None = None, limit: int | None = None) -> dict[str, Any]:
    assets, entries = world["assets"], []
    for code in sorted(assets):
        asset = assets[code]
        if asset_code is not None and code != asset_code:
            continue
        if category_code is not None and asset["category"] != category_code:
            continue
        changes = asset["changes"]
        for index, change in enumerate(changes):
            changed, span = change["changed_at"], timedelta(days=window)
            floor = changes[index - 1]["changed_at"] if index else REG
            ceiling = changes[index + 1]["changed_at"] if index + 1 < len(changes) else as_of
            before_start = max(changed - span, REG, floor)
            after_end = max(min(changed + span, as_of, ceiling), changed)
            before = _side(code, assets, before_start, changed, changed - before_start == span)
            after = _side(code, assets, changed, after_end, after_end - changed == span)
            old, new = change["old"], change["new"]
            price = Fraction(new - old, old) if old else None
            b_share = Fraction(before["booked_seconds"], before["window_seconds"]) \
                if before["window_seconds"] else None
            a_share = Fraction(after["booked_seconds"], after["window_seconds"]) \
                if after["window_seconds"] else None
            reasons = [name for name, failed in (
                ("before_window_empty", not before["window_seconds"]),
                ("after_window_empty", not after["window_seconds"]), ("zero_old_rate", old == 0),
                ("zero_before_utilization", b_share == 0)) if failed]
            elasticity = ((a_share - b_share) / b_share) / price \
                if price not in (None, 0) and b_share and a_share is not None else None
            classification = "insufficient_data" if elasticity is None else \
                "unit_elastic" if elasticity == -1 else "perverse" if elasticity > 0 else \
                "elastic" if elasticity < -1 else "inelastic"
            entries.append({
                "change_id": change["id"], "asset_code": code, "depot_code": asset["depot"],
                "category_code": asset["category"], "changed_at": stamp(changed),
                "recorded_at": change["recorded_at"], "actor": change["actor"],
                "reason": change["reason"], "old_daily_rate_cents": old,
                "new_daily_rate_cents": new, "delta_cents": new - old,
                "direction": "increase" if new > old else "decrease",
                "price_change_percent": rounded(price * 100) if price is not None else None,
                "before": before, "after": after,
                "utilization_change_percentage_points": rounded((a_share - b_share) * 100)
                    if b_share is not None and a_share is not None else None,
                "utilization_change_percent": percent(a_share - b_share, b_share)
                    if b_share and a_share is not None else None,
                "revenue_change_cents": after["revenue_cents"] - before["revenue_cents"],
                "revenue_change_percent": percent(
                    Fraction(after["revenue_cents"] - before["revenue_cents"]),
                    Fraction(before["revenue_cents"])) if before["revenue_cents"] > 0 else None,
                "elasticity": rounded(elasticity) if elasticity is not None else None,
                "classification": classification, "insufficient_reasons": reasons,
                "_exact": elasticity})
    entries.sort(key=lambda e: (e["changed_at"], e["asset_code"]))
    measured = [v for v in (e.pop("_exact") for e in entries) if v is not None]
    revenue_before = sum(e["before"]["revenue_cents"] for e in entries)
    revenue_after = sum(e["after"]["revenue_cents"] for e in entries)
    return {"as_of": stamp(as_of), "window_days": window, "asset_code": asset_code,
            "category_code": category_code, "excluded_asset_codes": [],
            "changes": entries[:limit] if limit is not None else entries,
            "truncated": limit is not None and len(entries) > limit,
            "summary": {"change_count": len(entries),
                        "asset_count": len({e["asset_code"] for e in entries}),
                        "increase_count": sum(e["direction"] == "increase" for e in entries),
                        "decrease_count": sum(e["direction"] == "decrease" for e in entries),
                        "measured_count": len(measured),
                        "mean_elasticity": rounded(sum(measured, Fraction(0)) / len(measured))
                        if measured else None,
                        "classifications": dict(Counter(e["classification"] for e in entries)),
                        "revenue_before_cents": revenue_before,
                        "revenue_after_cents": revenue_after,
                        "revenue_change_cents": revenue_after - revenue_before}}
def _audit_count(store: Store) -> int:
    return int(store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")["n"])  # type: ignore[index]
def test_seeded_sweep_exact_model(store: Store) -> None:
    world, rng = _seed(store), random.Random(20260201)
    audit_before, seen = _audit_count(store), Counter()
    for _ in range(160):
        window = rng.choice([1, 7, 14, 28, 30, 60, 90, 365])
        as_of = dt("2026-03-10") + timedelta(seconds=rng.randrange(0, 36 * 86400))
        asset_code = rng.choice([None, None, "GEN-1", "SAW-1", "FREE-1", "IDLE-1", "QUIET-1"])
        category = rng.choice([None, None, "CAT-1", "TOOL"]) if asset_code is None else None
        limit = rng.choice([None, None, 1, 2, 5, 1000])
        expected = _model(world, window, as_of, asset_code, category, limit)
        spelling: Any = as_of
        if rng.random() < 0.3:  # offset spelling of the same instant
            spelling = (as_of + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S+02:00")
        report = price_elasticity.elasticity_report(
            store, window_days=window, as_of=spelling, asset_code=asset_code,
            category_code=category, limit=limit)
        assert report == expected
        seen.update(e["classification"] for e in expected["changes"])
        seen.update(r for e in expected["changes"] for r in e["insufficient_reasons"])
        seen["truncated"] += expected["truncated"]
        seen["incomplete"] += sum(not e[s]["complete"] for e in expected["changes"]
                                   for s in ("before", "after"))
    assert _audit_count(store) == audit_before  # reads write nothing
    for key in ("elastic", "insufficient_data", "zero_old_rate", "zero_before_utilization",
                "truncated", "incomplete"):
        assert seen[key] >= 3, (key, seen)
def _one(store: Store, code: str, old: int, new: int, before_seconds: int,
         after_seconds: int, *, changed: str = "2026-02-01T00:00:00Z") -> None:
    depot_id, category_id = ensure_depot_category(store)
    customer_id = insert_customer(store, f"C-{code}")
    asset_id = insert_asset(store, code, depot_id, category_id, daily_rate_cents=old)
    moment = dt(changed)
    with store.transaction():
        for start, seconds in ((moment - 10 * DAY, before_seconds), (moment, after_seconds)):
            if seconds:
                insert_reservation(store, customer_id, [(asset_id, old)],
                                   starts_at=stamp(start),
                                   ends_at=stamp(start + timedelta(seconds=seconds)),
                                   quoted_cents=0)
    price_history.record_rate_change(store, "tester", code, new, "probe", at=changed)
def _entry(store: Store, code: str, as_of: str = "2026-02-11T00:00:00Z") -> dict[str, Any]:
    report = price_elasticity.rate_change_impact(store, code, window_days=10, as_of=as_of)
    assert len(report["changes"]) == 1
    return report["changes"][0]
def test_classification_boundaries_and_rounding(store: Store) -> None:
    day = 86400
    # code, old, new, before seconds, after seconds, elasticity, classification
    cases = [("UNIT-1", 10000, 12500, 8 * day, 6 * day, -1.0, "unit_elastic"),
             ("INEL-1", 10000, 12500, 8 * day, 7 * day, -0.5, "inelastic"),
             ("FLAT-1", 10000, 12500, 5 * day, 5 * day, 0.0, "inelastic"),
             ("PERV-1", 10000, 12500, 5 * day, 6 * day, 0.8, "perverse"),
             ("CUT-1", 10000, 8000, 5 * day, 8 * day, -3.0, "elastic"),
             ("NTIE-1", 10000, 20000, 8 * day, 7 * day, -0.13, "inelastic"),
             ("PTIE-1", 10000, 20000, 8 * day, 9 * day, 0.13, "perverse"),
             ("TINY-1", 10000, 12500, 1080, 0, -4.0, "elastic")]
    for code, old, new, before, after, elasticity, classification in cases:
        _one(store, code, old, new, before, after)
        entry = _entry(store, code)
        assert entry["elasticity"] == elasticity, code
        assert entry["classification"] == classification, code
        assert entry["insufficient_reasons"] == [], code
        assert entry["revenue_change_percent"] is None  # no revenue either side
    tiny = _entry(store, "TINY-1")
    assert tiny["before"]["utilization_percent"] == 0.13  # half-up, not half-even
    assert tiny["before"]["revenue_per_booked_day_cents"] == 0.0
    assert tiny["after"]["revenue_per_booked_day_cents"] is None
    report = price_elasticity.elasticity_report(
        store, window_days=10, as_of="2026-02-11T00:00:00Z")
    assert report["summary"]["measured_count"] == 8
    assert report["summary"]["mean_elasticity"] == -0.96  # mean of exact fractions
def _marker(store: Store, asset_id: int, code: str, old: int, new: int, changed_at: str) -> None:
    detail = json.dumps({"asset_code": code, "old_daily_rate_cents": old,
                         "new_daily_rate_cents": new, "reason": "hand",
                         "changed_at": changed_at}, sort_keys=True)
    store.connection.execute(
        "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at)"
        " VALUES ('hand', ?, 'asset', ?, ?, '2026-02-02T00:00:00Z')",
        (price_history.RATE_CHANGE_ACTION, asset_id, detail))
def test_insufficient_reasons_and_window_edges(store: Store) -> None:
    day = 86400
    _one(store, "BORN-1", 10000, 12500, 0, 5 * day, changed="2026-01-01T00:00:00Z")
    born = _entry(store, "BORN-1", as_of="2026-01-11T00:00:00Z")
    assert born["before"]["window_seconds"] == 0 and born["before"]["complete"] is False
    assert born["insufficient_reasons"] == ["before_window_empty"]
    assert born["utilization_change_percentage_points"] is None
    assert born["utilization_change_percent"] is None and born["elasticity"] is None
    _one(store, "EDGE-1", 10000, 12500, 5 * day, 5 * day)
    at_change = _entry(store, "EDGE-1", as_of="2026-02-01T00:00:00Z")
    assert at_change["after"]["window_seconds"] == 0
    assert at_change["insufficient_reasons"] == ["after_window_empty"]
    early = _entry(store, "EDGE-1", as_of="2026-01-15T00:00:00Z")  # before-window still full
    assert early["before"]["starts_at"] == "2026-01-22T00:00:00Z"
    assert early["before"]["booked_seconds"] == 5 * day
    assert early["insufficient_reasons"] == ["after_window_empty"]
    _one(store, "FREE-9", 0, 5000, 0, 0)
    free = _entry(store, "FREE-9", as_of="2026-02-01T00:00:00Z")
    assert free["price_change_percent"] is None
    assert free["insufficient_reasons"] == [
        "after_window_empty", "zero_old_rate", "zero_before_utilization"]
    depot_id, category_id = ensure_depot_category(store)  # twin changes at one instant
    customer_id = insert_customer(store, "C-TWIN")
    twin_id = insert_asset(store, "TWIN-1", depot_id, category_id, daily_rate_cents=10000)
    noop_id = insert_asset(store, "NOOP-1", depot_id, category_id, daily_rate_cents=10000)
    with store.transaction():
        for asset_id in (twin_id, noop_id):
            insert_reservation(store, customer_id, [(asset_id, 10000)],
                               starts_at="2026-01-22T00:00:00Z",
                               ends_at="2026-02-11T00:00:00Z", quoted_cents=0)
        _marker(store, noop_id, "NOOP-1", 10000, 10000, "2026-02-01T00:00:00Z")
    price_history.record_rate_change(store, "tester", "TWIN-1", 11000, "one",
                                     at="2026-02-01T00:00:00Z")
    price_history.record_rate_change(store, "tester", "TWIN-1", 12100, "two",
                                     at="2026-02-01T00:00:00Z")
    twin = price_elasticity.rate_change_impact(
        store, "TWIN-1", window_days=10, as_of="2026-02-11T00:00:00Z")["changes"]
    assert [e["insufficient_reasons"] for e in twin] == [
        ["after_window_empty"], ["before_window_empty"]]
    assert all(e["elasticity"] is None for e in twin)
    noop = _entry(store, "NOOP-1")  # zero price change: no elasticity, no reason
    assert noop["price_change_percent"] == 0.0 and noop["direction"] == "decrease"
    assert noop["elasticity"] is None and noop["insufficient_reasons"] == []
    assert noop["classification"] == "insufficient_data"
def test_validation_precedence_and_boundaries(store: Store) -> None:
    world, audit_before = _seed(store), _audit_count(store)
    bad_as_of: list[Any] = [
        datetime(2026, 3, 1), datetime(2026, 3, 1, tzinfo=OffsetlessTz()),
        datetime(2026, 3, 1, tzinfo=BrokenTz()), datetime(2026, 3, 1, tzinfo=WideTz()),
        datetime(2026, 3, 1, microsecond=1, tzinfo=UTC), "2026-03-01T00:00:00.5Z",
        "2026-03-01T00:00:00.000Z", "2026-03-01", "", "garbage", "x" * 5000, 12345, b"now"]
    cases: list[tuple[dict[str, Any], type[Exception], str]] = (
        [({"window_days": w}, ValidationError, "bad_int")
         for w in (0, 3651, -1, True, 1.0, "30", None, 10**5000)]
        + [({"limit": limit}, ValidationError, "bad_int")
           for limit in (0, 1001, -1, True, 1.5, "2", 10**5000)]
        + [({"as_of": moment}, ValidationError, "bad_time") for moment in bad_as_of]
        + [({"asset_code": "bad code!"}, ValidationError, "bad_code"),
           ({"asset_code": ""}, ValidationError, "blank"),
           ({"asset_code": 7}, ValidationError, "blank"),
           ({"category_code": "bad code!"}, ValidationError, "bad_code"),
           ({"asset_code": "NOPE"}, NotFoundError, "asset_not_found"),
           ({"category_code": "NOPE"}, NotFoundError, "category_not_found"),
           ({"window_days": 0, "limit": 0, "as_of": "junk"}, ValidationError, "bad_int"),
           ({"limit": 0, "as_of": "junk"}, ValidationError, "bad_int"),
           ({"as_of": "junk", "asset_code": "NOPE"}, ValidationError, "bad_time"),
           ({"asset_code": "bad code!", "category_code": "NOPE"}, ValidationError, "bad_code"),
           ({"asset_code": "NOPE", "category_code": "NOPE"}, NotFoundError, "category_not_found"),
           ({"asset_code": "NOPE", "category_code": "CAT-1"}, NotFoundError, "asset_not_found")])
    for kwargs, error, code in cases:
        with pytest.raises(error) as caught:
            price_elasticity.elasticity_report(store, **kwargs)
        assert caught.value.code == code, kwargs  # type: ignore[attr-defined]
        assert len(str(caught.value)) < 300, kwargs  # bounded messages
    singles: list[tuple[tuple[Any, ...], dict[str, Any], type[Exception], str]] = [
        (("bad code!",), {"change_id": 0}, ValidationError, "bad_code"),
        (("NOPE",), {"change_id": 0}, ValidationError, "bad_int"),
        (("NOPE",), {"change_id": True}, ValidationError, "bad_int"),
        (("NOPE",), {"window_days": 0}, ValidationError, "bad_int"),
        (("NOPE",), {"as_of": "junk"}, ValidationError, "bad_time"),
        (("GEN-1",), {"change_id": 999999}, NotFoundError, "rate_change_not_found")]
    for args, kwargs, error, code in singles:
        with raises_code(error, code):
            price_elasticity.rate_change_impact(store, *args, **kwargs)
    assert _audit_count(store) == audit_before
    for window, limit in ((1, 1), (3650, 1000), (30, None)):
        report = price_elasticity.elasticity_report(
            store, window_days=window, limit=limit, as_of="2026-03-15T00:00:00Z")
        assert report == _model(world, window, dt("2026-03-15"), limit=limit)
    base = price_elasticity.elasticity_report(store, window_days=28, as_of="2026-03-15T00:00:00Z")
    for spelling in ("2026-03-15T02:00:00+02:00", "2026-03-15t00:00:00z",
                     datetime(2026, 3, 15, tzinfo=UTC)):
        assert price_elasticity.elasticity_report(
            store, window_days=28, as_of=spelling) == base
def test_rows_single_filters_and_current_register(store: Store) -> None:
    _seed(store)
    report = price_elasticity.elasticity_report(
        store, window_days=28, as_of="2026-03-15T00:00:00Z")
    assert price_elasticity.elasticity_rows(report) == [{
        **{key: e[key] for key in (
            "change_id", "asset_code", "depot_code", "category_code", "changed_at",
            "old_daily_rate_cents", "new_daily_rate_cents", "price_change_percent",
            "utilization_change_percent", "revenue_change_cents", "revenue_change_percent",
            "elasticity", "classification")},
        "before_utilization_percent": e["before"]["utilization_percent"],
        "after_utilization_percent": e["after"]["utilization_percent"],
        "before_revenue_cents": e["before"]["revenue_cents"],
        "after_revenue_cents": e["after"]["revenue_cents"]} for e in report["changes"]]
    for foreign in ({}, [], {"changes": {}}, {"changes": [{"change_id": 1}]},
                    {"changes": [{"change_id": 1, "before": [], "after": {}}]},
                    {"changes": ({"change_id": 1, "before": {}, "after": {}},)}):
        with raises_code(ValidationError, "bad_report"):
            price_elasticity.elasticity_rows(foreign)  # type: ignore[arg-type]
    single = price_elasticity.rate_change_impact(
        store, " GEN-1 ", window_days=28, as_of="2026-03-15T00:00:00Z")
    assert single["asset_code"] == "GEN-1"  # padded code cleaned
    assert single["changes"] == [e for e in report["changes"] if e["asset_code"] == "GEN-1"]
    change_id = single["changes"][1]["change_id"]
    picked = price_elasticity.rate_change_impact(
        store, "GEN-1", change_id=change_id, window_days=28, as_of="2026-03-15T00:00:00Z")
    assert [e["change_id"] for e in picked["changes"]] == [change_id]
    assert picked["summary"] == single["summary"]  # summary still covers both
    limited = price_elasticity.elasticity_report(
        store, window_days=28, as_of="2026-03-15T00:00:00Z", limit=5)
    assert limited["truncated"] is False and len(limited["changes"]) == 5
    tool = price_elasticity.elasticity_report(
        store, window_days=28, as_of="2026-03-15T00:00:00Z", category_code=" TOOL ")
    assert tool["category_code"] == " TOOL "
    assert [e["asset_code"] for e in tool["changes"]] == ["FREE-1", "IDLE-1"]
    quiet = price_elasticity.rate_change_impact(store, "QUIET-1", as_of="2026-03-15T00:00:00Z")
    assert quiet["changes"] == [] and quiet["summary"]["mean_elasticity"] is None
    with store.transaction() as conn:  # renames restate; retirement keeps the change
        conn.execute("UPDATE depots SET code = 'MAIN' WHERE code = 'DEP-1'")
        conn.execute("UPDATE categories SET code = 'PLANT' WHERE code = 'CAT-1'")
        conn.execute("UPDATE assets SET status = 'retired' WHERE code = 'SAW-1'")
    moved = price_elasticity.rate_change_impact(
        store, "SAW-1", window_days=28, as_of="2026-03-15T00:00:00Z")
    assert (moved["changes"][0]["depot_code"], moved["changes"][0]["category_code"]) == \
        ("MAIN", "PLANT")
    default = price_elasticity.elasticity_report(store)
    assert default["window_days"] == 30
    assert abs((dt(default["as_of"]) - datetime.now(UTC)).total_seconds()) < 120
def test_drift_unreadable_and_empty(store: Store) -> None:
    empty = price_elasticity.elasticity_report(store, window_days=28, as_of="2026-03-15T00:00:00Z")
    assert empty == {"as_of": "2026-03-15T00:00:00Z", "window_days": 28, "asset_code": None,
                     "category_code": None, "changes": [], "truncated": False,
                     "excluded_asset_codes": [],
                     "summary": {"change_count": 0, "asset_count": 0, "increase_count": 0,
                                 "decrease_count": 0, "measured_count": 0,
                                 "mean_elasticity": None, "classifications": {},
                                 "revenue_before_cents": 0, "revenue_after_cents": 0,
                                 "revenue_change_cents": 0}}
    depot_id, category_id, ids = (*ensure_depot_category(store), {})
    for code, rate in (("SOUND-1", 10000), ("DRIFT-1", 10000), ("CHAIN-1", 12100),
                       ("BACK-1", 12100), ("BIG-1", 2 * 10**18)):
        ids[code] = insert_asset(store, code, depot_id, category_id, daily_rate_cents=rate)
    for code in ("SOUND-1", "DRIFT-1"):
        price_history.record_rate_change(store, "tester", code, 12500, "rise",
                                         at="2026-02-01T00:00:00Z")
    with store.transaction() as conn:
        conn.execute("UPDATE assets SET daily_rate_cents = 9999 WHERE code = 'DRIFT-1'")
        _marker(store, ids["CHAIN-1"], "CHAIN-1", 10000, 11000, "2026-02-01T00:00:00Z")
        _marker(store, ids["CHAIN-1"], "CHAIN-1", 9999, 12100, "2026-03-01T00:00:00Z")
        _marker(store, ids["BACK-1"], "BACK-1", 10000, 11000, "2026-03-01T00:00:00Z")
        _marker(store, ids["BACK-1"], "BACK-1", 11000, 12100, "2026-02-01T00:00:00Z")
        _marker(store, ids["BIG-1"], "BIG-1", 10**18, 2 * 10**18, "2026-02-01T00:00:00Z")
    report = price_elasticity.elasticity_report(
        store, window_days=28, as_of="2026-03-15T00:00:00Z")
    assert report["excluded_asset_codes"] == ["BACK-1", "CHAIN-1", "DRIFT-1"]
    assert [e["asset_code"] for e in report["changes"]] == ["BIG-1", "SOUND-1"]
    big = report["changes"][0]
    assert (big["price_change_percent"], big["old_daily_rate_cents"]) == (100.0, 10**18)
    for code in report["excluded_asset_codes"]:
        with raises_code(StateError, "rate_history_corrupt"):
            price_elasticity.rate_change_impact(store, code, as_of="2026-03-15T00:00:00Z")
    with raises_code(StateError, "rate_history_corrupt"):  # before change selection
        price_elasticity.rate_change_impact(
            store, "DRIFT-1", change_id=999999, as_of="2026-03-15T00:00:00Z")
    scoped = price_elasticity.elasticity_report(
        store, window_days=28, as_of="2026-03-15T00:00:00Z", asset_code="SOUND-1")
    assert scoped["excluded_asset_codes"] == []
def test_cli_elasticity_exact_and_refusals(tmp_path: Path,
                                           capsys: pytest.CaptureFixture[str]) -> None:
    seeded = Store.open(db := str(tmp_path / "kitward.db"))
    try:
        _seed(seeded)
        expected = price_elasticity.elasticity_report(
            seeded, window_days=28, as_of="2026-03-15T00:00:00Z")
    finally:
        seeded.close()
    code, document = run_cli_json(db, capsys, "report", "elasticity", "--at",
                                  "2026-03-15T00:00:00Z", "--window-days", "28")
    assert code == 0 and document == expected
    code, rows = run_cli_json(db, capsys, "report", "elasticity-rows", "--at",
                              "2026-03-15T00:00:00Z", "--window-days", "28", "--limit", "2")
    assert code == 0 and rows == price_elasticity.elasticity_rows(
        {**expected, "changes": expected["changes"][:2]})
    code, filtered = run_cli_json(db, capsys, "report", "elasticity", "--at",
                                  "2026-02-01T00:00:00Z", "--asset", "GEN-1")
    assert code == 0  # insufficient data is still an answered report
    assert filtered["changes"][0]["insufficient_reasons"] == ["after_window_empty"]
    for args, status, error in (
            (("report", "elasticity", "--asset", "NOPE"), 1, "asset_not_found"),
            (("report", "elasticity", "--category", "NOPE"), 1, "category_not_found"),
            (("report", "elasticity", "--window-days", "0"), 2, "bad_int"),
            (("report", "elasticity", "--limit", "0"), 2, "bad_int")):
        code, document = run_cli_json(db, capsys, *args)
        assert code == status and document["error"] == error, args
    with pytest.raises(SystemExit) as caught:
        run_cli_json(db, capsys, "report", "elasticity", "--at", "not-a-time")
    assert caught.value.code == 2
# fmt: on
