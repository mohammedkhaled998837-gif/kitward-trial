"""Property retention cohorts: whole-report first-principles model."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
# fmt: off
from __future__ import annotations

import random
from datetime import date, datetime, timedelta, timezone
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
    insert_customer,
    insert_payment,
    raises_code,
    run_cli_json,
)
from kitward.customer_retention import cohort_retention, retention_report, retention_rows
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
SEC = timedelta(seconds=1)

def _text(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")

def _dt(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)

def _two(value: Fraction) -> float:
    return float((Decimal(value.numerator) / Decimal(value.denominator)).quantize(
        Decimal("0.01"), ROUND_HALF_UP))

def _percent(part: int, total: int) -> float | None:
    return None if total <= 0 else _two(Fraction(part * 100, total))

def _month(moment: datetime) -> int:
    return moment.year * 12 + moment.month - 1

def _label(index: int) -> str:
    return f"{index // 12:04d}-{index % 12 + 1:02d}"

class World:
    """Seeded customers/rentals plus the exact data the model judges from."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.customers: dict[str, dict[str, Any]] = {}
        self.rentals: list[dict[str, Any]] = []

    def customer(self, code: str, registered: str, *, name: str | None = None,
                 blocked: int = 0) -> int:
        cid = insert_customer(self.store, code, blocked=blocked,
                              name=name if name is not None else f"Customer {code}")
        self.store.connection.execute(
            "UPDATE customers SET created_at = ? WHERE id = ?", (registered, cid))
        self.customers[code] = {"id": cid, "registered": _dt(registered)}
        return cid

    def rental(self, code: str, out: str, returned: str | None,
               charges: list[tuple[int, str]] | None = None, *,
               deposit_held: int = 0, noise: bool = False) -> int:
        ends = returned or _text(_dt(out) + timedelta(days=7))
        if ends <= out:
            ends = _text(_dt(out) + timedelta(hours=1))
        cursor = self.store.connection.execute(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, "
            "quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, 'fulfilled', "
            "0, ?, ?)", (self.customers[code]["id"], out, ends, deposit_held, out))
        reservation_id = int(cursor.lastrowid or 0)
        cursor = self.store.connection.execute(
            "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
            "status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (reservation_id, out, ends, returned,
             "returned" if returned else "out", deposit_held, out))
        rental_id = int(cursor.lastrowid or 0)
        kinds = ("rental", "late", "damage", "cleaning", "delivery", "other")
        seeded = []
        for index, (amount, created) in enumerate(charges or []):
            self.store.connection.execute(
                "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
                "VALUES (?, ?, ?, '', ?)",
                (rental_id, kinds[index % len(kinds)], amount, created))
            seeded.append((amount, _dt(created)))
        if noise:  # Custody and settlements must never count as spend.
            insert_payment(self.store, self.customers[code]["id"], rental_id,
                           "deposit", 999999, out)
            insert_payment(self.store, self.customers[code]["id"], rental_id,
                           "payment", 888888, out)
        self.rentals.append({"code": code, "out": _dt(out),
                             "returned": _dt(returned) if returned else None,
                             "charges": seeded})
        return rental_id

def _model(world: World, as_of: datetime, limit: int | None = None) -> dict[str, Any]:
    completed = [r for r in world.rentals
                 if r["returned"] is not None and r["returned"] <= as_of]
    active: dict[str, set[int]] = {}
    cohort_of: dict[str, int] = {}
    for rental in sorted(completed, key=lambda r: (r["code"], r["out"])):
        month = _month(rental["out"])
        active.setdefault(rental["code"], set()).add(month)
        cohort_of.setdefault(rental["code"], month)
    rows = []
    for cohort in sorted(set(cohort_of.values())):
        codes = sorted(c for c, m in cohort_of.items() if m == cohort)
        cells = []
        for offset in range(_month(as_of) - cohort + 1):
            period = cohort + offset
            here = [r for r in completed
                    if cohort_of[r["code"]] == cohort and _month(r["out"]) == period]
            retained = len({r["code"] for r in here})
            cells.append({
                "offset": offset, "period": _label(period),
                "complete": _month_start(period + 1) <= as_of,
                "retained_customers": retained,
                "retention_percent": _percent(retained, len(codes)),
                "rentals": len(here),
                "spend_cents": sum(amount for r in here
                                   for amount, created in r["charges"]
                                   if created <= as_of)})
        repeat = sum(1 for c in codes if len(active[c]) >= 2)
        rows.append({
            "cohort": _label(cohort), "cohort_size": len(codes),
            "customer_codes": codes, "repeat_customers": repeat,
            "repeat_rate_percent": _percent(repeat, len(codes)),
            "rentals": sum(c["rentals"] for c in cells),
            "spend_cents": sum(c["spend_cents"] for c in cells), "cells": cells})
    by_offset = []
    for offset in sorted({c["offset"] for row in rows for c in row["cells"]
                          if c["complete"]}):
        pairs = [(row, c) for row in rows for c in row["cells"]
                 if c["complete"] and c["offset"] == offset]
        customers = sum(row["cohort_size"] for row, _ in pairs)
        retained = sum(c["retained_customers"] for _, c in pairs)
        by_offset.append({
            "offset": offset, "cohort_count": len(pairs),
            "cohort_customers": customers, "retained_customers": retained,
            "retention_percent": _percent(retained, customers),
            "rentals": sum(c["rentals"] for _, c in pairs),
            "spend_cents": sum(c["spend_cents"] for _, c in pairs)})
    registered = {c for c, d in world.customers.items() if d["registered"] <= as_of}
    cohort_customers = sum(row["cohort_size"] for row in rows)
    repeat = sum(row["repeat_customers"] for row in rows)
    spend = sum(row["spend_cents"] for row in rows)
    return {
        "as_of": _text(as_of),
        "cohorts": rows[-limit:] if limit is not None else rows,
        "by_offset": by_offset,
        "totals": {
            "customer_count": len(registered),
            "cohort_customer_count": cohort_customers,
            "never_rented_count": len(registered - active.keys()),
            "excluded_not_yet_registered_count": len(world.customers) - len(registered),
            "cohort_count": len(rows),
            "completed_rentals": sum(row["rentals"] for row in rows),
            "spend_cents": spend, "repeat_customers": repeat,
            "repeat_rate_percent": _percent(repeat, cohort_customers),
            "average_active_months": (_two(Fraction(
                sum(len(m) for m in active.values()), cohort_customers))
                if cohort_customers else None),
            "spend_per_cohort_customer_cents": (
                _two(Fraction(spend, cohort_customers)) if cohort_customers else None)}}

def _month_start(index: int) -> datetime:
    return datetime(index // 12, index % 12 + 1, 1, tzinfo=UTC)

def _seed_sweep(store: Store) -> World:
    world = World(store)
    world.customer("ALPHA", "2025-11-15T09:00:00Z")
    world.rental("ALPHA", "2025-12-10T09:00:00Z", "2025-12-12T09:00:00Z",
                 [(10000, "2025-12-10T09:00:00Z"), (-2500, "2026-01-05T09:00:00Z")],
                 deposit_held=50000, noise=True)
    world.rental("ALPHA", "2026-01-10T09:00:00Z", "2026-01-12T09:00:00Z",
                 [(20000, "2026-01-10T09:00:00Z")])
    world.rental("ALPHA", "2026-03-01T09:00:00Z", "2026-03-03T09:00:00Z",
                 [(0, "2026-03-01T09:00:00Z"), (5000, "2026-06-01T09:00:00Z")])
    world.customer("BETA", "2025-12-01T09:00:00Z", blocked=1)
    world.rental("BETA", "2025-12-20T09:00:00Z", "2025-12-22T09:00:00Z",
                 [(30000, "2025-12-20T09:00:00Z")])
    world.rental("BETA", "2026-02-14T09:00:00Z", "2026-02-16T09:00:00Z",
                 [(-40000, "2026-02-20T09:00:00Z")])
    world.rental("BETA", "2026-05-01T09:00:00Z", None,
                 [(7777, "2026-05-01T09:00:00Z")])
    world.customer("GAMMA", "2026-01-01T00:00:00Z")
    world.rental("GAMMA", "2026-01-31T23:59:59Z", "2026-02-02T09:00:00Z",
                 [(1111, "2026-01-31T23:59:59Z")])
    world.rental("GAMMA", "2026-02-01T00:00:00Z", "2026-02-03T09:00:00Z",
                 [(2222, "2026-02-01T00:00:00Z")])
    world.customer("DELTA", "2026-02-10T09:00:00Z")
    world.rental("DELTA", "2026-02-15T09:00:00Z", "2026-04-15T09:00:00Z",
                 [(9000, "2026-02-15T09:00:00Z")])
    world.rental("DELTA", "2026-03-10T09:00:00Z", "2026-03-12T09:00:00Z",
                 [(8000, "2026-03-10T09:00:00Z")])
    world.customer("EPSILON", "2026-03-01T09:00:00Z")
    world.rental("EPSILON", "2026-03-05T09:00:00Z", "2026-03-06T09:00:00Z",
                 [(10**12, "2026-03-05T09:00:00Z")], noise=True)
    world.rental("EPSILON", "2026-03-20T09:00:00Z", "2026-03-21T09:00:00Z",
                 [(5, "2026-03-20T09:00:00Z")])
    world.rental("EPSILON", "2026-07-04T09:00:00Z", "2026-07-05T09:00:00Z",
                 [(7, "2026-07-04T09:00:00Z")])
    world.customer("zeta", "2026-01-15T09:00:00Z", name="Zeta\n=SUM(A1) ü")
    world.rental("zeta", "2026-04-01T09:00:00Z", "2026-04-02T09:00:00Z",
                 [(3333, "2026-04-01T09:00:00Z")])
    world.rental("zeta", "2026-04-15T09:00:00Z", "2026-04-16T09:00:00Z",
                 [(4444, "2026-04-15T09:00:00Z")])
    world.customer("NEVER", "2025-10-01T09:00:00Z")
    world.customer("LATE-REG", "2026-06-15T09:00:00Z")
    world.customer("FUTURE", "2027-01-01T09:00:00Z")
    world.customer("EMPTY", "2026-05-01T09:00:00Z", name="")
    world.rental("EMPTY", "2026-05-02T09:00:00Z", "2026-05-03T09:00:00Z",
                 [(-1, "2026-05-02T09:00:00Z")])
    return world

def test_seeded_sweep_exact_model(store: Store) -> None:
    world = _seed_sweep(store)
    before = audit_count(store)
    rng = random.Random(20260701)
    base = _dt("2025-10-01T00:00:00Z")
    counters = dict.fromkeys(("partial", "complete", "never", "excluded", "repeat",
                              "negative", "truncated", "empty", "by_offset",
                              "multi"), 0)
    for _ in range(160):
        as_of = base + timedelta(seconds=rng.randrange(0, 335 * 86400))
        limit = rng.choice([None, None, 1, 2, 3, 1000])
        expected = _model(world, as_of, limit)
        assert retention_report(store, as_of=_text(as_of), limit=limit) == expected
        cells = [c for row in expected["cohorts"] for c in row["cells"]]
        counters["partial"] += any(not c["complete"] for c in cells)
        counters["complete"] += any(c["complete"] for c in cells)
        counters["never"] += expected["totals"]["never_rented_count"] > 0
        counters["excluded"] += (
            expected["totals"]["excluded_not_yet_registered_count"] > 0)
        counters["repeat"] += expected["totals"]["repeat_customers"] > 0
        counters["negative"] += any(c["spend_cents"] < 0 for c in cells)
        counters["truncated"] += bool(
            limit and expected["totals"]["cohort_count"] > limit)
        counters["empty"] += not expected["cohorts"]
        counters["by_offset"] += bool(expected["by_offset"])
        counters["multi"] += any(row["cohort_size"] > 1 for row in expected["cohorts"])
    assert all(value >= 3 for value in counters.values()), counters
    assert audit_count(store) == before

def test_boundaries_ties_and_cohort_moves(store: Store) -> None:
    world = World(store)
    for index in range(8):
        code = f"C{index}"
        world.customer(code, "2026-01-01T09:00:00Z")
        world.rental(code, "2026-01-10T09:00:00Z", "2026-01-12T09:00:00Z",
                     [(1, "2026-01-10T09:00:00Z")] if index == 0 else [])
    world.rental("C0", "2026-02-10T09:00:00Z", "2026-02-12T09:00:00Z",
                 [(0, "2026-02-10T09:00:00Z")])
    march = retention_report(store, as_of="2026-03-01T00:00:00Z")
    assert march == _model(world, _dt("2026-03-01T00:00:00Z"))
    january = march["cohorts"][0]
    assert [c["complete"] for c in january["cells"]] == [True, True, False]
    assert january["cells"][1]["retention_percent"] == 12.5
    assert january["repeat_rate_percent"] == 12.5
    # Half-up ties: 9/8 active months and 1 cent over 8 customers.
    assert march["totals"]["average_active_months"] == 1.13
    assert march["totals"]["spend_per_cohort_customer_cents"] == 0.13
    # One second earlier February is still the incomplete current month.
    before = retention_report(store, as_of="2026-02-28T23:59:59Z")
    assert before == _model(world, _dt("2026-02-28T23:59:59Z"))
    assert [c["complete"] for c in before["cohorts"][0]["cells"]] == [True, False]
    assert [row["offset"] for row in before["by_offset"]] == [0]

    edge = World(store)
    edge.customers = dict(world.customers)
    edge.rentals = list(world.rentals)
    edge.customer("EDGE", "2026-04-01T09:00:00Z")
    edge.rental("EDGE", "2026-03-31T23:59:59Z", "2026-04-01T09:00:00Z",
                [(100, "2026-04-01T09:00:00Z"), (200, "2026-04-01T09:00:01Z")])
    edge.customer("EDGE-LATE", "2026-04-01T09:00:01Z")
    at = retention_report(store, as_of="2026-04-01T09:00:00Z")
    assert at == _model(edge, _dt("2026-04-01T09:00:00Z"))
    # Return and charge exactly at as_of count; registration one second
    # later is excluded, and the March checkout fixes the cohort.
    march_cohort = next(r for r in at["cohorts"] if r["cohort"] == "2026-03")
    assert march_cohort["customer_codes"] == ["EDGE"]
    assert march_cohort["spend_cents"] == 100
    assert at["totals"]["excluded_not_yet_registered_count"] == 1
    earlier = retention_report(store, as_of="2026-04-01T08:59:59Z")
    assert earlier == _model(edge, _dt("2026-04-01T08:59:59Z"))
    assert all("EDGE" not in r["customer_codes"] for r in earlier["cohorts"])

    mover = World(store)
    mover.customers = dict(edge.customers)
    mover.rentals = list(edge.rentals)
    mover.customer("MOVER", "2026-02-01T09:00:00Z")
    mover.rental("MOVER", "2026-02-15T09:00:00Z", "2026-04-15T09:00:00Z",
                 [(9000, "2026-02-15T09:00:00Z")])
    mover.rental("MOVER", "2026-03-10T09:00:00Z", "2026-03-12T09:00:00Z",
                 [(8000, "2026-03-10T09:00:00Z")])
    for stamp in ("2026-03-12T09:00:00Z", "2026-04-15T08:59:59Z",
                  "2026-04-15T09:00:00Z", "2026-05-01T09:00:00Z"):
        assert retention_report(store, as_of=stamp) == _model(mover, _dt(stamp))
    # Until the February hire comes back the cohort is March; once it
    # completes, the earlier checkout pulls the cohort back to February.
    march_view = retention_report(store, as_of="2026-03-12T09:00:00Z")
    assert [r["cohort"] for r in march_view["cohorts"]
            if "MOVER" in r["customer_codes"]] == ["2026-03"]
    april_view = retention_report(store, as_of="2026-04-15T09:00:00Z")
    assert [r["cohort"] for r in april_view["cohorts"]
            if "MOVER" in r["customer_codes"]] == ["2026-02"]

def test_validation_precedence_and_boundaries(store: Store) -> None:
    world = _seed_sweep(store)
    before = audit_count(store)
    # Limit is judged before the instant.
    with raises_code(ValidationError, "bad_int") as caught:
        retention_report(store, as_of="garbage", limit=0)
    assert caught.value.exit_status == 2
    for bad_limit in (0, -1, 1001, True, 1.5, "3", [], 10**5000):
        with raises_code(ValidationError, "bad_int") as caught:
            retention_report(store, as_of="2026-07-01T09:00:00Z",
                             limit=bad_limit)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    for good_limit in (1, 1000):
        as_of = _dt("2026-07-01T09:00:00Z")
        assert retention_report(store, as_of=_text(as_of), limit=good_limit) == \
            _model(world, as_of, good_limit)
    bad_instants: list[Any] = [
        "2026-07-01T09:00:00", "2026-07-01", "", "garbage", "x" * 5000,
        "2026-07-01T09:00:00.500Z", "2026-13-01T09:00:00Z", 20260701, 1.5,
        b"2026-07-01T09:00:00Z", date(2026, 7, 1), datetime(2026, 7, 1, 9),
        datetime(2026, 7, 1, 9, tzinfo=OffsetlessTz()),
        datetime(2026, 7, 1, 9, tzinfo=BrokenTz()),
        datetime(2026, 7, 1, 9, tzinfo=WideTz()),
        datetime(2026, 7, 1, 9, 0, 0, 500000, tzinfo=UTC)]
    for bad in bad_instants:
        with raises_code(ValidationError, "bad_time") as caught:
            retention_report(store, as_of=bad)
        assert len(str(caught.value)) < 300
        assert caught.value.exit_status == 2
    # Cohort label is judged before the instant it would be read at.
    with raises_code(ValidationError, "bad_cohort"):
        cohort_retention(store, "2026-13", as_of="garbage")
    for bad_label in ("2026-13", "2026-00", "2026-1", "2026-01-01", " 2026-01",
                      "2026-01 ", "Jan 2026", "", None, 202601, ["2026-01"],
                      "x" * 5000, 10**5000):
        with raises_code(ValidationError, "bad_cohort") as caught:
            cohort_retention(store, bad_label,  # type: ignore[arg-type]
                             as_of="2026-07-01T09:00:00Z")
        assert len(str(caught.value)) < 300
    for unknown in ("2025-11", "0000-01", "9999-12"):
        with raises_code(NotFoundError, "cohort_not_found") as caught:
            cohort_retention(store, unknown, as_of="2026-07-01T09:00:00Z")
        assert caught.value.exit_status == 1
    assert audit_count(store) == before

def test_rows_single_limit_and_current_register(store: Store) -> None:
    world = _seed_sweep(store)
    as_of = _dt("2026-07-01T09:00:00Z")
    expected = _model(world, as_of)
    report = retention_report(store, as_of=_text(as_of))
    assert report == expected
    rows = retention_rows(report)
    assert rows == [{
        "cohort": row["cohort"], "cohort_size": row["cohort_size"],
        "offset": cell["offset"], "period": cell["period"],
        "complete": cell["complete"],
        "retained_customers": cell["retained_customers"],
        "retention_percent": cell["retention_percent"],
        "rentals": cell["rentals"], "spend_cents": cell["spend_cents"]}
        for row in expected["cohorts"] for cell in row["cells"]]
    for row in expected["cohorts"]:
        assert cohort_retention(store, row["cohort"], as_of=_text(as_of)) == \
            {"as_of": _text(as_of), **row}
    limited = retention_report(store, as_of=_text(as_of), limit=2)
    assert limited == _model(world, as_of, 2)
    assert limited["totals"] == expected["totals"]
    assert limited["by_offset"] == expected["by_offset"]
    for foreign in ({}, {"cohorts": "nope"}, {"cohorts": [{}]},
                    {"cohorts": [{"cohort": "2026-01"}]},
                    {"cohorts": [{"cohort": "2026-01", "cells": "nope"}]},
                    [], None, "report"):
        with raises_code(ValidationError, "bad_report"):
            retention_rows(foreign)  # type: ignore[arg-type]
    # Current register: a recode carries cohort membership with it, and
    # moving registration past as_of turns never-rented into excluded.
    store.connection.execute(
        "UPDATE customers SET code = 'ALPHA-2' WHERE code = 'ALPHA'")
    world.customers["ALPHA-2"] = world.customers.pop("ALPHA")
    for rental in world.rentals:
        if rental["code"] == "ALPHA":
            rental["code"] = "ALPHA-2"
    store.connection.execute(
        "UPDATE customers SET created_at = '2026-08-01T09:00:00Z' "
        "WHERE code = 'NEVER'")
    world.customers["NEVER"]["registered"] = _dt("2026-08-01T09:00:00Z")
    world.rental("NEVER", "2026-06-20T09:00:00Z", "2026-06-22T09:00:00Z",
                 [(4242, "2026-06-20T09:00:00Z")])
    assert retention_report(store, as_of=_text(as_of)) == _model(world, as_of)

def test_empty_early_spellings_and_default(store: Store) -> None:
    empty = retention_report(store, as_of="2026-07-01T09:00:00Z")
    assert empty == _model(World(store), _dt("2026-07-01T09:00:00Z"))
    assert empty["totals"]["repeat_rate_percent"] is None
    assert retention_rows(empty) == []
    world = _seed_sweep(store)
    early = retention_report(store, as_of="2025-09-01T09:00:00Z")
    assert early == _model(world, _dt("2025-09-01T09:00:00Z"))
    assert early["cohorts"] == [] and early["by_offset"] == []
    assert early["totals"]["excluded_not_yet_registered_count"] == \
        len(world.customers)
    canonical = retention_report(store, as_of="2026-07-01T09:00:00Z")
    for spelling in ("2026-07-01T11:00:00+02:00", "2026-07-01T09:00:00z",
                     " 2026-07-01T09:00:00Z ",
                     datetime(2026, 7, 1, 11, tzinfo=timezone(timedelta(hours=2)))):
        assert retention_report(store, as_of=spelling) == canonical
    # December cohort retained across the year boundary at offset 1.
    december = next(r for r in canonical["cohorts"] if r["cohort"] == "2025-12")
    assert december["cells"][1]["period"] == "2026-01"
    assert december["cells"][1]["retained_customers"] == 1
    past = retention_report(store, as_of="2026-02-01T00:00:00Z")
    assert past == _model(world, _dt("2026-02-01T00:00:00Z"))
    default = retention_report(store)
    assert default == _model(world, _dt(default["as_of"]))

def test_cli_retention_exact_and_refusals(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    opened = Store.open(tmp_path / "kitward.db")
    world = _seed_sweep(opened)
    opened.close()
    as_of = _dt("2026-07-01T09:00:00Z")
    expected = _model(world, as_of)
    code, document = run_cli_json(db, capsys, "report", "customer-retention",
                                  "--at", _text(as_of))
    assert code == 0 and document == expected
    code, document = run_cli_json(db, capsys, "report", "customer-retention-rows",
                                  "--at", _text(as_of), "--limit", "2")
    assert code == 0
    assert document == retention_rows(_model(world, as_of, 2))
    code, document = run_cli_json(db, capsys, "report", "customer-retention",
                                  "--at", "2026-07-01T11:00:00+02:00")
    assert code == 0 and document == expected
    code, document = run_cli_json(db, capsys, "report", "customer-retention",
                                  "--at", _text(as_of), "--limit", "0")
    assert code == 2 and document["error"] == "bad_int"
    code, document = run_cli_json(db, capsys, "report", "customer-retention",
                                  "--limit", "1001")
    assert code == 2 and document["error"] == "bad_int"
    for args in (("report", "customer-retention", "--at", "not-a-time"),
                 ("report", "customer-retention", "--at", "2026-07-01T09:00:00"),
                 ("report", "customer-retention", "--limit", "many")):
        with pytest.raises(SystemExit) as caught:
            run_cli_json(db, capsys, *args)
        assert caught.value.code == 2
# fmt: on
