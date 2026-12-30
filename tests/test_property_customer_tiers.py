"""Property customer tiers: exact placement model over seeded history."""

from __future__ import annotations

import copy
import random
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    BrokenTz,
    OffsetlessTz,
    WideTz,
    audit_count,
    insert_customer,
    raises_code,
    run_cli_json,
    write_json_file,
)
from kitward import customer_tiers
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

# fmt: off
BASE = datetime(2026, 3, 15, 9, 0, tzinfo=timezone.utc)
CREATED = "2026-01-01T00:00:00Z"
LADDER = [{"name": "silver", "min_rentals": 2, "min_spend_cents": 50_000},
          {"name": "gold", "min_rentals": 4, "min_spend_cents": 200_000},
          {"name": "platinum", "min_rentals": 8, "min_spend_cents": 1_000_000}]
TIERS: dict[str, Any] = {"tiers": list(reversed(LADDER))}

def stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def new_customer(store: Store, world: list[dict[str, Any]], code: str,
                 name: str | None = None, blocked: int = 0) -> dict[str, Any]:
    ident = insert_customer(store, code, name=name, blocked=blocked)
    entry = {"id": ident, "code": code, "name": name or f"Customer {code}",
             "blocked": bool(blocked), "rentals": []}
    world.append(entry)
    return entry

def add_rental(store: Store, entry: dict[str, Any], out: datetime,
               returned: datetime | None, charges: list[tuple[str, int, datetime]],
               deposit: int = 0, payments: list[tuple[str, int, datetime]] = ()) -> None:
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents,"
        " created_at) VALUES (?, ?, ?, 'fulfilled', 0, ?)",
        (entry["id"], stamp(out), stamp(out + timedelta(days=30)), CREATED))
    reservation = int(cursor.lastrowid or 0)
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status,"
        " deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (reservation, stamp(out), stamp(out + timedelta(days=7)),
         stamp(returned) if returned else None,
         "returned" if returned else "out", deposit, CREATED))
    rental = int(cursor.lastrowid or 0)
    for kind, amount, created in charges:
        store.connection.execute(
            "INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, ?, ?, ?)",
            (rental, kind, amount, stamp(created)))
    for kind, amount, created in payments:
        store.connection.execute(
            "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, created_at)"
            " VALUES (?, ?, ?, ?, ?)", (entry["id"], rental, kind, amount, stamp(created)))
    entry["rentals"].append({"out": out, "returned": returned, "charges": charges})

def percent(part: int, total: int) -> float:
    if total <= 0 or part >= total:
        return 100.0
    if part <= 0:
        return 0.0
    return float((Decimal(part * 100) / Decimal(total)).quantize(
        Decimal("0.01"), ROUND_HALF_UP))

def expected(world: list[dict[str, Any]], ladder: list[dict[str, Any]],
             as_of: datetime, threshold: int = 80) -> dict[str, Any]:
    rows = []
    for entry in sorted(world, key=lambda item: item["code"]):
        seen = [r for r in entry["rentals"] if r["out"] <= as_of]
        completed = sum(1 for r in seen if r["returned"] is not None and r["returned"] <= as_of)
        spend = sum(amount for r in seen for _, amount, created in r["charges"]
                    if created <= as_of)
        qualified = [t for t in ladder if completed >= t["min_rentals"]
                     and spend >= t["min_spend_cents"]]
        current = qualified[-1] if qualified else None
        index = ladder.index(current) if current else -1
        nxt = ladder[index + 1] if index + 1 < len(ladder) else None
        progress = (min(percent(completed, nxt["min_rentals"]),
                        percent(spend, nxt["min_spend_cents"])) if nxt else None)
        returns = [r["returned"] for r in seen
                   if r["returned"] is not None and r["returned"] <= as_of]
        rows.append({
            "customer_code": entry["code"], "name": entry["name"],
            "blocked": entry["blocked"], "completed_rentals": completed,
            "rentals_out": sum(1 for r in seen
                               if r["returned"] is None or r["returned"] > as_of),
            "spend_cents": spend,
            "first_rental_at": stamp(min(r["out"] for r in seen)) if seen else None,
            "last_returned_at": stamp(max(returns)) if returns else None,
            "tier": current["name"] if current else None,
            "next_tier": nxt["name"] if nxt else None,
            "rentals_needed": max(0, nxt["min_rentals"] - completed) if nxt else None,
            "spend_needed_cents": max(0, nxt["min_spend_cents"] - spend) if nxt else None,
            "progress_percent": progress,
            "upgrade_candidate": progress is not None and progress >= threshold})
    def rollup(members: list[dict[str, Any]]) -> dict[str, Any]:
        return {"customer_count": len(members),
                "customer_codes": [r["customer_code"] for r in members],
                "completed_rentals": sum(r["completed_rentals"] for r in members),
                "spend_cents": sum(r["spend_cents"] for r in members)}
    candidates = sorted((r for r in rows if r["upgrade_candidate"]),
                        key=lambda r: (-r["progress_percent"], r["customer_code"]))
    untiered = [r for r in rows if r["tier"] is None]
    return {"as_of": stamp(as_of), "upgrade_threshold_percent": threshold,
            "customers": rows,
            "tiers": [{**tier, **rollup([r for r in rows if r["tier"] == tier["name"]])}
                      for tier in ladder],
            "untiered": rollup(untiered),
            "upgrade_candidates": [
                {key: r[key] for key in ("customer_code", "tier", "next_tier",
                 "progress_percent", "rentals_needed", "spend_needed_cents")}
                for r in candidates],
            "totals": {"customer_count": len(rows),
                       "tiered_count": len(rows) - len(untiered),
                       "untiered_count": len(untiered),
                       "completed_rentals": sum(r["completed_rentals"] for r in rows),
                       "rentals_out": sum(r["rentals_out"] for r in rows),
                       "spend_cents": sum(r["spend_cents"] for r in rows),
                       "upgrade_candidate_count": len(candidates)}}

def seeded_world(store: Store) -> list[dict[str, Any]]:
    rng = random.Random(20260315)  # noqa: S311 - seeded test data
    world: list[dict[str, Any]] = []
    specs = [("ALPHA", None, 0), ("BLOCKED", "=formula\nname", 1), ("EMPTY", None, 0),
             ("NEAR", "Ünïcode", 0), ("RICH", None, 0), ("FREQ", None, 0),
             ("TOP", None, 0), ("NEG", None, 0)]
    kinds = ["rental", "late", "damage", "cleaning", "delivery", "other"]
    for code, name, blocked in specs:
        entry = new_customer(store, world, code, name, blocked)
        for _ in range(0 if code == "EMPTY" else rng.randint(3, 11)):
            out = BASE + timedelta(days=rng.randint(-120, 20), hours=rng.randint(0, 23))
            returned = (None if rng.random() < 0.25 else
                        out + timedelta(days=rng.randint(0, 10), hours=rng.randint(0, 23)))
            charges = [(rng.choice(kinds), rng.choice(
                [-20_000, -1, 0, 1, 999, 25_000, 80_000, 250_000]),
                out + timedelta(days=rng.randint(-2, 40))) for _ in range(rng.randint(0, 3))]
            add_rental(store, entry, out, returned, charges,
                       deposit=rng.choice([0, 50_000]),
                       payments=[("payment", 10_000, out), ("deposit", 50_000, out)])
    return world

def test_seeded_report_model(store: Store) -> None:
    world = seeded_world(store)
    ladders = [LADDER,
               [{"name": "only", "min_rentals": 1, "min_spend_cents": 1}],
               [{"name": "spend", "min_rentals": 0, "min_spend_cents": 100_000},
                {"name": "both", "min_rentals": 5, "min_spend_cents": 100_000}],
               [{"name": "rentals", "min_rentals": 3, "min_spend_cents": 0},
                {"name": "rentals2", "min_rentals": 3, "min_spend_cents": 1}]]
    rng = random.Random(7)  # noqa: S311 - seeded test data
    seen = {"tiered": 0, "untiered": 0, "candidate": 0, "top": 0, "out": 0, "negative": 0}
    before = audit_count(store)
    for step in range(80):
        ladder = ladders[step % len(ladders)]
        as_of = BASE + timedelta(days=rng.randint(-130, 30), hours=rng.randint(0, 23))
        threshold = rng.choice([1, 50, 80, 95, 100])
        shuffled = {"tiers": rng.sample(ladder, len(ladder))}
        report = customer_tiers.tier_report(store, shuffled, as_of=as_of,
                                            upgrade_threshold_percent=threshold)
        assert report == expected(world, ladder, as_of, threshold)
        for row in report["customers"]:
            seen["tiered" if row["tier"] else "untiered"] += 1
            seen["candidate"] += row["upgrade_candidate"]
            seen["top"] += row["next_tier"] is None
            seen["out"] += row["rentals_out"] > 0
            seen["negative"] += row["spend_cents"] < 0
    assert audit_count(store) == before
    assert all(value >= 3 for value in seen.values()), seen

def test_validate_random_ladders() -> None:
    rng = random.Random(11)  # noqa: S311 - seeded test data
    for _ in range(120):
        ladder, rentals, spend = [], 0, 0
        for index in range(rng.randint(1, 6)):
            rentals += rng.choice([0, 1, 3])
            spend += rng.choice([0, 1, 10_000])
            if rentals == 0 and spend == 0:
                spend = 1
            ladder.append({"name": f"tier-{index}", "min_rentals": rentals,
                           "min_spend_cents": spend})
        # A repeated pair would not rise; keep only strictly rising prefixes.
        ladder = [t for i, t in enumerate(ladder) if i == 0 or
                  (t["min_rentals"], t["min_spend_cents"]) !=
                  (ladder[i - 1]["min_rentals"], ladder[i - 1]["min_spend_cents"])]
        raw = {"tiers": [{"name": f" {t['name']} ", "min_rentals": t["min_rentals"],
                          "min_spend_cents": t["min_spend_cents"]}
                         for t in rng.sample(ladder, len(ladder))]}
        snapshot = copy.deepcopy(raw)
        assert customer_tiers.validate_tiers(raw) == {"tiers": ladder,
                                                       "tier_count": len(ladder)}
        assert raw == snapshot

def test_validation_precedence_and_boundaries(store: Store) -> None:
    world: list[dict[str, Any]] = []
    new_customer(store, world, "CUST-1")
    good = {"name": "silver", "min_rentals": 1, "min_spend_cents": 1}
    cases: list[tuple[Any, str]] = [
        ("nope", "bad_tiers"), (None, "bad_tiers"), ([], "bad_tiers"),
        ({"extra": 1}, "unknown_field"), ({}, "bad_tiers"),
        ({"tiers": None}, "bad_tiers"), ({"tiers": ()}, "bad_tiers"),
        ({"tiers": [good] * 21}, "bad_tiers"), ({"tiers": ["x"]}, "bad_tiers"),
        ({"tiers": [{**good, "extra": 1}]}, "unknown_field"),
        ({"tiers": [{"name": "x"}]}, "bad_tiers"),
        ({"tiers": [{**good, "name": "bad name"}]}, "bad_code"),
        ({"tiers": [{**good, "name": ""}]}, "blank"),
        ({"tiers": [{**good, "name": "x" * 65}]}, "too_long"),
        ({"tiers": [good, {**good, "name": " silver "}]}, "duplicate_tier"),
        ({"tiers": [{**good, "min_rentals": -1}]}, "bad_int"),
        ({"tiers": [{**good, "min_rentals": 1_000_001}]}, "bad_int"),
        ({"tiers": [{**good, "min_rentals": 1.0}]}, "bad_int"),
        ({"tiers": [{**good, "min_rentals": 10**5000}]}, "bad_int"),
        ({"tiers": [{**good, "min_spend_cents": -1}]}, "bad_money"),
        ({"tiers": [{**good, "min_spend_cents": True}]}, "bad_money"),
        ({"tiers": [{**good, "min_spend_cents": 10**14 + 1}]}, "bad_money"),
        ({"tiers": [{**good, "min_rentals": 0, "min_spend_cents": 0}]}, "bad_tiers"),
        ({"tiers": [good, {"name": "gold", "min_rentals": 0,
                           "min_spend_cents": 2}]}, "tier_order"),
        ({"tiers": [good, dict(good, name="gold")]}, "tier_order")]
    for tiers, code in cases:
        with raises_code(ValidationError, code) as caught:
            customer_tiers.validate_tiers(tiers)
        assert len(str(caught.value)) < 300
    # Mixed-type keys refuse typed; huge refused values are described.
    for tiers in ({1: {}, "tiers": [good]}, {"tiers": [{**good, 1: 2}]}):
        with raises_code(ValidationError, "unknown_field") as caught:
            customer_tiers.validate_tiers(tiers)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    for tiers in ("x" * 5000, {"tiers": ["x" * 5000]}):
        with raises_code(ValidationError, "bad_tiers") as caught:
            customer_tiers.validate_tiers(tiers)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    # Unknown field beats missing, duplicate beats thresholds, name beats numbers.
    with raises_code(ValidationError, "unknown_field"):
        customer_tiers.validate_tiers({"tiers": [{"extra": 1}]})
    with raises_code(ValidationError, "duplicate_tier"):
        customer_tiers.validate_tiers({"tiers": [good, {**good, "min_rentals": -1}]})
    with raises_code(ValidationError, "bad_code"):
        customer_tiers.validate_tiers({"tiers": [{**good, "name": "bad name",
                                                  "min_rentals": -1}]})
    # Exact boundaries admitted; case-distinct names are distinct tiers.
    edge = {"tiers": [{"name": "Silver", "min_rentals": 1_000_000,
                       "min_spend_cents": 10**14},
                      {"name": "silver", "min_rentals": 0, "min_spend_cents": 0 + 1}]}
    assert customer_tiers.validate_tiers(edge)["tier_count"] == 2
    twenty = {"tiers": [{"name": f"t{i}", "min_rentals": i, "min_spend_cents": i}
                        for i in range(1, 21)]}
    assert customer_tiers.validate_tiers(twenty)["tier_count"] == 20
    # Report order: threshold, then tiers, then as_of; single: code first.
    for kwargs, tiers, code in [
            ({"upgrade_threshold_percent": 0}, {"tiers": []}, "bad_int"),
            ({"upgrade_threshold_percent": 10**5000}, TIERS, "bad_int"),
            ({"as_of": "garbage"}, {"tiers": []}, "bad_tiers"),
            ({"as_of": datetime(2026, 1, 1)}, TIERS, "bad_time"),
            ({"as_of": ""}, TIERS, "bad_time"), ({"as_of": 0}, TIERS, "bad_time"),
            ({"as_of": BASE.replace(tzinfo=OffsetlessTz())}, TIERS, "bad_time"),
            ({"as_of": BASE.replace(tzinfo=BrokenTz())}, TIERS, "bad_time"),
            ({"as_of": BASE.replace(tzinfo=WideTz())}, TIERS, "bad_time"),
            ({"as_of": BASE + timedelta(microseconds=500)}, TIERS, "bad_time"),
            ({"as_of": "2026-03-15T09:00:00.500Z"}, TIERS, "bad_time")]:
        with raises_code(ValidationError, code) as caught:
            customer_tiers.tier_report(store, tiers, **kwargs)
        assert len(str(caught.value)) < 300
    with raises_code(ValidationError, "bad_code"):
        customer_tiers.customer_tier(store, {"tiers": []}, "bad code")
    with raises_code(NotFoundError, "customer_not_found"):
        customer_tiers.customer_tier(store, TIERS, " GHOST ", as_of=BASE)
    for threshold in (1, 100):
        report = customer_tiers.tier_report(store, TIERS, as_of=BASE,
                                            upgrade_threshold_percent=threshold)
        assert report["upgrade_threshold_percent"] == threshold

def test_as_of_edges_and_progress_rounding(store: Store) -> None:
    world: list[dict[str, Any]] = []
    entry = new_customer(store, world, "EDGE-1")
    out, back = BASE - timedelta(days=2), BASE - timedelta(days=1)
    add_rental(store, entry, out, back,
               [("rental", 49_999, back), ("damage", 1, BASE),
                ("other", 500_000, BASE + timedelta(seconds=1))],
               deposit=999_999, payments=[("payment", 49_999, back)])
    add_rental(store, entry, BASE, None, [("rental", 1, BASE)])
    add_rental(store, entry, BASE + timedelta(seconds=1), BASE + timedelta(days=1),
               [("rental", 500_000, BASE)])
    report = customer_tiers.tier_report(store, TIERS, as_of=BASE)
    assert report == expected(world, LADDER, BASE)
    row = report["customers"][0]
    assert (row["completed_rentals"], row["rentals_out"], row["spend_cents"]) == (1, 1, 50_001)
    assert row["first_rental_at"] == stamp(out) and row["last_returned_at"] == stamp(back)
    # Offset spelling of the same instant reproduces the report exactly.
    offset = BASE.astimezone(timezone(timedelta(hours=2)))
    assert customer_tiers.tier_report(store, TIERS, as_of=offset) == report
    assert customer_tiers.tier_report(store, TIERS, as_of=stamp(BASE)) == report
    # Half-up progress: 1/800 of spend is 0.125 -> 0.13, capped axes at 100.
    tiers = {"tiers": [{"name": "far", "min_rentals": 1, "min_spend_cents": 800}]}
    tiny_world: list[dict[str, Any]] = []
    tiny = new_customer(store, tiny_world, "TINY-1")
    add_rental(store, tiny, out, back, [("rental", 1, back)])
    placed = customer_tiers.customer_tier(store, tiers, "TINY-1", as_of=BASE)
    assert placed["progress_percent"] == 0.13 and placed["spend_needed_cents"] == 799
    # Negative spend never reads as progress; zero-axis tier still needs the other.
    neg = new_customer(store, tiny_world, "NEG-1")
    add_rental(store, neg, out, back, [("damage", -5_000, back)])
    placed = customer_tiers.customer_tier(
        store, {"tiers": [{"name": "spend", "min_rentals": 0, "min_spend_cents": 1}]},
        "NEG-1", as_of=BASE)
    assert placed["tier"] is None and placed["progress_percent"] == 0.0
    assert placed["spend_needed_cents"] == 5_001

def test_current_register_single_and_rows(store: Store) -> None:
    world = seeded_world(store)
    before = audit_count(store)
    report = customer_tiers.tier_report(store, TIERS, as_of=BASE)
    rows = customer_tiers.tier_rows(report)
    assert rows == [{key: row[key] for key in (
        "customer_code", "name", "blocked", "completed_rentals", "rentals_out",
        "spend_cents", "tier", "next_tier", "rentals_needed", "spend_needed_cents",
        "progress_percent", "upgrade_candidate")} for row in report["customers"]]
    single = customer_tiers.customer_tier(store, TIERS, " ALPHA ", as_of=BASE)
    assert single == {"as_of": stamp(BASE),
                      **next(r for r in report["customers"]
                             if r["customer_code"] == "ALPHA")}
    for foreign in ({}, {"customers": "x"}, {"customers": [{}]},
                    {"customers": [{"customer_code": "A"}]}, [], None):
        with raises_code(ValidationError, "bad_report"):
            customer_tiers.tier_rows(foreign)  # type: ignore[arg-type]
    assert customer_tiers.tier_rows({"customers": []}) == []
    # Rename, recode and block flip are reflected at once; history follows.
    store.connection.execute(
        "UPDATE customers SET code = 'ALPHA-2', name = 'Renamed', blocked = 1"
        " WHERE code = 'ALPHA'")
    for entry in world:
        if entry["code"] == "ALPHA":
            entry.update(code="ALPHA-2", name="Renamed", blocked=True)
    assert customer_tiers.tier_report(store, TIERS, as_of=BASE) == expected(
        world, LADDER, BASE)
    with raises_code(NotFoundError, "customer_not_found"):
        customer_tiers.customer_tier(store, TIERS, "ALPHA", as_of=BASE)
    # A caller-edited ladder reprices placement immediately, storing nothing.
    edited = {"tiers": [{"name": "everyone", "min_rentals": 0, "min_spend_cents": 1}]}
    assert customer_tiers.tier_report(store, edited, as_of=BASE) == expected(
        world, edited["tiers"], BASE)
    assert audit_count(store) == before

def test_cli_tier_law(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db, world = str(tmp_path / "kitward.db"), []
    opened = Store.open(db)
    with opened.transaction():
        entry = new_customer(opened, world, "CLI-1")
        for index in range(2):
            out = BASE - timedelta(days=10 - index)
            add_rental(opened, entry, out, out + timedelta(days=1),
                       [("rental", 24_000, out)])
        new_customer(opened, world, "CLI-2")
    opened.close()
    tiers_file = write_json_file(tmp_path / "tiers.json", TIERS)
    code, validated = run_cli_json(db, capsys, "customer-tier", "validate",
                                   "--tiers-file", tiers_file)
    assert code == 0 and validated == {"tiers": LADDER, "tier_count": 3}
    code, report = run_cli_json(db, capsys, "customer-tier", "report",
                                "--tiers-file", tiers_file, "--at", stamp(BASE))
    assert code == 0 and report == expected(world, LADDER, BASE)
    code, rows = run_cli_json(db, capsys, "customer-tier", "rows",
                              "--tiers-file", tiers_file, "--at", stamp(BASE),
                              "--upgrade-threshold-percent", "95")
    assert code == 0 and [r["customer_code"] for r in rows] == ["CLI-1", "CLI-2"]
    assert rows[0]["progress_percent"] == 96.0 and rows[0]["upgrade_candidate"] is True
    code, single = run_cli_json(db, capsys, "customer-tier", "show", "CLI-1",
                                "--tiers-file", tiers_file, "--at", stamp(BASE))
    assert code == 0 and single["next_tier"] == "silver"
    assert single["spend_needed_cents"] == 2_000
    code, error = run_cli_json(db, capsys, "customer-tier", "show", "GHOST",
                               "--tiers-file", tiers_file, "--at", stamp(BASE))
    assert code == 1 and error["error"] == "customer_not_found"
    bad_file = write_json_file(tmp_path / "bad.json", {"tiers": []})
    code, error = run_cli_json(db, capsys, "customer-tier", "validate",
                               "--tiers-file", bad_file)
    assert code == 2 and error["error"] == "bad_tiers"
    code, error = run_cli_json(db, capsys, "customer-tier", "report",
                               "--tiers-file", tiers_file, "--at", stamp(BASE),
                               "--upgrade-threshold-percent", "0")
    assert code == 2 and error["error"] == "bad_int"
    code, error = run_cli_json(db, capsys, "customer-tier", "validate",
                               "--tiers-file", str(tmp_path / "missing.json"))
    assert code == 2 and error["error"] == "bad_file"
# fmt: on
