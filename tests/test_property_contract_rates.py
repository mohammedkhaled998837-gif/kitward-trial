"""Property-style contract-rate tests: exact models over seeded worlds.
Recordings/previews vs first-principles models; list/expiring, precedence,
corrupt markers, current register and CLI law pinned exactly."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets

from __future__ import annotations  # noqa: I001

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

# fmt: off
from conftest import (BrokenTz, OffsetlessTz, WideTz, audit_count, cli_ok, insert_asset,
                      insert_category, insert_customer, insert_depot, raises_code, run_cli_json,
                      seed_cli)
# fmt: on
from kitward import contract_rates as cr
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

UTC, BASE = timezone.utc, datetime(2026, 1, 1, tzinfo=timezone.utc)
# fmt: off
ASSETS = {  # code -> (category, daily rate, deposit, status)
    "GEN-1": ("POWER", 10000, 50000, "available"), "GEN-2": ("POWER", 1050, 2000, "available"),
    "SAW-1": ("TOOL", 2500, 10000, "available"), "HOIST-1": ("TOOL", 5, 100, "available"),
    "PUMP-1": ("POWER", 1, 0, "maintenance"), "OLD-1": ("TOOL", 7000, 9000, "retired"),
    "GONE-1": ("POWER", 7000, 9000, "lost")}
CUST = {"ALPHA": 0, "BETA": 0, "GAMMA": 1}  # code -> blocked
PRICE = [code for code, spec in ASSETS.items() if spec[3] in ("available", "maintenance")]


@pytest.fixture()
def world(store: Store) -> Store:
    depot = insert_depot(store, "NORTH")
    cats = {c: insert_category(store, c) for c in ("POWER", "TOOL", "EMPTYCAT")}
    for code, blocked in CUST.items():
        insert_customer(store, code, blocked=blocked)
    for code, (category, rate, deposit, status) in ASSETS.items():
        insert_asset(store, code, depot, cats[category], daily_rate_cents=rate,
                     deposit_cents=deposit, status=status)
    store.connection.commit()
    return store
def day(days: float = 0, hours: float = 0, seconds: float = 0) -> datetime:
    return BASE + timedelta(days=days, hours=hours, seconds=seconds)
def stamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
def ent(audit_id: int, customer: str, category: str, starts: datetime, ends: datetime,
        *, percent: int | None = None, daily: int | None = None, reference: str = "",
        note: str = "", actor: str = "tester") -> dict[str, Any]:
    return {"audit_id": audit_id, "customer": customer, "category": category, "starts": starts,
            "ends": ends, "percent": percent, "daily": daily, "reference": reference,
            "note": note, "actor": actor}
def pub(m: dict[str, Any], as_of: datetime) -> dict[str, Any]:
    state = "upcoming" if as_of < m["starts"] else "active" if as_of < m["ends"] else "expired"
    return {"audit_id": m["audit_id"], "customer_code": m["customer"],
            "customer_name": f"Customer {m['customer']}",
            "customer_blocked": bool(CUST[m["customer"]]), "category_code": m["category"],
            "kind": "percent" if m["percent"] is not None else "fixed_daily",
            "percent": m["percent"], "daily_rate_cents": m["daily"],
            "reference": m["reference"], "note": m["note"],
            "starts_at": stamp(m["starts"]), "ends_at": stamp(m["ends"]),
            "recorded_by": m["actor"], "state": state}
def cleaned(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in row.items() if k != "recorded_at"} for row in rows]
def listed(models: list[dict[str, Any]], as_of: datetime, cust: str | None = None,
           cat: str | None = None) -> dict[str, Any]:
    rows = [m for m in models if cust in (None, m["customer"]) and cat in (None, m["category"])]
    rows.sort(key=lambda m: (m["customer"], m["category"], m["starts"], m["audit_id"]))
    return {"as_of": stamp(as_of), "contracts": [pub(m, as_of) for m in rows],
            "count": len(rows), "unreadable_records": 0}
def rec(store: Store, m: dict[str, Any], actor: str | None = None) -> dict[str, Any]:
    return cr.record_contract(store, actor if actor is not None else m["actor"], m["customer"],
        m["category"], m["starts"], m["ends"], percent=m["percent"],
        daily_rate_cents=m["daily"], reference=m["reference"], note=m["note"])
# fmt: on


def test_seeded_recording_walk(world: Store) -> None:
    # fmt: off
    rng, models, counts = random.Random(20261227), [], {}
    v, n = ValidationError, NotFoundError
    faults: list[tuple[dict[str, Any], type[Exception], str]] = [
        ({"actor": "  "}, v, "blank"), ({"actor": "x" * 121}, v, "too_long"),
        ({"percent": 10, "daily": 100}, v, "bad_contract"),
        ({"percent": None, "daily": None}, v, "bad_contract"),
        ({"percent": 0, "daily": None}, v, "bad_int"),
        ({"percent": 91, "daily": None}, v, "bad_int"),
        ({"percent": None, "daily": -1}, v, "bad_money"), ({"note": 7}, v, "bad_text"),
        ({"reference": "x" * 101}, v, "too_long"),
        ({"starts": datetime(2026, 1, 1)}, v, "bad_time"),
        ({"ends": "2026-03-01T00:00:00.500Z"}, v, "bad_time"), ({"ends": BASE}, v, "bad_window"),
        ({"customer": "NOPE"}, n, "customer_not_found"),
        ({"category": "NOPE"}, n, "category_not_found")]
    for step in range(240):
        customer, category = rng.choice(list(CUST)), rng.choice(["POWER", "TOOL", "EMPTYCAT"])
        starts = day(rng.randrange(0, 150, 5), hours=rng.choice([0, 9]))
        ends = starts + timedelta(days=rng.randrange(5, 65, 5))
        percent, daily = ((rng.randint(1, 90), None) if rng.random() < 0.5
                          else (None, rng.choice([0, 100, 5000, 12000, 10**14])))
        model = ent(len(models) + 1, customer, category, starts, ends, percent=percent,
                    daily=daily, reference=rng.choice(["", "AGR-1", "ref"]),
                    note=rng.choice(["", "framework"]), actor=rng.choice(["tester", "ops"]))
        if rng.random() < 0.35:
            kwargs, error, code = rng.choice(faults)
            counts[code] = counts.get(code, 0) + 1
            with raises_code(error, code):
                rec(world, {**model, **kwargs}, actor=kwargs.get("actor"))
        elif any(m["customer"] == customer and m["category"] == category
                 and starts < m["ends"] and m["starts"] < ends for m in models):
            counts["overlap"] = counts.get("overlap", 0) + 1
            with raises_code(ConflictError, "contract_overlap"):
                rec(world, model)
        else:
            counts["recorded"] = counts.get("recorded", 0) + 1
            result, expected = rec(world, model), pub(model, BASE)
            del expected["state"]
            assert {k: val for k, val in result.items()
                    if k not in ("recorded_at", "state")} == expected
            models.append(model)
        assert audit_count(world) == len(models)
        if step % 20 == 19:
            as_of = day(75)
            got = cr.list_contracts(world, as_of=as_of)
            assert {**got, "contracts": cleaned(got["contracts"])} == listed(models, as_of)
            only = cr.list_contracts(world, customer_code=" ALPHA ", category_code="POWER",
                                     as_of=as_of)
            assert {**only, "contracts": cleaned(only["contracts"])} == listed(
                models, as_of, "ALPHA", "POWER")
    assert counts["recorded"] >= 20 and counts["overlap"] >= 5
    for code in ("bad_contract", "bad_int", "bad_money", "bad_time", "bad_window",
                  "customer_not_found", "category_not_found"):
        assert counts.get(code, 0) >= 2, counts
    # fmt: on


# fmt: off
SEED = [
    ent(1, "ALPHA", "POWER", day(0), day(31), percent=10, reference="A-1"),
    ent(2, "ALPHA", "POWER", day(31), day(59), daily=12000, reference="A-2"),
    ent(3, "ALPHA", "POWER", day(90), day(120), percent=90, reference="A-3"),
    ent(4, "ALPHA", "TOOL", day(14), day(45), daily=0, reference="A-4"),
    ent(5, "BETA", "POWER", day(0), day(364), percent=33, reference="B-1"),
    ent(6, "GAMMA", "POWER", day(0), day(364), percent=50, reference="G-1")]
def preview(models: list[dict[str, Any]], customer: str, codes: list[str],
            starts: datetime, ends: datetime) -> dict[str, Any]:
    whole, remainder = divmod(ends - starts, timedelta(days=1))
    days = max(whole + (1 if remainder > timedelta(hours=2) else 0), 1)
    lines, contract_rental, deposit = [], 0, 0
    for code in sorted(codes):
        category, rate, asset_deposit, _ = ASSETS[code]
        deposit += asset_deposit
        applied: dict[int, dict[str, Any]] = {}
        contract_days = contract_cents = 0
        for index in range(days):
            block = starts + timedelta(days=index)
            c = next((m for m in models if m["customer"] == customer
                      and m["category"] == category and m["starts"] <= block < m["ends"]), None)
            if c is None:
                continue
            if c["percent"] is not None:
                cut, rest = divmod(rate * c["percent"], 100)
                daily = rate - cut - (1 if rest >= 50 else 0)
            else:
                daily = int(c["daily"])
            contract_days, contract_cents = contract_days + 1, contract_cents + daily
            applied.setdefault(c["audit_id"], {
                "audit_id": c["audit_id"], "reference": c["reference"],
                "kind": "percent" if c["percent"] is not None else "fixed_daily",
                "percent": c["percent"], "contract_daily_rate_cents": daily,
                "starts_at": stamp(c["starts"]), "ends_at": stamp(c["ends"]),
                "days": 0})["days"] += 1
        amount = contract_cents + (days - contract_days) * rate
        contract_rental += amount
        lines.append({"asset_code": code, "category_code": category,
                      "standard_daily_rate_cents": rate, "contract_days": contract_days,
                      "standard_days": days - contract_days, "fully_covered": contract_days == days,
                      "contracts": list(applied.values()), "standard_cents": days * rate,
                      "contract_cents": amount, "saving_cents": days * rate - amount})
    standard = sum(line["standard_cents"] for line in lines)
    return {"customer_code": customer, "customer_blocked": bool(CUST[customer]),
            "starts_at": stamp(starts), "ends_at": stamp(ends), "days": days, "lines": lines,
            "fully_covered": all(line["fully_covered"] for line in lines),
            "standard_rental_cents": standard, "contract_rental_cents": contract_rental,
            "saving_cents": standard - contract_rental, "deposit_cents": deposit,
            "standard_upfront_cents": standard + deposit,
            "contract_upfront_cents": contract_rental + deposit}
def test_seeded_preview_model(world: Store) -> None:
    for model in SEED:
        rec(world, model)
    rng, counts = random.Random(4242), {}
    boundaries = [m[bound] for m in SEED for bound in ("starts", "ends")]
    for _ in range(140):
        customer, codes = rng.choice(list(CUST)), rng.sample(PRICE, rng.randint(1, 4))
        starts = (rng.choice(boundaries) + timedelta(hours=rng.choice([-25, -1, 0, 1, 23]))
                  if rng.random() < 0.6
                  else day(rng.randint(-10, 150), hours=rng.choice([0, 9, 23])))
        ends = starts + timedelta(hours=rng.choice(
            [1, 23, 24, 25, 26, 27, 47, 48, 50, 51, 72, 170, 24 * 30, 24 * 75 + 3]))
        zone = timezone(timedelta(hours=rng.choice([0, 2, -5])))
        shown = [f" {code} " if rng.random() < 0.3 else code for code in codes]
        result = cr.price_preview(world, customer, shown, starts.astimezone(zone),
                                  ends.astimezone(zone))
        assert result == preview(SEED, customer, codes, starts, ends)
        assert audit_count(world) == len(SEED)
        lines = result["lines"]
        flags = {"fully": result["fully_covered"], "negative": result["saving_cents"] < 0,
                 "blocked": result["customer_blocked"], "maintenance": "PUMP-1" in codes,
                 "partial": any(0 < line["contract_days"] < result["days"] for line in lines),
                 "uncovered": any(line["contract_days"] == 0 for line in lines),
                 "multi": any(len(line["contracts"]) > 1 for line in lines)}
        for key, flag in flags.items():
            counts[key] = counts.get(key, 0) + bool(flag)
    for key in ("fully", "negative", "blocked", "maintenance", "partial", "uncovered", "multi"):
        assert counts.get(key, 0) >= 3, counts
# fmt: on


def test_list_and_expiring_model(world: Store) -> None:
    # fmt: off
    models = [*SEED, ent(7, "BETA", "TOOL", day(10), day(40), percent=5),
              ent(8, "BETA", "TOOL", day(40), day(70), percent=6),
              ent(9, "GAMMA", "TOOL", day(-60), day(-30), daily=100),
              ent(10, "ALPHA", "EMPTYCAT", day(200), day(230), percent=15)]
    for model in models:
        rec(world, model)
    instants = sorted({m[bound] + timedelta(seconds=shift) for m in models
                       for bound in ("starts", "ends") for shift in (-1, 0, 1)})
    filters = [(None, None), ("ALPHA", None), (None, "TOOL"), ("BETA", "TOOL"),
               ("GAMMA", "EMPTYCAT"), (None, "EMPTYCAT")]
    for index, as_of in enumerate(instants):
        cust, cat = filters[index % len(filters)]
        got = cr.list_contracts(world, customer_code=cust, category_code=cat, as_of=as_of)
        assert {**got, "contracts": cleaned(got["contracts"])} == listed(
            models, as_of, cust, cat)
        if index % 3:
            continue
        for within in (0, 7, 30, 365):
            horizon = as_of + timedelta(days=within)
            expiring = sorted((m for m in models if m["starts"] <= as_of < m["ends"] <= horizon),
                              key=lambda m: (m["ends"], m["customer"], m["category"]))
            rows = []
            for model in expiring:
                remaining = model["ends"] - as_of
                renewal = any(o is not model and o["customer"] == model["customer"]
                              and o["category"] == model["category"]
                              and o["starts"] >= model["ends"] for o in models)
                rows.append(pub(model, as_of) | {
                    "days_remaining": remaining.days,
                    "seconds_remaining": int(remaining.total_seconds()),
                    "renewal_recorded": renewal})
            result = cr.expiring_contracts(world, within_days=within, as_of=as_of)
            assert {**result, "contracts": cleaned(result["contracts"])} == {
                "as_of": stamp(as_of), "within_days": within, "contracts": rows,
                "count": len(rows), "unreadable_records": 0,
                "unrenewed_count": sum(1 for row in rows if not row["renewal_recorded"])}
    assert audit_count(world) == len(models)
    with raises_code(NotFoundError, "customer_not_found"):
        cr.list_contracts(world, customer_code="NOPE")
    with raises_code(ValidationError, "blank"):
        cr.list_contracts(world, category_code="  ")
    with raises_code(ValidationError, "bad_time"):  # as_of judged before within_days
        cr.expiring_contracts(world, within_days=-1, as_of=datetime(2026, 1, 1))
    for bad in (-1, 3651, True, 1.5, "30", 10**5000):
        with raises_code(ValidationError, "bad_int") as caught:
            cr.expiring_contracts(world, within_days=bad)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    edge = datetime(9999, 12, 31, tzinfo=UTC)  # horizon past the last instant refuses
    with raises_code(ValidationError, "bad_time"):
        cr.expiring_contracts(world, within_days=1, as_of=edge)
    assert cr.expiring_contracts(world, within_days=0, as_of=edge)["count"] == 0
    # fmt: on


def test_validation_precedence_and_boundaries(world: Store) -> None:
    # fmt: off
    rec(world, ent(1, "ALPHA", "POWER", day(0), day(59), percent=10))
    base = ent(0, "ALPHA", "TOOL", day(0), day(31), percent=10)
    v, nf = ValidationError, NotFoundError
    stacked: list[tuple[dict[str, Any], type[Exception], str, str]] = [
        ({"actor": " ", "percent": 10, "daily": 1}, v, "blank", "actor"),
        ({"percent": 10, "daily": 1, "reference": "x" * 101}, v, "bad_contract", "exactly one"),
        ({"percent": 91, "reference": "x" * 101}, v, "bad_int", "percent"),
        ({"percent": None, "daily": -1, "note": "x" * 501}, v, "bad_money", "daily_rate_cents"),
        ({"reference": "x" * 101, "note": "x" * 501}, v, "too_long", "reference"),
        ({"note": 7, "starts": datetime(2026, 1, 1)}, v, "bad_text", "note"),
        ({"reference": None, "note": None}, v, "bad_text", "reference"),
        ({"note": None, "starts": None}, v, "bad_text", "note"),
        ({"starts": None, "ends": None}, v, "bad_time", "starts_at"),
        ({"ends": None}, v, "bad_time", "ends_at"),  # None never defaults
        ({"starts": datetime(2026, 1, 1), "ends": "junk"}, v, "bad_time", "starts_at"),
        ({"starts": day(31), "ends": day(31), "customer": "NOPE"}, v, "bad_window", "window"),
        ({"customer": "NOPE", "category": "NOPE"}, nf, "customer_not_found", "NOPE"),
        ({"customer": "bad code!", "category": "NOPE"}, v, "bad_code", "customer_code"),
        ({"category": "bad code!"}, v, "bad_code", "category_code"),
        ({"category": "NOPE"}, nf, "category_not_found", "NOPE")]
    for overrides, error, code, wording in stacked:
        with raises_code(error, code) as caught:
            rec(world, {**base, **overrides}, actor=overrides.get("actor"))
        assert wording in str(caught.value)
    bad_times: list[Any] = [
        datetime(2026, 1, 1), datetime(2026, 1, 1, tzinfo=OffsetlessTz()),
        datetime(2026, 1, 1, tzinfo=BrokenTz()), datetime(2026, 1, 1, tzinfo=WideTz()),
        day(0).replace(microsecond=500), "2026-01-01T00:00:00.500Z", "2026-01-01T00:00:00",
        "9999-12-31T23:00:00-02:00",
        datetime(9999, 12, 31, 23, tzinfo=timezone(timedelta(hours=-2)))]
    for bad in bad_times:
        with raises_code(ValidationError, "bad_time"):
            rec(world, {**base, "starts": bad})
    for overrides, code in (({"percent": 10**5000}, "bad_int"),
                            ({"percent": None, "daily": 10**5000}, "bad_money"),
                            ({"customer": "x" * 5000}, "too_long"),
                            ({"reference": "x" * 5000}, "too_long")):
        with raises_code(ValidationError, code) as caught:
            rec(world, {**base, **overrides})
        assert len(str(caught.value)) < 300
    assert audit_count(world) == 1
    starts, ends = day(31), day(33)
    cases: list[tuple[tuple[Any, ...], type[Exception], str]] = [
        (("bad code!", ["GEN-1"], datetime(2026, 2, 1), ends), v, "bad_code"),
        (("NOPE", ["GEN-1"], datetime(2026, 2, 1), ends), v, "bad_time"),
        (("ALPHA", [], ends, starts), v, "bad_window"),
        (("ALPHA", "GEN-1", starts, ends), v, "bad_code"),
        (("ALPHA", [], starts, ends), v, "empty_selection"),
        (("ALPHA", ["bad!"] * 1001, starts, ends), v, "selection_too_large"),
        (("NOPE", ["NOPE"], starts, ends), nf, "customer_not_found"),
        (("ALPHA", ["NOPE", "OLD-1"], starts, ends), nf, "not_found"),
        (("ALPHA", ["OLD-1", "NOPE"], starts, ends), StateError, "asset_unavailable"),
        (("ALPHA", ["GEN-1", "OLD-1", "GEN-1"], starts, ends), StateError, "asset_unavailable"),
        (("ALPHA", [" GEN-1 ", "GEN-1"], starts, ends), v, "duplicate_asset"),
        (("ALPHA", ["GEN-1"], day(0), day(3661)), v, "bad_window")]
    for args, error, code in cases:
        with raises_code(error, code):
            cr.price_preview(world, *args)
    assert cr.price_preview(world, "BETA", ["SAW-1"], day(0), day(3660))["days"] == 3660
    rec(world, ent(2, "ALPHA", "POWER", day(90), day(120), daily=10**14))
    with raises_code(ValidationError, "bad_money"):  # contract rental past the storable cap
        cr.price_preview(world, "ALPHA", ["GEN-1"], day(90), day(92))
    insert_asset(world, "BIG-1", 1, 1, daily_rate_cents=10**14, deposit_cents=0)
    world.connection.commit()
    with raises_code(ValidationError, "bad_money"):  # standard rental past the cap
        cr.price_preview(world, "BETA", ["BIG-1"], day(0), day(2))
    admitted = [
        ent(3, "BETA", "TOOL", day(0), day(31), percent=1, reference=" " + "r" * 100 + " ",
            note="n" * 500, actor=" " + "a" * 120 + " "),
        ent(4, "GAMMA", "TOOL", day(0), day(31), percent=90),
        ent(5, "BETA", "EMPTYCAT", day(0), day(31), daily=0),
        ent(6, "GAMMA", "EMPTYCAT", day(0), day(0, seconds=1), daily=10**14)]
    for model in admitted:
        result = rec(world, model)
        assert (result["reference"], result["recorded_by"]) == (
            model["reference"].strip(), model["actor"].strip())
    off = cr.record_contract(world, "tester", "ALPHA", "TOOL", "2026-01-01T02:00:00+02:00",
                             "2026-02-01T02:00:00+02:00", percent=10)
    assert (off["starts_at"], off["ends_at"]) == ("2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z")
    # fmt: on


def test_corrupt_marker_matrix(world: Store) -> None:
    # fmt: off
    rec(world, ent(1, "ALPHA", "POWER", day(0), day(364), percent=10))
    hand = {"category_code": "POWER", "kind": "percent", "percent": 25,
            "daily_rate_cents": None, "reference": " HAND-1 ", "note": "hand written",
            "starts_at": "2026-01-01T02:00:00+02:00", "ends_at": "2027-01-01T00:00:00Z",
            "extra": "ignored"}
    variants: list[Any] = [
        "not json", "[1, 2]", "{}", {k: val for k, val in hand.items() if k != "note"},
        {**hand, "kind": "fixed_daily"}, {**hand, "kind": "bogus"},
        {**hand, "percent": 0}, {**hand, "percent": 91}, {**hand, "percent": True},
        {**hand, "percent": 10.0}, {**hand, "daily_rate_cents": 100}, {**hand, "percent": None},
        {**hand, "percent": None, "kind": "fixed_daily", "daily_rate_cents": -1},
        {**hand, "percent": None, "kind": "fixed_daily", "daily_rate_cents": 10**14 + 1},
        {**hand, "category_code": "  "}, {**hand, "category_code": "bad code!"},
        {**hand, "category_code": 7}, {**hand, "reference": 7}, {**hand, "note": None},
        {**hand, "reference": "x" * 101},
        {**hand, "starts_at": "2026-01-01T00:00:00"},
        {**hand, "starts_at": "2026-01-01T00:00:00.500Z"},
        {**hand, "starts_at": 20260101}, {**hand, "ends_at": "2026-01-01T00:00:00Z"},
        b"\xff\xfe not json"]
    rows = [("customer", 2, json.dumps(hand)), ("asset", 1, json.dumps(hand)),
            ("customer", 999, json.dumps(hand))]
    rows += [("customer", 1, val if isinstance(val, (str, bytes)) else json.dumps(val))
             for val in variants]
    insert = ("INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
              "VALUES ('hand', ?, ?, ?, ?, '2026-01-02T00:00:00Z')")
    with world.transaction() as conn:
        for entity, entity_id, detail in rows:
            conn.execute(insert, (cr.CONTRACT_ACTION, entity, entity_id, detail))
        conn.execute(insert, ("other.action", "customer", 1, json.dumps(hand)))
    got = cr.list_contracts(world, as_of=day(31))
    assert got["count"] == 2 and got["unreadable_records"] == len(variants)
    b = next(c for c in got["contracts"] if c["customer_code"] == "BETA")
    assert (b["reference"], b["starts_at"], b["percent"], b["state"]) == (
        "HAND-1", "2026-01-01T00:00:00Z", 25, "active")
    assert cr.list_contracts(world, customer_code="ALPHA")["unreadable_records"] == len(variants)
    assert cr.list_contracts(world, customer_code="BETA")["unreadable_records"] == 0
    tools = cr.list_contracts(world, category_code="TOOL")
    assert tools["count"] == 0 and tools["unreadable_records"] == len(variants)
    expiring = cr.expiring_contracts(world, within_days=3650, as_of=day(31))
    assert expiring["unreadable_records"] == len(variants)
    before = audit_count(world)
    with raises_code(StateError, "contract_record_corrupt"):
        rec(world, ent(0, "ALPHA", "TOOL", day(400), day(430), percent=10))
    with raises_code(StateError, "contract_record_corrupt"):
        cr.price_preview(world, "ALPHA", ["GEN-1"], day(31), day(33))
    with raises_code(ConflictError, "contract_overlap"):  # the hand marker blocks BETA
        rec(world, ent(0, "BETA", "POWER", day(31), day(59), percent=10))
    assert audit_count(world) == before
    shown = cr.price_preview(world, "BETA", ["GEN-1"], day(31), day(33))
    assert (shown["contract_rental_cents"], shown["saving_cents"]) == (15000, 5000)
    # fmt: on


def test_current_register_and_cli_law(
    world: Store, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # fmt: off
    rec(world, ent(1, "ALPHA", "POWER", day(0), day(364), percent=10))
    rec(world, ent(2, "ALPHA", "TOOL", day(0), day(364), daily=1000))
    window = (day(31), day(33))
    def shown(customer: str = "ALPHA") -> dict[str, Any]:
        return cr.price_preview(world, customer, ["GEN-1", "SAW-1"], *window)
    def sql(text: str) -> None:
        with world.transaction() as conn:
            conn.execute(text)
    assert shown()["contract_rental_cents"] == 2 * 9000 + 2 * 1000
    sql("UPDATE customers SET name = 'Alpha Renamed', blocked = 1 WHERE code = 'ALPHA'")
    got = cr.list_contracts(world, customer_code="ALPHA", as_of=day(31))
    assert {c["customer_name"] for c in got["contracts"]} == {"Alpha Renamed"}
    assert shown()["customer_blocked"] is True
    for text in ("UPDATE assets SET daily_rate_cents = 20000 WHERE code = 'GEN-1'",
                 "UPDATE assets SET daily_rate_cents = 9999 WHERE code = 'SAW-1'"):
        sql(text)  # repricing: percent lines follow the new rate, fixed lines do not
    assert shown()["contract_rental_cents"] == 2 * 18000 + 2 * 1000
    sql("UPDATE assets SET category_id = 2 WHERE code = 'GEN-1'")  # recategorised: TOOL rate
    assert shown()["lines"][0]["category_code"] == "TOOL"
    assert shown()["contract_rental_cents"] == 2 * 1000 + 2 * 1000
    for text in ("UPDATE assets SET category_id = 1 WHERE code = 'GEN-1'",
                 "UPDATE categories SET code = 'PWR' WHERE code = 'POWER'"):
        sql(text)
    assert shown()["lines"][0]["contract_days"] == 0  # marker still names POWER: orphaned
    pwr = cr.list_contracts(world, category_code="PWR")
    assert pwr["count"] == 0 and pwr["unreadable_records"] == 0
    with raises_code(NotFoundError, "category_not_found"):
        cr.list_contracts(world, category_code="POWER")
    sql("UPDATE categories SET code = 'POWER' WHERE code = 'PWR'")
    sql("UPDATE customers SET code = 'ALPHA2' WHERE code = 'ALPHA'")
    with raises_code(NotFoundError, "customer_not_found"):
        cr.list_contracts(world, customer_code="ALPHA")
    assert cr.list_contracts(world, customer_code="ALPHA2")["count"] == 2
    sql("UPDATE assets SET status = 'retired' WHERE code = 'GEN-1'")
    with raises_code(StateError, "asset_unavailable"):
        shown("ALPHA2")
    sql("DELETE FROM customers WHERE code = 'ALPHA2'")  # markers vanish with the customer
    gone = cr.list_contracts(world)
    assert gone["count"] == 0 and gone["unreadable_records"] == 0
    db = str(tmp_path / "cli.db")
    seed_cli(db, capsys)  # TOOLS, DRILL-1 at 2500/day, CUST-1
    made = cli_ok(db, capsys, "contract-rate", "record", "CUST-1", "TOOLS",
                  "--from", "2026-01-01T00:00:00Z", "--to", "2026-03-01T00:00:00Z",
                  "--percent", "10", "--reference", "AGR-1")
    assert (made["kind"], made["percent"], made["reference"]) == ("percent", 10, "AGR-1")
    got = cli_ok(db, capsys, "contract-rate", "list", "--at", "2026-02-01T00:00:00Z")
    assert got["count"] == 1 and got["contracts"][0]["state"] == "active"
    status, document = run_cli_json(db, capsys, "contract-rate", "expiring",
                                    "--within-days", "30", "--at", "2026-02-15T00:00:00Z")
    assert status == 1 and document["unrenewed_count"] == 1
    assert document["contracts"][0]["days_remaining"] == 14
    feb = ("--from", "2026-02-02T09:00:00Z", "--to", "2026-02-04T09:00:00Z")
    previewed = cli_ok(db, capsys, "contract-rate", "preview", "CUST-1", "DRILL-1", *feb)
    assert (previewed["days"], previewed["standard_rental_cents"],
            previewed["contract_rental_cents"], previewed["saving_cents"],
            previewed["deposit_cents"], previewed["fully_covered"]) == (
        2, 5000, 4500, 500, 10000, True)
    cli_ok(db, capsys, "contract-rate", "record", "CUST-1", "TOOLS",
           "--from", "2026-03-01T00:00:00Z", "--to", "2026-04-01T00:00:00Z", "--percent", "20")
    status, document = run_cli_json(db, capsys, "contract-rate", "expiring",
                                    "--within-days", "30", "--at", "2026-02-15T00:00:00Z")
    assert status == 0 and document["contracts"][0]["renewal_recorded"] is True
    may = ("--from", "2026-05-01T00:00:00Z", "--to", "2026-06-01T00:00:00Z")
    refusals = [
        (("record", "CUST-1", "TOOLS", "--from", "2026-02-01T00:00:00Z",
          "--to", "2026-03-15T00:00:00Z", "--percent", "5"), 1, "contract_overlap"),
        (("record", "CUST-1", "TOOLS", *may, "--percent", "5", "--daily-rate", "80.00"),
         2, "bad_contract"),
        (("record", "NOPE", "TOOLS", *may, "--percent", "5"), 1, "customer_not_found"),
        (("record", "CUST-1", "NOPE", *may, "--percent", "5"), 1, "category_not_found"),
        (("preview", "CUST-1", "NOPE", *feb), 1, "not_found"),
        (("preview", "CUST-1", "DRILL-1", "DRILL-1", *feb), 2, "duplicate_asset"),
        (("expiring", "--within-days", "-1"), 2, "bad_int")]
    for args, status, code in refusals:
        got_status, document = run_cli_json(db, capsys, "contract-rate", *args)
        assert (got_status, document["error"]) == (status, code), args
    # fmt: on
