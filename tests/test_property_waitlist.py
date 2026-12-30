"""Property tests for waitlist invariants under seeded and matrix cases.

These pin the queue laws: promotion exactly when nothing blocking
overlaps the half-open window and the asset is available, one fate
per entry at the sweep boundaries, one waiting place per customer,
asset and window with rejoining after any terminal state, a seeded
walk agreeing with a model after every operation, promotion-time
quote snapshots, hostile inputs refusing typed, exact projections.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from conftest import (
    START,
    OffsetlessTz,
    at,
    insert_asset,
    insert_maintenance,
    insert_reservation,
    insert_transfer,
    raises_code,
    seed_fleet,
    stamp,
)
from kitward import bookings, waitlist
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

ACTOR = "tester"
SWEEP_AT = START - timedelta(days=7)
# kind -> (every status, the statuses that block an overlapping window)
BLOCKING = {
    "reservation": (
        ["draft", "confirmed", "fulfilled", "cancelled", "expired"],
        {"confirmed", "fulfilled"},
    ),
    "maintenance": (
        ["scheduled", "in_progress", "done", "cancelled"],
        {"scheduled", "in_progress"},
    ),
    "transfer": (["planned", "in_transit", "received", "cancelled"], {"planned", "in_transit"}),
}
POSITIONS = [(-2, 0), (-1, 1), (0, 1), (1, 3), (2, 4)]  # days around [START, START+2)
ERRORS = {
    "not_found": NotFoundError,
    "duplicate_waitlist": ConflictError,
    **dict.fromkeys(["customer_blocked", "asset_unavailable", "bad_transition"], StateError),
}


@pytest.fixture()
def seeded(store: Store) -> Store:
    seed_fleet(store, pump_in_maintenance=True)
    return store


def join(
    store: Store,
    customer: str = "CUST-1",
    asset: str = "GEN-1",
    starts: datetime = START,
    ends: datetime | None = None,
    note: str = "",
) -> dict[str, Any]:
    ends = at(days=2) if ends is None else ends
    return waitlist.join_waitlist(store, ACTOR, customer, asset, starts, ends, note=note)


def snapshot(store: Store) -> tuple[Any, ...]:
    """Every table a waitlist verb may write, in row order."""
    tables = ("waitlist_entries", "reservations", "reservation_lines", "notifications", "audit_log")
    return tuple(store.fetch_all(f"SELECT * FROM {t} ORDER BY 1, 2") for t in tables)  # noqa: S608


def update(store: Store, sql: str, *params: Any) -> None:
    with store.transaction() as conn:
        conn.execute(sql, params)


def refuse(call: Callable[[], Any], code: str) -> None:
    with raises_code(ERRORS.get(code, ValidationError), code):
        call()


def insert_blocker(
    store: Store, kind: str, asset_id: int, status: str, starts: datetime, ends: datetime
) -> None:
    if kind == "reservation":
        insert_reservation(
            store,
            2,
            [(asset_id, 10000)],
            starts_at=stamp(starts),
            ends_at=stamp(ends),
            status=status,
            quoted_cents=0,
        )
    elif kind == "maintenance":
        insert_maintenance(store, asset_id, starts, ends, status)
    else:
        insert_transfer(store, asset_id, starts, ends, status)


def test_blocker_matrix_promotes_exactly_when_free(seeded: Store) -> None:
    # One asset per cell, swept together; asset-status cells ride along.
    cases: list[tuple[int, bool]] = []  # (entry id, should promote)
    serial = 0
    for kind, (statuses, blocking) in BLOCKING.items():
        for status in sorted(statuses):
            for start_day, end_day in POSITIONS:
                serial += 1
                code = f"A-{serial:03d}"
                asset_id = insert_asset(seeded, code, 1, 1)
                entry = join(seeded, asset=code)
                insert_blocker(seeded, kind, asset_id, status, at(start_day), at(end_day))
                overlaps = start_day < 2 and end_day > 0
                cases.append((entry["id"], not (status in blocking and overlaps)))
    for status in ("available", "maintenance", "lost", "retired"):
        serial += 1
        code = f"A-{serial:03d}"
        insert_asset(seeded, code, 1, 1)
        entry = join(seeded, asset=code)
        update(seeded, "UPDATE assets SET status = ? WHERE code = ?", status, code)
        cases.append((entry["id"], status == "available"))

    promoted = waitlist.promote_waitlist(seeded, ACTOR, now=SWEEP_AT)
    expected = [entry_id for entry_id, should in cases if should]
    assert [row["id"] for row in promoted] == expected  # FIFO, no head blocking
    by_id = {row["id"]: row["status"] for row in waitlist.list_waitlist(seeded)}
    for entry_id, should in cases:
        fate = "promoted" if should else "expired" if entry_id == cases[-1][0] else "waiting"
        assert by_id[entry_id] == fate
    # One notification per promotion plus the retired-asset expiry.
    assert len(seeded.fetch_all("SELECT id FROM notifications")) == len(expected) + 1
    drafts = seeded.fetch_all("SELECT id FROM reservations WHERE note LIKE 'Promoted%'")
    assert {row["reservation_id"] for row in promoted} == {row["id"] for row in drafts}
    before = snapshot(seeded)  # a rerun sweep is a no-op, byte for byte
    assert waitlist.promote_waitlist(seeded, ACTOR, now=SWEEP_AT) == []
    assert snapshot(seeded) == before


def test_sweep_fates_at_the_boundaries(seeded: Store) -> None:
    # Every fate in one sweep at START, precedence pinned.
    extra = [f"F-{n}" for n in range(6, 12)]
    for code in extra:
        insert_asset(seeded, code, 1, 1)
    assets = ["GEN-1", "GEN-2", "DRILL-1", "SAW-1", "PUMP-1", *extra]
    plan = [  # (customer, starts, ends, fate, notification kind or None)
        ("CUST-1", at(-2), START, "expired", "waitlist_expired"),
        ("CUST-1", at(-1), at(1), "waiting", None),  # started, unfinished
        ("CUST-1", START, at(2), "promoted", "waitlist_promoted"),
        ("CUST-1", at(1), at(3), "promoted", "waitlist_promoted"),
        ("CUST-1", START, at(2), "expired", "waitlist_unavailable"),  # retired
        ("CUST-1", at(-2), START, "expired", "waitlist_expired"),  # retired and ended
        ("CUST-2", START, at(2), "waiting", None),  # blocked since joining
        ("CUST-2", at(-2), START, "expired", "waitlist_expired"),  # blocked and ended
        ("CUST-2", START, at(2), "expired", "waitlist_unavailable"),  # blocked and retired
        ("CUST-1", START, at(2), "waiting", None),  # maintenance
        ("CUST-1", START, at(2), "waiting", None),  # lost
    ]
    entries = [
        join(seeded, customer=c, asset=a, starts=s, ends=e)
        for a, (c, s, e, _f, _k) in zip(assets, plan, strict=True)
    ]
    for code in (assets[4], assets[5], assets[8]):
        update(seeded, "UPDATE assets SET status = 'retired' WHERE code = ?", code)
    update(seeded, "UPDATE assets SET status = 'maintenance' WHERE code = ?", assets[9])
    update(seeded, "UPDATE assets SET status = 'lost' WHERE code = ?", assets[10])
    update(seeded, "UPDATE customers SET blocked = 1 WHERE code = 'CUST-2'")

    promoted = waitlist.promote_waitlist(seeded, ACTOR, now=START)
    assert [row["id"] for row in promoted] == [entries[2]["id"], entries[3]["id"]]
    rows = {row["id"]: row["status"] for row in waitlist.list_waitlist(seeded)}
    assert [rows[e["id"]] for e in entries] == [p[3] for p in plan]
    assert (
        len(seeded.fetch_all("SELECT id FROM audit_log")) == 18
    )  # 11 joins, 2 promoted, 5 expired
    kinds = [
        (c, n["kind"]) for c in ("CUST-1", "CUST-2") for n in waitlist.list_notifications(seeded, c)
    ]
    assert kinds == [(p[0], p[4]) for c in ("CUST-1", "CUST-2") for p in plan if p[4] and p[0] == c]
    before = snapshot(seeded)
    assert waitlist.promote_waitlist(seeded, ACTOR, now=START) == []
    assert snapshot(seeded) == before


def test_duplicate_identity_and_rejoin_law(seeded: Store) -> None:
    first = join(seeded, note="first note")
    before = snapshot(seeded)
    # Identity is customer + asset + window, offset spelling aside.
    plus = timezone(timedelta(hours=5, minutes=30))
    for kwargs in (
        {"note": "other note"},
        {"starts": START.astimezone(plus), "ends": at(2).astimezone(plus)},
    ):
        refuse(lambda kwargs=kwargs: join(seeded, **kwargs), "duplicate_waitlist")  # type: ignore[arg-type]
    assert snapshot(seeded) == before
    # Any one component different is a different place in line.
    variants = [
        {"customer": "CUST-2"},
        {"asset": "GEN-2"},
        {"ends": at(days=2, seconds=1)},
        {"starts": at(seconds=1)},
    ]
    others = [join(seeded, **kw) for kw in variants]  # type: ignore[arg-type]
    assert len({first["id"], *(row["id"] for row in others)}) == 5
    # Rejoining is admitted after every terminal state, as a new entry.
    waitlist.leave_waitlist(seeded, ACTOR, first["id"])
    second = join(seeded)
    assert second["id"] > first["id"] and second["status"] == "waiting"
    promoted = waitlist.promote_waitlist(seeded, ACTOR, now=SWEEP_AT)
    assert second["id"] in [row["id"] for row in promoted]
    third = join(seeded)
    assert third["id"] > second["id"]
    waitlist.promote_waitlist(seeded, ACTOR, now=at(2))  # window ended: expires
    statuses = {row["id"]: row["status"] for row in waitlist.list_waitlist(seeded)}
    assert statuses[third["id"]] == "expired"
    fourth = join(seeded)
    assert fourth["id"] > third["id"] and fourth["status"] == "waiting"
    refuse(lambda: join(seeded), "duplicate_waitlist")


def test_seeded_walk_agrees_with_model(seeded: Store) -> None:
    rng = random.Random(20261226)
    customers, assets = ["CUST-1", "CUST-2"], ["GEN-1", "GEN-2", "DRILL-1", "SAW-1"]
    windows = [(START, at(2)), (at(3), at(5))]
    blocked, asset_status = dict.fromkeys(customers, False), dict.fromkeys(assets, "available")
    entries: list[list[Any]] = []  # [id, customer, asset, starts, ends, status]
    tallies: Counter[str] = Counter()
    notifications = reservations = audits = 0
    for _step in range(320):
        move = rng.choice(["join"] * 4 + ["leave"] * 2 + ["sweep"] * 2 + ["block", "asset"])
        if move == "join":
            customer, asset = rng.choice(customers), rng.choice(assets)
            starts, ends = rng.choice(windows)
            duplicate = any(
                e[5] == "waiting" and e[1:3] == [customer, asset] and e[3:5] == [starts, ends]
                for e in entries
            )
            attempt = lambda c=customer, a=asset, s=starts, e=ends: join(  # noqa: E731
                seeded, customer=c, asset=a, starts=s, ends=e
            )
            refusal = (
                ("customer_blocked", "blocked_join")
                if blocked[customer]
                else ("asset_unavailable", "retired_join")
                if asset_status[asset] == "retired"
                else ("duplicate_waitlist", "duplicate")
                if duplicate
                else None
            )
            if refusal:
                refuse(attempt, refusal[0])
                tallies[refusal[1]] += 1
            else:
                row = attempt()
                entries.append([row["id"], customer, asset, starts, ends, "waiting"])
                tallies["joined"] += 1
                audits += 1
        elif move == "leave":
            entry_id = rng.choice([e[0] for e in entries] + [9999]) if entries else 9999
            target = next((e for e in entries if e[0] == entry_id), None)
            if target is None or target[5] != "waiting":
                code = "not_found" if target is None else "bad_transition"
                refuse(lambda i=entry_id: waitlist.leave_waitlist(seeded, ACTOR, i), code)
                tallies["bad_leave"] += 1
            else:
                waitlist.leave_waitlist(seeded, ACTOR, entry_id)
                target[5] = "cancelled"
                tallies["left"] += 1
                audits += 1
        elif move == "sweep":
            expected = []
            for e in entries:
                if e[5] != "waiting":
                    continue
                if asset_status[e[2]] == "retired":
                    e[5] = "expired"
                    tallies["expired"] += 1
                    notifications += 1
                    audits += 1
                elif blocked[e[1]] or asset_status[e[2]] != "available":
                    continue
                else:
                    e[5] = "promoted"
                    expected.append(e[0])
                    tallies["promoted"] += 1
                    notifications += 1
                    reservations += 1
                    audits += 1
            promoted = waitlist.promote_waitlist(seeded, ACTOR, now=SWEEP_AT)
            assert [row["id"] for row in promoted] == expected
            tallies["sweeps"] += 1
        elif move == "block":
            customer = rng.choice(customers)
            blocked[customer] = not blocked[customer]
            update(
                seeded,
                "UPDATE customers SET blocked = ? WHERE code = ?",
                int(blocked[customer]),
                customer,
            )
        else:
            asset = rng.choice(assets)
            asset_status[asset] = rng.choice(["available", "maintenance", "lost", "retired"])
            update(
                seeded, "UPDATE assets SET status = ? WHERE code = ?", asset_status[asset], asset
            )
        keys = ("id", "customer_code", "asset_code", "starts_at", "ends_at", "status")
        listed = [tuple(r[k] for k in keys) for r in waitlist.list_waitlist(seeded)]
        model = [(e[0], e[1], e[2], stamp(e[3]), stamp(e[4]), e[5]) for e in entries]
        assert listed == model
        assert len(seeded.fetch_all("SELECT id FROM notifications")) == notifications
        assert len(seeded.fetch_all("SELECT id FROM reservations")) == reservations
        assert len(seeded.fetch_all("SELECT id FROM audit_log")) == audits
    # The seeded walk really exercised every path it models.
    names = "joined duplicate blocked_join retired_join left bad_leave promoted expired sweeps"
    floors = dict(zip(names.split(), [25, 3, 2, 2, 5, 5, 10, 2, 20], strict=True))
    assert all(tallies[name] >= floor for name, floor in floors.items())


def test_promotion_quote_snapshots_promotion_time_rates(seeded: Store) -> None:
    rng = random.Random(7)
    durations = [1, 7200, 86400, 93600, 93601, 172800, 180000, 180001, 259200, 3600, 90000, 432001]
    cases = []
    for index, seconds in enumerate(durations):
        code = f"Q-{index:02d}"
        rate, deposit = rng.randrange(0, 40001), rng.randrange(0, 90001)
        insert_asset(seeded, code, 1, 1, daily_rate_cents=rate, deposit_cents=deposit)
        note = "tower job" if index % 2 else ""
        entry = join(seeded, asset=code, ends=START + timedelta(seconds=seconds), note=note)
        rate, deposit = rate + 111, deposit + 222  # repricing the offer must snapshot
        update(
            seeded,
            "UPDATE assets SET daily_rate_cents = ?, deposit_cents = ? WHERE code = ?",
            rate,
            deposit,
            code,
        )
        days = max(1, seconds // 86400 + (1 if seconds % 86400 > 7200 else 0))  # 2h grace law
        cases.append((entry, code, seconds, rate, deposit, days, note))
    promoted = waitlist.promote_waitlist(seeded, ACTOR, now=SWEEP_AT)
    assert [row["id"] for row in promoted] == [c[0]["id"] for c in cases]
    for row, (entry, _code, seconds, rate, deposit, days, note) in zip(
        promoted, cases, strict=True
    ):
        reservation = seeded.fetch_one(
            "SELECT * FROM reservations WHERE id = ?", (row["reservation_id"],)
        )
        assert reservation is not None
        assert (
            reservation["status"],
            reservation["quoted_cents"],
            reservation["deposit_cents"],
        ) == ("draft", days * rate, deposit)
        assert (reservation["starts_at"], reservation["ends_at"]) == (
            stamp(START),
            stamp(START + timedelta(seconds=seconds)),
        )
        assert reservation["note"] == f"Promoted from waitlist entry {entry['id']}" + (
            f": {note}" if note else ""
        )
        lines = seeded.fetch_all(
            "SELECT daily_rate_cents, deposit_cents FROM reservation_lines "
            "WHERE reservation_id = ?",
            (row["reservation_id"],),
        )
        assert lines == [{"daily_rate_cents": rate, "deposit_cents": deposit}]
    notes = waitlist.list_notifications(seeded, "CUST-1")
    assert [n["kind"] for n in notes] == ["waitlist_promoted"] * len(cases)
    assert notes[1]["message"] == (
        f"Asset {cases[1][1]} is available from {stamp(START)} to "
        f"{stamp(START + timedelta(seconds=cases[1][2]))}. "
        f"Draft reservation {promoted[1]['reservation_id']} is ready to confirm."
    )
    # Repricing after promotion moves neither draft nor quote.
    update(seeded, "UPDATE assets SET daily_rate_cents = 999999 WHERE code LIKE 'Q-%'")
    confirmed = bookings.confirm_reservation(seeded, ACTOR, promoted[0]["reservation_id"])
    assert confirmed["quoted_cents"] == cases[0][5] * cases[0][3]


def test_validation_precedence_and_hostile_inputs(seeded: Store) -> None:
    entry = join(seeded)
    update(seeded, "UPDATE assets SET status = 'retired' WHERE code = 'GEN-1'")
    naive, offsetless = datetime(2026, 2, 2, 9, 0), START.replace(tzinfo=OffsetlessTz())

    def join2(**kwargs: Any) -> dict[str, Any]:
        return join(seeded, asset=kwargs.pop("asset", "GEN-2"), **kwargs)

    before = snapshot(seeded)
    # Join precedence: actor, codes, instants, window, note, then
    # existence, blocked, retired, duplicate.
    refuse(lambda: waitlist.join_waitlist(seeded, " ", "bad code", "GEN-2", START, at(2)), "blank")
    refuse(
        lambda: waitlist.join_waitlist(seeded, "x" * 121, "CUST-1", "GEN-2", START, at(2)),
        "too_long",
    )
    refuse(lambda: join2(customer="bad code", asset="also bad"), "bad_code")
    refuse(lambda: join2(customer="C" * 65), "too_long")
    refuse(lambda: join2(starts=naive), "bad_time")
    refuse(lambda: join2(starts=offsetless), "bad_time")
    refuse(lambda: join2(ends=at(days=2, seconds=0.5)), "bad_time")
    refuse(lambda: join2(starts="2026-02-02T09:00:00Z"), "bad_time")  # type: ignore[arg-type]
    refuse(lambda: join2(ends=START), "bad_window")
    refuse(lambda: join2(starts=at(2), ends=START), "bad_window")
    refuse(lambda: join2(note="x" * 501), "too_long")
    refuse(lambda: join2(note=123), "bad_text")  # type: ignore[arg-type]
    refuse(lambda: join2(customer="CUST-404", asset="GEN-404"), "not_found")
    refuse(lambda: join2(customer="CUST-BAD", asset="GEN-404"), "customer_blocked")
    refuse(lambda: join2(asset="GEN-404"), "not_found")
    refuse(lambda: join(seeded), "asset_unavailable")  # retired before duplicate
    # Leave: actor before id, id shape before existence/state.
    refuse(lambda: waitlist.leave_waitlist(seeded, " ", 0), "blank")
    refuse(lambda: waitlist.leave_waitlist(seeded, ACTOR, 9999), "not_found")
    for bad_id in (0, -1, True, 1.5, "3", None, 2**63, 10**5000):
        refuse(
            lambda bad_id=bad_id: waitlist.leave_waitlist(seeded, ACTOR, bad_id),  # type: ignore[arg-type]
            "bad_int",
        )
    # Sweep moment and listing filters are typed too.
    for moment in (naive, offsetless, at(seconds=0.5)):
        refuse(
            lambda moment=moment: waitlist.promote_waitlist(seeded, ACTOR, now=moment), "bad_time"
        )
    refuse(lambda: waitlist.list_waitlist(seeded, status="pending"), "bad_choice")
    refuse(lambda: waitlist.list_waitlist(seeded, status=123), "bad_choice")  # type: ignore[arg-type]
    refuse(lambda: waitlist.list_waitlist(seeded, asset_code="bad code"), "bad_code")
    assert snapshot(seeded) == before
    # Exact text boundaries are admitted, stripped.
    boundary = join(seeded, asset="GEN-2", note=" " + "x" * 500 + " ")
    assert boundary["note"] == "x" * 500
    left = waitlist.leave_waitlist(seeded, " " + "a" * 120 + " ", boundary["id"])
    assert left["status"] == "cancelled"
    refuse(lambda: waitlist.leave_waitlist(seeded, ACTOR, boundary["id"]), "bad_transition")
    assert entry["status"] == "waiting"  # untouched by every refusal above


def test_listing_and_notifications_are_exact_projections(seeded: Store) -> None:
    mine, theirs = join(seeded), join(seeded, customer="CUST-2")
    other = join(seeded, asset="GEN-2")
    stale = join(seeded, asset="DRILL-1", starts=at(-4), ends=at(-2))
    gone = join(seeded, asset="SAW-1")
    waitlist.leave_waitlist(seeded, ACTOR, gone["id"])
    promoted = waitlist.promote_waitlist(seeded, ACTOR, now=at(-1))
    assert [row["id"] for row in promoted] == [mine["id"], theirs["id"], other["id"]]
    everything = waitlist.list_waitlist(seeded)
    assert [row["id"] for row in everything] == [
        mine["id"],
        theirs["id"],
        other["id"],
        stale["id"],
        gone["id"],
    ]
    for asset in (None, "GEN-1", "GEN-2", "GEN-404"):
        for status in (None, *waitlist.WAITLIST_STATUSES):
            expected = [
                r["id"]
                for r in everything
                if asset in (None, r["asset_code"]) and status in (None, r["status"])
            ]
            listed = waitlist.list_waitlist(seeded, asset_code=asset, status=status)
            assert [row["id"] for row in listed] == expected
    before = snapshot(seeded)
    inbox = waitlist.list_notifications(seeded, "CUST-1")
    assert [(n["kind"], n["read_at"]) for n in inbox] == [
        ("waitlist_promoted", None),
        ("waitlist_promoted", None),
        ("waitlist_expired", None),
    ]
    assert waitlist.list_notifications(seeded, "CUST-1", unread_only=True) == inbox
    assert [n["kind"] for n in waitlist.list_notifications(seeded, "CUST-2")] == [
        "waitlist_promoted"
    ]
    assert snapshot(seeded) == before  # reads write nothing
    read = waitlist.mark_notification_read(seeded, ACTOR, inbox[0]["id"])
    assert read["read_at"] is not None
    unread = waitlist.list_notifications(seeded, "CUST-1", unread_only=True)
    assert [n["id"] for n in unread] == [inbox[1]["id"], inbox[2]["id"]]
    audits = len(seeded.fetch_all("SELECT id FROM audit_log"))
    reread = waitlist.mark_notification_read(seeded, ACTOR, inbox[0]["id"])
    assert reread["read_at"] == read["read_at"]
    assert len(seeded.fetch_all("SELECT id FROM audit_log")) == audits
    refuse(lambda: waitlist.list_notifications(seeded, "CUST-404"), "not_found")
    refuse(lambda: waitlist.mark_notification_read(seeded, ACTOR, 9999), "not_found")
    for bad_id in (0, -1, True, 1.5, "3"):
        refuse(
            lambda bad_id=bad_id: waitlist.mark_notification_read(seeded, ACTOR, bad_id),  # type: ignore[arg-type]
            "bad_int",
        )
