"""Property laws for asset condition scoring: an exact rational score
from inspections, damage (the larger of inspection and claim money,
never both) and photo evidence in a trailing window, compared with
the same score one period earlier. A rich seeded fleet is checked
whole-dict against a first-principles model across random parameter
combinations, then boundaries, validation, register and CLI pinned."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
# fmt: off
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    BrokenTz,
    OffsetlessTz,
    WideTz,
    audit_count,
    insert_category,
    insert_depot,
    raises_code,
    run_cli_json,
)
from kitward import asset_condition as cond
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
AS_OF = "2026-04-01T00:00:00Z"

def moment(text: str) -> datetime: return datetime.fromisoformat(text.replace("Z", "+00:00"))
def stamp(when: datetime) -> str: return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
def present(value: Fraction) -> float:
    exact = Decimal(value.numerator) / Decimal(value.denominator)
    return float(exact.quantize(Decimal("0.01"), ROUND_HALF_UP))
def band(score: Fraction) -> str:
    return "good" if score >= 85 else "fair" if score >= 70 else \
        "poor" if score >= 50 else "critical"

class World:
    """Seeded evidence, mirrored in memory for the exact model."""
    def __init__(self, store: Store) -> None:
        self.store = store
        self.run = store.connection.execute
        self.assets: list[dict[str, Any]] = []
        self.depots: dict[str, int] = {}
        self.categories: dict[str, int] = {}
        self.customer_id = int(store.connection.execute(
            "INSERT INTO customers(code, name, created_at) VALUES ('CUST-1', 'Customer', ?)",
            ("2025-01-01T00:00:00Z",)).lastrowid or 0)

    def asset(self, code: str, depot: str = "NORTH", category: str = "POWER",
              status: str = "available", replacement: int = 100000,
              created: str = "2025-01-01T00:00:00Z") -> dict[str, Any]:
        if depot not in self.depots:
            self.depots[depot] = insert_depot(self.store, depot)
        if category not in self.categories:
            self.categories[category] = insert_category(self.store, category)
        asset_id = int(self.store.connection.execute(
            "INSERT INTO assets(code, name, category_id, depot_id, daily_rate_cents, "
            "deposit_cents, replacement_cents, status, created_at) "
            "VALUES (?, ?, ?, ?, 10000, 50000, ?, ?, ?)", (code, f"Asset {code}",
            self.categories[category], self.depots[depot], replacement, status,
            created)).lastrowid or 0)
        entry = {"id": asset_id, "code": code, "depot": depot, "category": category,
                 "status": status, "replacement": replacement, "created": created,
                 "inspections": [], "claims": [], "lines": [], "photos": []}
        self.assets.append(entry)
        return entry
    def by_code(self, code: str) -> dict[str, Any]:
        return next(a for a in self.assets if a["code"] == code)
    def inspection(self, code: str, result: str, at: str, damage: int = 0) -> None:
        asset = self.by_code(code)
        self.run("INSERT INTO inspections(asset_id, result, damage_cents, created_at) "
                 "VALUES (?, ?, ?, ?)", (asset["id"], result, damage, at))
        asset["inspections"].append((result, damage, at))
    def rental(self, codes: list[str], returned: str | None, *,
               status: str = "returned", reservation_status: str = "fulfilled") -> int:
        reservation_id = int(self.store.connection.execute(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (?, '2026-03-01T00:00:00Z', '2026-03-10T00:00:00Z', ?, "
            "'2026-02-20T00:00:00Z')", (self.customer_id, reservation_status)).lastrowid or 0)
        for code in codes:
            self.run("INSERT INTO reservation_lines(reservation_id, asset_id, "
                     "daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 50000)",
                     (reservation_id, self.by_code(code)["id"]))
        rental_id = int(self.store.connection.execute(
            "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
            "created_at) VALUES (?, '2026-03-01T00:00:00Z', '2026-03-10T00:00:00Z', ?, ?, "
            "'2026-03-01T00:00:00Z')", (reservation_id, returned, status)).lastrowid or 0)
        if status == "returned" and returned is not None:
            for code in codes:
                self.by_code(code)["lines"].append((rental_id, returned))
        return rental_id
    def claim(self, code: str, rental_id: int, status: str, claimed: int,
              assessed: int | None, at: str) -> None:
        asset = self.by_code(code)
        self.run("INSERT INTO claims(rental_id, asset_id, status, claimed_cents, "
                 "assessed_cents, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                 (rental_id, asset["id"], status, claimed, assessed, at))
        asset["claims"].append((status, claimed, assessed, at))
    def _marker(self, asset: dict[str, Any], detail: str, registered: str) -> None:
        self.run("INSERT INTO audit_log(actor, action, entity, entity_id, detail, "
                 "created_at) VALUES ('tester', 'asset_photo.registered', 'asset', ?, ?, ?)",
                 (asset["id"], detail, registered))
    def photo(self, code: str, kind: str, taken: str, *,
              rental_id: int | None = None, registered: str | None = None) -> None:
        asset = self.by_code(code)
        detail = json.dumps({"kind": kind, "reference": f"photos/{code}-{kind}-{taken}.jpg",
                             "taken_at": taken, "rental_id": rental_id, "note": ""},
                            sort_keys=True)
        self._marker(asset, detail, registered or taken)
        asset["photos"].append((kind, taken, registered or taken, rental_id, True))
    def unreadable(self, code: str, registered: str) -> None:
        asset = self.by_code(code); self._marker(asset, "not json", registered)  # noqa: E702
        asset["photos"].append((None, None, registered, None, False))

def build_world(store: Store) -> World:
    w = World(store)
    t = lambda day: f"{day}T00:00:00Z"  # noqa: E731
    for code, depot, category, status, replacement, created in [
            ("GEN-1", "NORTH", "POWER", "available", 100000, "2025-01-01"),
            ("GEN-2", "SOUTH", "TOOL", "maintenance", 50000, "2025-06-01"),
            ("SAW-1", "NORTH", "TOOL", "retired", 0, "2025-01-01"),
            ("DRILL-1", "SOUTH", "POWER", "lost", 200000, "2026-03-15"),
            ("EDGE-1", "EAST", "TOOL", "available", 100000, "2025-01-01"),
            ("FUTURE-1", "EAST", "POWER", "available", 1000, "2027-01-01")]:
        w.asset(code, depot, category, status, replacement, t(created))
    for code, result, at, damage in [
            ("GEN-1", "pass", "2025-12-01", 0), ("GEN-1", "fail", "2026-03-01", 5000),
            ("GEN-1", "pass", "2026-03-01", 2500),  # tie: later id is latest
            ("GEN-1", "fail", "2026-05-01", 99999), ("GEN-2", "fail", "2025-12-15", 10000),
            ("GEN-2", "fail", "2026-03-15", 5000), ("DRILL-1", "fail", "2026-03-20", 150000),
            ("EDGE-1", "pass", "2026-03-01", 2), ("FUTURE-1", "fail", "2026-03-01", 500)]:
        w.inspection(code, result, t(at), damage)
    shared = w.rental(["GEN-1", "GEN-2"], t("2026-03-10"))
    second = w.rental(["GEN-1"], t("2026-03-25"))
    w.rental(["GEN-1"], None, status="out")
    w.rental(["GEN-1"], None)  # returned status, no stamp: invisible
    old = w.rental(["GEN-2"], t("2025-12-10"))
    saw = w.rental(["SAW-1"], t("2026-03-28"))
    edge = w.rental(["EDGE-1"], t("2026-03-05"), reservation_status="cancelled")
    for code, rental, status, claimed, assessed, at in [
            ("GEN-1", shared, "assessed", 30000, 12000, "2026-03-20"),
            ("GEN-1", shared, "rejected", 90000, 90000, "2026-03-21"),
            ("GEN-1", shared, "open", 1000, None, "2025-12-20"),
            ("GEN-2", shared, "settled", 40000, None, "2026-03-16"),
            ("SAW-1", saw, "approved", 7000, 7000, "2026-02-01"),
            ("DRILL-1", shared, "open", 10000, None, "2026-03-21")]:
        w.claim(code, rental, status, claimed, assessed, t(at))
    for code, kind, taken, rental, registered in [
            ("GEN-1", "inspection", "2026-03-01", None, None),
            ("GEN-1", "checkout", "2026-03-01", shared, None),
            ("GEN-1", "return", "2026-03-10", shared, "2026-04-05"),  # late filing
            ("GEN-1", "checkout", "2026-03-20", second, None),
            ("GEN-2", "return", "2026-03-10", shared, None),
            ("GEN-2", "checkout", "2025-12-01", old, None),
            ("GEN-2", "return", "2025-12-10", old, None),
            ("GEN-2", "inspection", "2025-12-15", None, "2026-03-20"),
            ("SAW-1", "checkout", "2026-03-20", saw, None),
            ("DRILL-1", "inspection", "2026-03-20", None, None),
            ("EDGE-1", "checkout", "2026-03-01", edge, None),
            ("EDGE-1", "return", "2026-03-05", edge, None),
            ("EDGE-1", "inspection", "2026-03-01", None, None),
            ("FUTURE-1", "inspection", "2026-03-01", None, None)]:
        w.photo(code, kind, t(taken), rental_id=rental,
                registered=t(registered) if registered else None)
    w.unreadable("GEN-1", t("2026-03-02"))
    w.unreadable("GEN-1", t("2026-06-01"))
    return w

def score_at(asset: dict[str, Any], when: datetime, window: int) -> tuple[dict[str, Any], Fraction]:
    start = when - timedelta(days=window)
    seen = [row for row in asset["inspections"] if start < moment(row[2]) <= when]
    fails = [row for row in seen if row[0] == "fail"]
    latest = seen[-1] if seen else None
    inspection_deduction = Fraction(15) if latest is None else (
        (Fraction(30) if latest[0] == "fail" else Fraction(0))
        + Fraction(len(fails) * 15, len(seen)))
    inspection_damage = sum(row[1] for row in seen)
    claim_damage = sum(row[2] if row[2] is not None else row[1] for row in asset["claims"]
                       if row[0] != "rejected" and start < moment(row[3]) <= when)
    damage = max(inspection_damage, claim_damage)
    replacement = asset["replacement"]
    ratio = Fraction(damage * 100, replacement) if replacement > 0 else None
    damage_deduction = min(Fraction(35), ratio * 2) if ratio is not None else (
        Fraction(35) if damage > 0 else Fraction(0))
    usable = [p for p in asset["photos"] if p[4] and moment(p[1]) <= when
              and moment(p[2]) <= when]
    lines = [line for line in asset["lines"] if start < moment(line[1]) <= when]
    missing = sum(1 for rental_id, _at in lines for kind in ("checkout", "return")
                  if not any(p[3] == rental_id and p[0] == kind for p in usable))
    sides = 2 * len(lines)
    photo_deduction = Fraction(missing * 15, sides) if sides else Fraction(0)
    inspection_photos = [p for p in usable if p[0] == "inspection" and start < moment(p[1])]
    if not inspection_photos:
        photo_deduction += 5
    score = max(Fraction(0), 100 - inspection_deduction - damage_deduction - photo_deduction)
    reasons = [name for name, holds in [
        ("no_recent_inspection", latest is None),
        ("latest_inspection_failed", latest is not None and latest[0] == "fail"),
        ("inspection_failures_in_window", bool(fails)), ("damage_in_window", damage > 0),
        ("missing_condition_photos", bool(missing)),
        ("no_inspection_photo", not inspection_photos)] if holds]
    entry = {"asset_code": asset["code"], "depot_code": asset["depot"],
             "category_code": asset["category"], "status": asset["status"],
             "condition_score": present(score), "band": band(score),
             "inspection_count": len(seen), "inspection_failures": len(fails),
             "latest_inspection_result": latest[0] if latest else None,
             "latest_inspection_at": latest[2] if latest else None,
             "inspection_deduction": present(inspection_deduction),
             "inspection_damage_cents": inspection_damage, "claim_damage_cents": claim_damage,
             "damage_cents": damage, "replacement_cents": replacement,
             "damage_ratio_percent": present(ratio) if ratio is not None else None,
             "damage_deduction": present(damage_deduction), "returned_lines": len(lines),
             "missing_photo_sides": missing, "photo_sides": sides,
             "inspection_photos": len(inspection_photos),
             "photo_deduction": present(photo_deduction), "reasons": reasons}
    return entry, score

def model(world: World, when: datetime, window: int, compare: int,
          threshold: int) -> dict[str, Any]:
    previous = when - timedelta(days=compare)
    scored: list[tuple[dict[str, Any], Fraction, Fraction | None]] = []
    excluded = sum(1 for asset in world.assets if moment(asset["created"]) > when)
    for asset in sorted(world.assets, key=lambda row: row["code"]):
        if moment(asset["created"]) > when:
            continue
        entry, score = score_at(asset, when, window)
        change: Fraction | None = None
        if moment(asset["created"]) <= previous:
            _old, old_score = score_at(asset, previous, window)
            change = score - old_score
            entry["previous_score"] = present(old_score)
            entry["score_change"] = present(change)
        else:
            entry["previous_score"] = None
            entry["score_change"] = None
        entry["deteriorating"] = change is not None and change <= -threshold
        if entry["deteriorating"]:
            entry["reasons"] = [*entry["reasons"], "deteriorating"]
        scored.append((entry, score, change))
    scored.sort(key=lambda item: (item[1], item[2] is None,
                                  item[2] or Fraction(0), item[0]["asset_code"]))
    entries = [entry for entry, _s, _c in scored]
    deteriorating = [entry["asset_code"] for entry in entries if entry["deteriorating"]]
    def rollup(key: str) -> list[dict[str, Any]]:
        groups: dict[str, list[dict[str, Any]]] = {}
        for entry in entries:
            groups.setdefault(entry[key], []).append(entry)
        return [{key: name, "asset_count": len(group),
                 "deteriorating_count": sum(1 for e in group if e["deteriorating"]),
                 "critical_count": sum(1 for e in group if e["band"] == "critical")}
                for name, group in sorted(groups.items())]
    unreadable = sum(1 for asset in world.assets for photo in asset["photos"]
                     if not photo[4] and moment(photo[2]) <= when)
    average = present(sum((s for _e, s, _c in scored), Fraction(0)) / len(scored)) \
        if scored else None
    return {"as_of": stamp(when), "window_days": window, "compare_days": compare,
            "deterioration_threshold": threshold, "assets": entries,
            "asset_count": len(entries), "average_score": average,
            "by_band": {name: sum(1 for e in entries if e["band"] == name)
                        for name in ("good", "fair", "poor", "critical")},
            "deteriorating": deteriorating, "deteriorating_count": len(deteriorating),
            "by_depot": rollup("depot_code"), "by_category": rollup("category_code"),
            "unreadable_photo_records": unreadable, "excluded_not_in_service": excluded}

def test_seeded_sweep_exact_model(store: Store) -> None:
    world = build_world(store); before = audit_count(store)  # noqa: E702
    rng = random.Random(20260401)
    origin = datetime(2025, 1, 1, tzinfo=UTC)
    counters = dict.fromkeys(("deteriorating", "excluded", "young", "critical",
                              "good", "unreadable"), 0)
    for _ in range(160):
        when = origin + timedelta(days=rng.randrange(0, 920),
                                  seconds=rng.choice([0, 1, 3600, 86399]))
        window = rng.choice([1, 7, 30, 90, 365, 730, 3650])
        compare = rng.choice([1, 30, 90, 365])
        threshold = rng.choice([1, 5, 10, 25, 100])
        expected = model(world, when, window, compare, threshold)
        result = cond.condition_report(store, as_of=stamp(when), window_days=window,
                                       compare_days=compare, deterioration_threshold=threshold)
        assert result == expected
        counters["deteriorating"] += bool(expected["deteriorating"])
        counters["excluded"] += bool(expected["excluded_not_in_service"])
        counters["young"] += any(e["previous_score"] is None for e in expected["assets"])
        counters["critical"] += bool(expected["by_band"]["critical"])
        counters["good"] += bool(expected["by_band"]["good"])
        counters["unreadable"] += bool(expected["unreadable_photo_records"])
    assert audit_count(store) == before and counters["excluded"] >= 50
    assert all(counters[name] >= 10 for name in counters if name != "excluded")
    # Single view and deterioration list agree with the same model.
    expected = model(world, moment(AS_OF), 365, 90, 10)
    single = cond.asset_condition(store, " GEN-1 ", as_of=AS_OF)
    row = next(e for e in expected["assets"] if e["asset_code"] == "GEN-1")
    assert single == {"as_of": AS_OF, "window_days": 365, "compare_days": 90,
                      "deterioration_threshold": 10, **row}
    listed = cond.deterioration_list(store, as_of=AS_OF)
    falling = sorted((e for e in expected["assets"] if e["deteriorating"]),
                     key=lambda e: (e["score_change"], e["asset_code"]))
    assert listed == {"as_of": AS_OF, "window_days": 365, "compare_days": 90,
                      "deterioration_threshold": 10, "assets": falling,
                      "deteriorating": [e["asset_code"] for e in falling],
                      "deteriorating_count": len(falling),
                      "unreadable_photo_records": expected["unreadable_photo_records"]}

def test_boundaries_bands_and_caps(store: Store) -> None:
    world = World(store)
    # Window start exclusive, as_of inclusive, on every evidence kind.
    world.asset("BND-1")
    world.inspection("BND-1", "fail", "2025-04-01T00:00:00Z", 50000)  # at start: invisible
    world.inspection("BND-1", "pass", AS_OF)  # at as_of: counted
    rental = world.rental(["BND-1"], "2025-04-01T00:00:00Z")  # returned at start: no line
    world.claim("BND-1", rental, "open", 40000, None, "2025-04-01T00:00:00Z")
    world.photo("BND-1", "inspection", "2025-04-01T00:00:00Z")  # taken at start: no credit
    result = cond.asset_condition(store, "BND-1", as_of=AS_OF)
    assert (result["inspection_count"], result["damage_cents"]) == (1, 0)
    assert (result["returned_lines"], result["inspection_photos"]) == (0, 0)
    assert result["condition_score"] == 95.0  # only the missing inspection photo
    # A 366-day window reaches one day earlier and sees all of it.
    wider = cond.asset_condition(store, "BND-1", as_of=AS_OF, window_days=366)
    assert wider["inspection_count"] == 2 and wider["latest_inspection_result"] == "pass"
    assert (wider["damage_cents"], wider["returned_lines"],
            wider["inspection_photos"]) == (50000, 1, 1)
    # Presentation rounding never lifts a band: 84.996 shows 85.0, stays fair.
    world.asset("EDGE-85")
    world.claim("EDGE-85", rental, "open", 2, None, "2026-03-01T00:00:00Z")
    world.photo("EDGE-85", "inspection", "2026-03-01T00:00:00Z")
    edge = cond.asset_condition(store, "EDGE-85", as_of=AS_OF)
    assert edge["condition_score"] == 85.0 and edge["band"] == "fair"  # 100-15-0.004
    world.asset("EDGE-70"); world.photo("EDGE-70", "inspection", "2026-03-01T00:00:00Z")  # noqa: E702
    exact70 = cond.asset_condition(store, "EDGE-70", as_of=AS_OF)
    assert exact70["condition_score"] == 85.0 and exact70["band"] == "good"  # no inspection
    # Damage deduction caps at 35 and the score floors at zero.
    world.asset("WRECK-1", replacement=1000)
    world.inspection("WRECK-1", "fail", "2026-03-01T00:00:00Z", 999999)
    wreck_rental = world.rental(["WRECK-1"], "2026-03-10T00:00:00Z")
    world.claim("WRECK-1", wreck_rental, "assessed", 888888, 888888, "2026-03-11T00:00:00Z")
    wreck = cond.asset_condition(store, "WRECK-1", as_of=AS_OF)
    assert wreck["damage_cents"] == 999999  # larger source, never the sum
    assert wreck["damage_deduction"] == 35.0 and wreck["condition_score"] == 0.0
    assert wreck["band"] == "critical" and wreck["damage_ratio_percent"] == 99999.9
    # Born at the comparison instant: previous exists; a second later, none.
    world.asset("BORN-1", created="2026-01-01T00:00:00Z")
    born = cond.asset_condition(store, "BORN-1", as_of=AS_OF)
    assert born["previous_score"] == 80.0 and born["score_change"] == 0.0
    world.asset("BORN-2", created="2026-01-01T00:00:01Z")  # one second too young
    young = cond.asset_condition(store, "BORN-2", as_of=AS_OF)
    assert young["previous_score"] is None and young["deteriorating"] is False
    world.asset("FALL-1"); world.inspection("FALL-1", "pass", "2025-12-01T00:00:00Z")  # noqa: E702
    world.photo("FALL-1", "inspection", "2025-12-01T00:00:00Z")
    world.rental(["FALL-1"], "2026-03-10T00:00:00Z")  # both sides missing: fall of 15
    for threshold, falling in ((15, True), (16, False)):
        result = cond.asset_condition(store, "FALL-1", as_of=AS_OF,
                                      deterioration_threshold=threshold)
        assert result["deteriorating"] is falling

def test_validation_precedence_and_boundaries(store: Store) -> None:
    build_world(store); before = audit_count(store)  # noqa: E702
    # as_of judged before window, window before compare, compare before threshold.
    for kwargs, code in [
            ({"as_of": "garbage", "window_days": 0}, "bad_time"),
            ({"window_days": 0, "compare_days": 0}, "bad_int"),
            ({"compare_days": 0, "deterioration_threshold": 0}, "bad_int"),
            ({"as_of": "2026-04-01T00:00:00.500Z"}, "bad_time"),
            ({"as_of": datetime(2026, 4, 1, 0, 0, 0, 500000, tzinfo=UTC)}, "bad_time"),
            ({"as_of": datetime(2026, 4, 1)}, "bad_time"),
            ({"as_of": ""}, "bad_time"), ({"as_of": "2026-04-01"}, "bad_time"),
            ({"as_of": 20260401}, "bad_time"), ({"as_of": b"2026-04-01"}, "bad_time"),
            ({"as_of": True}, "bad_time"), ({"as_of": "x" * 5000}, "bad_time"),
            ({"as_of": datetime(2026, 4, 1, tzinfo=OffsetlessTz())}, "bad_time"),
            ({"as_of": datetime(2026, 4, 1, tzinfo=BrokenTz())}, "bad_time"),
            ({"as_of": datetime(2026, 4, 1, tzinfo=WideTz())}, "bad_time")]:
        with raises_code(ValidationError, code) as caught:
            cond.condition_report(store, **kwargs)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    for field in ("window_days", "compare_days"):
        for bad in (0, -1, 3651, True, 1.5, "365", None, 10**5000):
            with raises_code(ValidationError, "bad_int") as caught:
                cond.condition_report(store, **{field: bad})  # type: ignore[arg-type]
            assert len(str(caught.value)) < 300
    for bad in (0, -1, 101, False, 2.5, "10", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            cond.condition_report(store, deterioration_threshold=bad)  # type: ignore[arg-type]
    # Exact bounds admitted; offset spellings reproduce the report.
    for field, value in (("window_days", 1), ("window_days", 3650), ("compare_days", 1),
                         ("compare_days", 3650), ("deterioration_threshold", 1),
                         ("deterioration_threshold", 100)):
        report = cond.condition_report(store, as_of=AS_OF, **{field: value})
        assert report["asset_count"] == 5
    offset = cond.condition_report(store, as_of="2026-04-01T02:00:00+02:00")
    assert offset == cond.condition_report(store, as_of=AS_OF) == \
        cond.condition_report(store, as_of=moment(AS_OF))
    # Single view: code shape, then parameters, then existence, then birth.
    for args, kwargs, error, code in [
            (("not a code!",), {"window_days": 0}, ValidationError, "bad_code"),
            (("NOPE-1",), {"window_days": 0}, ValidationError, "bad_int"),
            (("gen-1",), {"as_of": AS_OF}, NotFoundError, "asset_not_found"),
            (("FUTURE-1",), {"as_of": AS_OF}, ValidationError, "bad_time")]:
        with raises_code(error, code):
            cond.asset_condition(store, *args, **kwargs)
    assert audit_count(store) == before

def test_rows_foreign_and_current_register(store: Store) -> None:
    world = build_world(store); report = cond.condition_report(store, as_of=AS_OF)  # noqa: E702
    rows = cond.condition_rows(report)
    keys = ("asset_code", "depot_code", "category_code", "status", "condition_score", "band",
            "previous_score", "score_change", "deteriorating", "inspection_count",
            "inspection_failures", "damage_cents", "missing_photo_sides")
    assert rows == [{key: entry[key] for key in keys} for entry in report["assets"]]
    assert list(rows[0]) == list(keys) and len(rows) == report["asset_count"]
    for foreign in ({}, {"assets": "nope"}, {"assets": [42]},
                    {"assets": [{"depot_code": "NORTH"}]}, [], "nope", None):
        with raises_code(ValidationError, "bad_report"):
            cond.condition_rows(foreign)  # type: ignore[arg-type]
    # Current register wins: recode, move, restatus and reprice at once;
    # photos follow the asset id, so evidence survives the recode.
    gen = world.by_code("GEN-1"); store.connection.execute(  # noqa: E702
        "UPDATE assets SET code = 'GEN-9', depot_id = ?, category_id = ?, "
        "status = 'maintenance', replacement_cents = 200000 WHERE id = ?",
        (world.depots["SOUTH"], world.categories["TOOL"], gen["id"]))
    gen.update(code="GEN-9", depot="SOUTH", category="TOOL", status="maintenance",
               replacement=200000)
    assert cond.condition_report(store, as_of=AS_OF) == model(world, moment(AS_OF), 365, 90, 10)
    with raises_code(NotFoundError, "asset_not_found"):
        cond.asset_condition(store, "GEN-1", as_of=AS_OF)
    # Claim status is current state: rejecting reprices even a past score.
    store.connection.execute(
        "UPDATE claims SET status = 'rejected' WHERE asset_id = ? AND status = 'assessed'",
        (gen["id"],))
    gen["claims"] = [("rejected" if row[0] == "assessed" else row[0], *row[1:])
                     for row in gen["claims"]]
    assert cond.condition_report(store, as_of=AS_OF) == model(world, moment(AS_OF), 365, 90, 10)
    # A late-filed return photo changes later scores, never earlier ones.
    early = cond.asset_condition(store, "GEN-9", as_of=AS_OF)  # late filing below
    late = cond.asset_condition(store, "GEN-9", as_of="2026-04-06T00:00:00Z")
    assert late["missing_photo_sides"] == early["missing_photo_sides"] - 1

def test_empty_early_and_default_instant(store: Store) -> None:
    empty = cond.condition_report(store, as_of=AS_OF)
    assert empty == {"as_of": AS_OF, "window_days": 365, "compare_days": 90,
                     "deterioration_threshold": 10, "assets": [], "asset_count": 0,
                     "average_score": None, "deteriorating": [], "deteriorating_count": 0,
                     "by_band": {"good": 0, "fair": 0, "poor": 0, "critical": 0},
                     "by_depot": [], "by_category": [], "unreadable_photo_records": 0,
                     "excluded_not_in_service": 0}
    world = build_world(store)
    for text, count in (("2024-12-31T23:59:59Z", 0), ("2025-01-01T00:00:00Z", 3)):
        report = cond.condition_report(store, as_of=text)
        assert report == model(world, moment(text), 365, 90, 10)
        assert report["asset_count"] == count  # created exactly at as_of is in service
    assert report["excluded_not_in_service"] == 3; now = cond.condition_report(store)  # noqa: E702
    assert now["asset_count"] + now["excluded_not_in_service"] == 6
    assert now["average_score"] is not None and now["window_days"] == 365

def test_cli_law(store: Store, tmp_path: Path,
                 capsys: pytest.CaptureFixture[str]) -> None:
    world = build_world(store); db = str(tmp_path / "kitward.db")  # noqa: E702
    expected = model(world, moment(AS_OF), 365, 90, 10)
    code, doc = run_cli_json(db, capsys, "report", "condition", "--at", AS_OF)
    assert code == 1 and doc == expected  # deteriorating assets present
    code, rows = run_cli_json(db, capsys, "report", "condition-rows", "--at", AS_OF)
    assert code == 1 and rows == cond.condition_rows(expected)
    code, listed = run_cli_json(db, capsys, "report", "deterioration", "--at", AS_OF)
    assert code == 1 and listed == cond.deterioration_list(store, as_of=AS_OF)  # steepest first
    code, calm = run_cli_json(db, capsys, "report", "condition", "--at", AS_OF,
                              "--deterioration-threshold", "100")
    assert code == 0 and calm["deteriorating"] == []
    gen = next(e for e in expected["assets"] if e["asset_code"] == "GEN-1")
    code, single = run_cli_json(db, capsys, "asset", "condition", "GEN-1", "--at", AS_OF)
    assert code == (1 if gen["deteriorating"] else 0)
    assert single == {"as_of": AS_OF, "window_days": 365, "compare_days": 90,
                      "deterioration_threshold": 10, **gen}
    code, windowed = run_cli_json(
        db, capsys, "asset", "condition", "GEN-1", "--at", AS_OF, "--window-days", "30",
        "--compare-days", "7", "--deterioration-threshold", "5")
    assert windowed == cond.asset_condition(
        store, "GEN-1", as_of=AS_OF, window_days=30, compare_days=7,
        deterioration_threshold=5)
    assert code == (1 if windowed["deteriorating"] else 0)
    for args, exit_code, error in [
            (("asset", "condition", "NOPE-1", "--at", AS_OF), 1, "asset_not_found"),
            (("asset", "condition", "FUTURE-1", "--at", AS_OF), 2, "bad_time"),
            (("report", "condition", "--at", AS_OF, "--window-days", "0"), 2, "bad_int"),
            (("report", "deterioration", "--at", AS_OF, "--deterioration-threshold",
              "101"), 2, "bad_int")]:
        code, doc = run_cli_json(db, capsys, *args)
        assert code == exit_code and doc["error"] == error, (args, doc)
    with pytest.raises(SystemExit) as caught:  # argparse refuses a garbage --at
        run_cli_json(db, capsys, "asset", "condition", "GEN-1", "--at", "garbage")
    assert caught.value.code == 2
