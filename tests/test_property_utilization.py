"""Property laws for booked utilization: every asset is listed, only
confirmed and fulfilled reservations hold time, each booking is clipped
to the half-open window, and overlaps are summed rather than hidden.
A rich seeded fleet is checked whole-list against a first-principles
model across random windows, then boundaries, validation, the current
register and the CLI are pinned exactly."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
# fmt: off
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    OffsetlessTz,
    audit_count,
    insert_category,
    insert_depot,
    raises_code,
    run_cli_json,
)
from kitward import reports
from kitward.errors import ValidationError
from kitward.store import Store

UTC = timezone.utc
BASE = datetime(2026, 1, 1, tzinfo=UTC)

def moment(text: str) -> datetime: return datetime.fromisoformat(text.replace("Z", "+00:00"))
def stamp(when: datetime) -> str: return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
def percent(booked: int, window: int) -> float:
    return float((Decimal(booked * 100) / Decimal(window)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP))

class World:
    """Assets and reservations mirrored in memory for the exact model."""
    def __init__(self, store: Store) -> None:
        self.store = store; self.run = store.connection.execute  # noqa: E702
        self.assets: list[dict[str, Any]] = []; self.reservations: list[dict[str, Any]] = []  # noqa: E702
        self.depots: dict[str, int] = {}; self.category = insert_category(store, "POWER")  # noqa: E702
        self.customer = int(self.run(
            "INSERT INTO customers(code, name, blocked, created_at) "
            "VALUES ('CUST-1', 'Customer', 1, '2025-01-01T00:00:00Z')").lastrowid or 0)
    def depot(self, code: str, active: int = 1) -> int:
        if code not in self.depots:
            self.depots[code] = insert_depot(self.store, code, active=active)
        return self.depots[code]
    def asset(self, code: str, depot: str = "NORTH", *, name: str | None = None,
              status: str = "available", created: str = "2025-01-01T00:00:00Z") -> dict[str, Any]:
        entry = {"code": code, "name": name if name is not None else f"Asset {code}",
                 "depot": depot, "status": status, "created": created}
        entry["id"] = int(self.run(
            "INSERT INTO assets(code, name, category_id, depot_id, daily_rate_cents, "
            "deposit_cents, replacement_cents, status, created_at) "
            "VALUES (?, ?, ?, ?, 10000, 50000, 900000, ?, ?)",
            (code, entry["name"], self.category, self.depot(depot), status,
             created)).lastrowid or 0)
        self.assets.append(entry); return entry  # noqa: E702
    def by_code(self, code: str) -> dict[str, Any]:
        return next(asset for asset in self.assets if asset["code"] == code)
    def reservation(self, codes: list[str], starts: str, ends: str,
                    status: str = "confirmed") -> dict[str, Any]:
        entry = {"codes": list(codes), "starts": moment(starts), "ends": moment(ends),
                 "status": status}
        entry["id"] = int(self.run(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (?, ?, ?, ?, '2025-12-01T00:00:00Z')",
            (self.customer, starts, ends, status)).lastrowid or 0)
        for code in codes:
            self.run("INSERT INTO reservation_lines(reservation_id, asset_id, "
                     "daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 50000)",
                     (entry["id"], self.by_code(code)["id"]))
        self.reservations.append(entry); return entry  # noqa: E702

def model(world: World, start: datetime, end: datetime) -> list[dict[str, Any]]:
    window = int((end - start).total_seconds()); rows = []  # noqa: E702
    for asset in sorted(world.assets, key=lambda row: row["code"]):
        booked = 0
        for booking in world.reservations:
            if booking["status"] not in {"confirmed", "fulfilled"}:
                continue
            if asset["code"] not in booking["codes"]:
                continue
            overlap = (min(booking["ends"], end) - max(booking["starts"], start)).total_seconds()
            booked += max(0, int(overlap))
        rows.append({"code": asset["code"], "name": asset["name"], "depot_code": asset["depot"],
                     "booked_seconds": booked, "window_seconds": window,
                     "utilization_percent": percent(booked, window)})
    return rows

def build_world(store: Store) -> World:
    world = World(store); world.depot("EAST", active=0)  # noqa: E702
    for code, depot, name, status, created in [
            ("GEN-1", "NORTH", "Generator\n=SUM(A1) ☀", "available", "2025-01-01T00:00:00Z"),
            ("GEN-2", "SOUTH", "", "maintenance", "2025-06-01T00:00:00Z"),
            ("SAW-1", "NORTH", "Circular saw", "retired", "2025-01-01T00:00:00Z"),
            ("DRILL-1", "EAST", "Rotary drill", "lost", "2026-03-15T00:00:00Z"),
            ("EMPTY-1", "SOUTH", "Idle ladder", "available", "2027-01-01T00:00:00Z"),
            ("gen-1", "EAST", "Lowercase generator", "available", "2025-01-01T00:00:00Z"),
            ("A-2", "NORTH", "Second asset", "available", "2025-01-01T00:00:00Z")]:
        world.asset(code, depot, name=name, status=status, created=created)
    bookings = [
        (["GEN-1", "GEN-2"], "2025-12-20", "2026-01-20", "confirmed"),  # straddles start
        (["GEN-1"], "2026-01-10", "2026-01-25", "fulfilled"),  # overlap: summed
        (["GEN-1"], "2026-01-25", "2026-02-01", "confirmed"),  # touching, no clash
        (["GEN-2"], "2026-02-01", "2026-03-01", "confirmed"),
        (["SAW-1"], "2026-01-01", "2026-04-01", "fulfilled"),
        (["DRILL-1", "gen-1", "A-2"], "2026-02-10", "2026-02-20", "confirmed"),
        (["EMPTY-1"], "2026-01-05", "2026-03-05", "draft"),
        (["EMPTY-1", "GEN-1"], "2026-01-05", "2026-03-05", "cancelled"),
        (["GEN-2"], "2026-01-05", "2026-03-05", "expired"),
        ([], "2026-01-01", "2026-04-01", "confirmed"),  # line-less: holds nothing
        (["A-2"], "2026-03-20", "2026-05-01", "fulfilled")]  # straddles end
    for codes, starts, ends, status in bookings:
        world.reservation(codes, f"{starts}T00:00:00Z", f"{ends}T00:00:00Z", status)
    return world

def test_seeded_sweep_exact_model(store: Store) -> None:
    world = build_world(store); rng = random.Random(20261227); before = audit_count(store)  # noqa: E702
    counters = {"idle": 0, "partial": 0, "full": 0, "over": 0, "clipped": 0, "excluded": 0}
    for _ in range(160):
        start = BASE + timedelta(seconds=rng.randrange(-20 * 86400, 80 * 86400))
        end = start + timedelta(seconds=rng.choice(
            [1, 59, 3600, 86400, 7 * 86400, 31 * 86400, rng.randrange(1, 90 * 86400)]))
        expected = model(world, start, end)
        assert reports.utilization(store, start, end) == expected
        assert reports.utilization(store, stamp(start), stamp(end)) == expected
        window = int((end - start).total_seconds())
        counters["idle"] += any(row["booked_seconds"] == 0 for row in expected)
        counters["partial"] += any(0 < row["booked_seconds"] < window for row in expected)
        counters["full"] += any(row["booked_seconds"] >= window for row in expected)
        counters["over"] += any(row["booked_seconds"] > window for row in expected)
        counters["clipped"] += any(
            booking["status"] in {"confirmed", "fulfilled"} and booking["codes"]
            and booking["starts"] < end and booking["ends"] > start
            and (booking["starts"] < start or booking["ends"] > end)
            for booking in world.reservations)
        counters["excluded"] += any(
            booking["status"] not in {"confirmed", "fulfilled"}
            and booking["starts"] < end and booking["ends"] > start
            for booking in world.reservations)
    assert all(count >= 5 for count in counters.values()), counters
    assert audit_count(store) == before  # reads write nothing

def test_boundaries_rounding_and_ordering(store: Store) -> None:
    assert reports.utilization(store, BASE, BASE + timedelta(seconds=1)) == []
    world = World(store)
    for code in ("a-1", "B-1", "A-2", "TIE-1", "OVER-1"):
        world.asset(code)
    start, end = BASE, BASE + timedelta(seconds=800)
    world.reservation(["TIE-1"], stamp(start), stamp(start + timedelta(seconds=1)))
    world.reservation(["A-2"], stamp(start), stamp(start + timedelta(seconds=3)))
    world.reservation(["B-1"], stamp(end - timedelta(seconds=1)), stamp(end))
    world.reservation(["a-1"], stamp(end), stamp(end + timedelta(days=1)))  # touches end
    world.reservation(["OVER-1"], stamp(start - timedelta(days=1)), stamp(end), "fulfilled")
    world.reservation(["OVER-1"], stamp(start), stamp(start + timedelta(seconds=1)))
    rows = reports.utilization(store, start, end)
    assert rows == model(world, start, end)
    assert [row["code"] for row in rows] == ["A-2", "B-1", "OVER-1", "TIE-1", "a-1"]
    by_code = {row["code"]: row for row in rows}
    assert by_code["TIE-1"]["utilization_percent"] == 0.13  # 0.125 half-up, never half-even
    assert by_code["A-2"]["utilization_percent"] == 0.38  # 0.375 half-up
    assert by_code["B-1"]["booked_seconds"] == 1 and by_code["a-1"]["booked_seconds"] == 0
    assert by_code["OVER-1"]["booked_seconds"] == 801
    assert by_code["OVER-1"]["utilization_percent"] == 100.13
    # One-second and century-scale windows keep exact integer seconds.
    for seconds in (1, 2, 36500 * 86400):
        finish = start + timedelta(seconds=seconds)
        assert reports.utilization(store, start, finish) == model(world, start, finish)
    # Adjacent windows partition a booking with no gap and no double count.
    middle = start + timedelta(seconds=400)
    left = {row["code"]: row["booked_seconds"] for row in reports.utilization(store, start, middle)}
    right = {row["code"]: row["booked_seconds"] for row in reports.utilization(store, middle, end)}
    assert {code: left[code] + right[code] for code in left} == {
        row["code"]: row["booked_seconds"] for row in rows}

def test_validation_precedence_and_spellings(store: Store) -> None:
    world = build_world(store); start, end = BASE, BASE + timedelta(days=10)  # noqa: E702
    expected = model(world, start, end)
    spellings = [(start, end), (stamp(start), stamp(end)),
                 (" 2026-01-01T02:00:00+02:00 ", "2026-01-10T19:00:00-05:00"),
                 ("2026-01-01T00:00:00z", "2026-01-11T00:00:00z"),
                 (datetime(2026, 1, 1, 2, tzinfo=timezone(timedelta(hours=2))), end)]
    for starts, ends in spellings:
        assert reports.utilization(store, starts, ends) == expected
    bad = [(end, start, "bad_window"), (start, start, "bad_window"),
           ("2026-01-11T00:00:00Z", "2026-01-01T00:00:00Z", "bad_window"),
           (datetime(2026, 1, 1), end, "bad_time"), (start, datetime(2026, 1, 11), "bad_time"),
           (datetime(2026, 1, 1, tzinfo=OffsetlessTz()), end, "bad_time"),
           ("2026-01-01", stamp(end), "bad_time"), ("", stamp(end), "bad_time"),
           ("not-a-time", stamp(end), "bad_time"), (None, end, "bad_time"),
           (20260101, end, "bad_time"), (start, b"2026-01-11", "bad_time"),
           ("garbage", "also-garbage", "bad_time"), (end, "garbage", "bad_time")]
    before = audit_count(store)
    for starts, ends, code in bad:
        with raises_code(ValidationError, code) as caught:
            reports.utilization(store, starts, ends)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    assert audit_count(store) == before

def test_current_register_and_status_flips(store: Store) -> None:
    world = build_world(store); start, end = BASE, BASE + timedelta(days=60)  # noqa: E702
    assert reports.utilization(store, start, end) == model(world, start, end)
    gen = world.by_code("GEN-1")
    world.run("UPDATE assets SET code = 'GEN-9', name = 'Renamed', depot_id = ?, "
              "status = 'retired' WHERE id = ?", (world.depot("SOUTH"), gen["id"]))
    gen.update(code="GEN-9", name="Renamed", depot="SOUTH", status="retired")
    for booking in world.reservations:
        booking["codes"] = ["GEN-9" if code == "GEN-1" else code for code in booking["codes"]]
    rows = reports.utilization(store, start, end)
    assert rows == model(world, start, end)  # history follows the asset id
    assert "GEN-1" not in {row["code"] for row in rows}
    # A future-created, retired asset in an inactive depot is still listed:
    # utilization has no birth, status or depot-activity filter.
    future = next(row for row in rows if row["code"] == "EMPTY-1")
    assert future["depot_code"] == "SOUTH" and future["booked_seconds"] == 0
    # Flipping reservation status reprices the same window immediately.
    draft = next(b for b in world.reservations if b["status"] == "draft")
    world.run("UPDATE reservations SET status = 'confirmed' WHERE id = ?", (draft["id"],))
    draft["status"] = "confirmed"
    assert reports.utilization(store, start, end) == model(world, start, end)
    world.run("UPDATE reservations SET status = 'cancelled' WHERE id = ?", (draft["id"],))
    draft["status"] = "cancelled"
    assert reports.utilization(store, start, end) == model(world, start, end)
    # Removing and restoring a line moves exactly that asset's seconds.
    booking = world.reservations[0]
    world.run("DELETE FROM reservation_lines WHERE reservation_id = ? AND asset_id = ?",
              (booking["id"], world.by_code("GEN-2")["id"]))
    booking["codes"].remove("GEN-2")
    assert reports.utilization(store, start, end) == model(world, start, end)

def test_multi_asset_and_customer_independence(store: Store) -> None:
    world = World(store)
    for code in ("ONE-1", "TWO-1", "THREE-1"):
        world.asset(code)
    start, end = BASE, BASE + timedelta(days=10)
    shared = world.reservation(["ONE-1", "TWO-1", "THREE-1"], stamp(start), stamp(end))
    rows = reports.utilization(store, start, end)
    assert rows == model(world, start, end)
    assert [row["booked_seconds"] for row in rows] == [864000, 864000, 864000]
    # The blocked customer still holds booked time; quotes and rentals are
    # not inputs, and a second reservation for one asset sums beside it.
    world.reservation(["ONE-1"], stamp(start), stamp(start + timedelta(days=1)), "fulfilled")
    world.reservation(["TWO-1"], stamp(start), stamp(end), "draft")
    rows = reports.utilization(store, start, end)
    assert rows == model(world, start, end)
    assert {row["code"]: row["utilization_percent"] for row in rows} == {
        "ONE-1": 110.0, "THREE-1": 100.0, "TWO-1": 100.0}
    assert shared["id"] > 0

def test_cli_law(store: Store, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    world = build_world(store); db = str(tmp_path / "kitward.db")  # noqa: E702
    start, end = BASE, BASE + timedelta(days=31)
    code, doc = run_cli_json(db, capsys, "report", "utilization",
                             "--from", stamp(start), "--to", stamp(end))
    assert code == 0 and doc == model(world, start, end)
    code, offset = run_cli_json(db, capsys, "report", "utilization",
                                "--from", "2026-01-01T02:00:00+02:00",
                                "--to", "2026-02-01T00:00:00Z")
    assert code == 0 and offset == doc
    for starts, ends in [(stamp(end), stamp(start)), (stamp(start), stamp(start))]:
        code, doc = run_cli_json(db, capsys, "report", "utilization",
                                 "--from", starts, "--to", ends)
        assert code == 2 and doc["error"] == "bad_window", doc
    for starts in ("2026-01-01T00:00:00", "garbage"):
        with pytest.raises(SystemExit) as caught:
            run_cli_json(db, capsys, "report", "utilization", "--from", starts, "--to", stamp(end))
        assert caught.value.code == 2
