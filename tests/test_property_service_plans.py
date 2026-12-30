"""Property laws for preventive service plans (see test_service_plans)."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
from __future__ import annotations  # noqa: I001 -- packed imports hold the size cap

import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from cli_drivers import cli_ok, run_cli_json, seed_cli
from conftest import BrokenTz, OffsetlessTz, WideTz, at, audit_actions, audit_count
from conftest import insert_asset, insert_category, insert_customer, insert_depot
from conftest import insert_reservation
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.maintenance import cancel_maintenance, complete_maintenance, schedule_maintenance
from kitward.service_plans import create_plan, deactivate_plan, due_plans  # fmt: skip
from kitward.service_plans import generate_due_orders, get_plan, list_plans  # fmt: skip
from kitward.store import Store

UTC = timezone.utc
ACTOR = "tester"
_CODES = ("GEN-1", "GEN-2", "DRILL-1", "EXC-1", "PUMP-1", "MIX-1", "MIX-2")  # yard assets
_METERS = (500, 1000, 50, 2000, 800, 100, 100)
YARD = {code: ("available", m) for code, m in zip(_CODES, _METERS, strict=True)}
YARD |= {"SAW-1": ("retired", 300), "OLD-1": ("lost", 700)}
ERRORS = {c: ValidationError for c in ("blank", "too_long", "bad_int", "bad_time", "bad_code")}
ERRORS |= {c: ValidationError for c in ("bad_bool", "service_plan_corrupt")}
ERRORS |= {c: NotFoundError for c in ("asset_not_found", "service_plan_not_found")}
ERRORS |= {"asset_retired": StateError, "asset_lost": StateError, "duplicate_plan": ConflictError}


def fmt(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture()
def yard(store: Store) -> dict[str, int]:
    depot, category = insert_depot(store, "MAIN"), insert_category(store, "PLANT")
    return {code: insert_asset(store, code, depot, category, status=s, meter_hours=m)
            for code, (s, m) in YARD.items()}  # fmt: skip


def projection(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Plan rows without the wall-clock creation stamp, for model equality."""
    return [{key: value for key, value in row.items() if key != "created_at"} for row in rows]


def set_asset(store: Store, asset_id: int, **fields: Any) -> None:
    for column, value in fields.items():
        sql = f"UPDATE assets SET {column} = ? WHERE id = ?"  # noqa: S608 -- test-owned columns
        store.connection.execute(sql, (value, asset_id))


def test_seeded_create_deactivate_walk(store: Store, yard: dict[str, int]) -> None:
    rng = random.Random(20260202)
    plans: list[dict[str, Any]] = []
    counters: dict[str, int] = {}
    audits = 0

    def bump(key: str) -> None:
        counters[key] = counters.get(key, 0) + 1

    def text_code(value: Any, limit: int) -> str:
        if not isinstance(value, str) or not value.strip():
            return "blank"
        return "too_long" if len(value.strip()) > limit else ""

    def int_code(value: Any, maximum: int) -> str:
        bad = isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum
        return "bad_int" if bad else ""

    def predict_create(f: dict[str, Any]) -> str:
        name, meter, done = f["name"], f["meter"], f["done"]
        checks = (
            text_code(f["actor"], 120),
            text_code(name, 80),
            int_code(f["days"], 3650),
            int_code(meter, 2**63 - 1) if meter is not None else "",
        )
        for code in checks:
            if code:
                return code
        if not isinstance(done, datetime) or done.tzinfo is None or done.microsecond:
            return "bad_time"
        code = f["asset"].strip() if isinstance(f["asset"], str) else ""
        if not code:
            return "blank"
        if any(not (char.isalnum() or char in "._-") for char in code):
            return "bad_code"
        if code not in YARD:
            return "asset_not_found"
        if YARD[code][0] in ("retired", "lost"):
            return f"asset_{YARD[code][0]}"
        dup = (p for p in plans if p["active"] and p["asset_code"] == code)
        return "duplicate_plan" if any(p["name"] == name.strip() for p in dup) else ""

    faults: dict[str, list[Any]] = {
        "actor": ["  ", "a" * 121],
        "name": [" ", None, "n" * 81],
        "days": [0, True, 3651, "30"],
        "meter": [0, True, 2**63],
        "done": [datetime(2026, 1, 1, 9, 0), at(-3) + timedelta(microseconds=1), "2026-01-01"],
    }

    def make(f: dict[str, Any]) -> dict[str, Any]:
        actor, asset, name, days, meter, done = f.values()
        return create_plan(store, actor, asset, name, days, interval_meter=meter, last_done_at=done)

    for step in range(240):
        if plans and rng.random() < 0.3:
            ids = [p["id"] for p in plans] * 2 + [999, 998, 997, 0, -1, True, 2**63, "1", None]
            plan_id: Any = rng.choice(ids)
            actor: Any = " " if rng.random() < 0.1 else ACTOR
            if actor == " ":
                expected = "blank"
            elif int_code(plan_id, 2**63 - 1):
                expected = "bad_int"
            elif all(p["id"] != plan_id for p in plans):
                expected = "service_plan_not_found"
            else:
                expected = ""
            if expected:
                with pytest.raises(ERRORS[expected]) as caught:
                    deactivate_plan(store, actor, plan_id)
                assert caught.value.code == expected
                bump(expected)
            else:
                entry = next(p for p in plans if p["id"] == plan_id)
                result = deactivate_plan(store, actor, plan_id)
                audits += 1 if entry["active"] else 0
                bump("deactivated" if entry["active"] else "already_inactive")
                entry["active"] = 0
                assert projection([result]) == [entry]
        else:
            assets = ("GEN-1", "GEN-1", "GEN-2", "DRILL-1", "EXC-1", "SAW-1", "OLD-1", "NOPE")
            fields: dict[str, Any] = {
                "actor": ACTOR,
                "asset": rng.choice([*assets, " GEN-1 ", "bad code!"]),
                "name": rng.choice(
                    ["oil change", "filters", "belts", "Oil change", " oil change "]
                ),
                "days": rng.choice([1, 7, 30, 90, 365, 3650]),
                "meter": rng.choice([None, None, 50, 100, 100000]),
                "done": at(-rng.randrange(0, 400), rng.randrange(0, 24)),
            }
            if rng.random() < 0.35:
                key = rng.choice(list(faults))
                fields[key] = rng.choice(faults[key])
            expected = predict_create(fields)
            if expected:
                with pytest.raises(ERRORS[expected]) as caught:
                    make(fields)
                assert caught.value.code == expected
                bump(expected)
            else:
                code = fields["asset"].strip()
                status, meter_hours = YARD[code]
                entry = {
                    "id": len(plans) + 1,
                    "asset_id": yard[code],
                    "name": fields["name"].strip(),
                    "interval_days": fields["days"],
                    "interval_meter": fields["meter"],
                    "last_done_at": fmt(fields["done"]),
                    "last_meter": meter_hours,
                    "active": 1,
                    "asset_code": code,
                    "asset_status": status,
                    "meter_hours": meter_hours,
                }
                result = make(fields)
                assert projection([result]) == [entry]
                assert result["created_at"].endswith("Z")
                plans.append(entry)
                audits += 1
                bump("created")
        assert audit_count(store) == audits
        if step % 20 == 19:
            assert projection(list_plans(store, active_only=False)) == plans
            assert projection(list_plans(store)) == [p for p in plans if p["active"]]
            for code in ("GEN-1", "EXC-1"):
                assert projection(list_plans(store, code, active_only=False)) == [
                    p for p in plans if p["asset_code"] == code
                ]
    assert counters["created"] >= 25
    keys = "duplicate_plan asset_retired asset_lost asset_not_found bad_int bad_time blank "
    for key in (keys + "deactivated already_inactive service_plan_not_found").split():
        assert counters.get(key, 0) >= 2, (key, counters)


def test_due_model_over_many_instants(store: Store, yard: dict[str, int]) -> None:
    specs = [  # asset, name, days, meter, last_done, active, flip
        ("GEN-1", "oil change", 30, 100, at(-40), True, None),
        ("GEN-1", "filters", 10, None, at(-10), True, None),
        ("GEN-1", "belts", 365, 50, at(-1), True, None),
        ("GEN-2", "oil change", 30, None, at(-5), True, None),
        ("GEN-2", "chains", 7, 10, at(-20), True, None),
        ("DRILL-1", "oil change", 1, 10, at(-1, -1), True, None),
        ("EXC-1", "oil change", 90, 500, at(-10), False, None),
        ("GEN-2", "grease", 5, None, at(-9), True, "retired"),
        ("DRILL-1", "grease", 5, None, at(-8), True, "lost"),
    ]
    model: list[dict[str, Any]] = []
    for asset, name, days, meter, done, active, _flip in specs:
        plan = create_plan(store, ACTOR, asset, name, days, interval_meter=meter, last_done_at=done)
        if not active:
            deactivate_plan(store, ACTOR, int(plan["id"]))
        model.append({**projection([plan])[0], "active": 1 if active else 0})

    def sync(code: str, **fields: Any) -> None:
        set_asset(store, yard[code], **fields)
        renamed = {("asset_status" if k == "status" else k): v for k, v in fields.items()}
        for entry in model:
            if entry["asset_code"] == code:
                entry.update(renamed)

    sync("GEN-2", status="retired")
    sync("DRILL-1", status="lost")
    for code, meter in (("GEN-1", 650), ("GEN-2", 1005), ("DRILL-1", 40)):  # past/short/back
        sync(code, meter_hours=meter)

    def expected_due(moment: datetime) -> list[dict[str, Any]]:
        rows = []
        for entry in model:
            if not entry["active"]:
                continue
            due_at = datetime.strptime(entry["last_done_at"], "%Y-%m-%dT%H:%M:%SZ")
            due_at = due_at.replace(tzinfo=UTC) + timedelta(days=entry["interval_days"])
            meter_since = entry["meter_hours"] - entry["last_meter"]
            meter_due = (
                entry["interval_meter"] is not None and meter_since >= entry["interval_meter"]
            )
            reasons = (["time"] if due_at <= moment else []) + (["meter"] if meter_due else [])
            if not reasons:
                continue
            row = dict(entry)
            row.update(
                due_at=fmt(due_at),
                reasons=reasons,
                days_overdue=max((moment - due_at).days, 0) if "time" in reasons else 0,
                meter_since=meter_since,
                meter_overdue=meter_since - entry["interval_meter"] if meter_due else 0,
            )
            rows.append(row)
        rows.sort(key=lambda r: (-r["days_overdue"], -r["meter_overdue"], r["asset_code"], r["id"]))
        return rows

    rng = random.Random(7)
    instants = [at(-11), at(-10, seconds=-1), at(-10), at(-1), at(seconds=-1), at(), at(3, 12)]
    instants += [at(rng.randrange(-50, 60), rng.randrange(0, 24)) for _ in range(30)]
    audits = audit_count(store)
    for moment in instants:
        assert projection(due_plans(store, moment)) == expected_due(moment)
    shifted = at().astimezone(timezone(timedelta(hours=2)))  # same instant, offset spelling
    assert projection(due_plans(store, shifted)) == expected_due(at())
    assert (audit_count(store), projection(list_plans(store, active_only=False))) == (audits, model)


def test_generation_model_and_idempotence(store: Store, yard: dict[str, int]) -> None:
    def due_plan(asset: str, name: str, overdue: int, **kw: Any) -> dict[str, Any]:
        # Distinct overdue ages fix the generation order: most overdue first.
        return create_plan(store, ACTOR, asset, name, 30, last_done_at=at(-30 - overdue), **kw)

    gen_oil, gen_filters, gen_belts = (
        due_plan("GEN-1", n, o) for n, o in [("oil change", 12), ("filters", 11), ("belts", 10)]
    )
    saw, old = due_plan("MIX-1", "grease", 9), due_plan("MIX-2", "grease", 8)
    covered, clashing = due_plan("GEN-2", "oil change", 7), due_plan("GEN-2", "chains", 6)
    blocked, exc_done = due_plan("PUMP-1", "oil change", 5), due_plan("EXC-1", "filters", 4)
    not_due = create_plan(store, ACTOR, "GEN-1", "coolant", 90, last_done_at=at(-10))
    inactive = due_plan("GEN-1", "hoses", 20)
    deactivate_plan(store, ACTOR, int(inactive["id"]))
    set_asset(store, yard["MIX-1"], status="retired")
    set_asset(store, yard["MIX-2"], status="lost")
    manual_cover = schedule_maintenance(store, ACTOR, "GEN-2", "oil change", at(10), at(11))
    schedule_maintenance(store, ACTOR, "PUMP-1", "inspection", at(-1), at(2))
    done_cover = schedule_maintenance(store, ACTOR, "EXC-1", "filters", at(-5), at(-4))
    complete_maintenance(store, ACTOR, int(done_cover["id"]))
    cancelled_cover = schedule_maintenance(store, ACTOR, "EXC-1", "filters", at(-3), at(-2))
    cancel_maintenance(store, ACTOR, int(cancelled_cover["id"]))
    customer = insert_customer(store, "CUST-1")
    insert_reservation(store, customer, [(yard["GEN-2"], 10000)], starts_at=fmt(at(0, 3)),
                       ends_at=fmt(at(2)), quoted_cents=20000)  # fmt: skip
    generated = (result := generate_due_orders(store, ACTOR, at()))["generated"]
    assert result["as_of"] == fmt(at())
    assert [(o["plan_id"], o["kind"], o["starts_at"], o["ends_at"]) for o in generated] == [
        (gen_oil["id"], "oil change", fmt(at()), fmt(at(1))),
        (gen_filters["id"], "filters", fmt(at(1)), fmt(at(2))),
        (gen_belts["id"], "belts", fmt(at(2)), fmt(at(3))),
        (exc_done["id"], "filters", fmt(at()), fmt(at(1))),
    ]
    for order in generated:
        assert [order[k] for k in ("status", "reasons", "cost_cents")] == ["scheduled", ["time"], 0]
        assert order["note"] == f"service plan {order['plan_id']} due by time"
    assert [(s["plan_id"], s["asset_code"], s["name"], s["reason"]) for s in result["skipped"]] == [
        (saw["id"], "MIX-1", "grease", "asset_retired"),
        (old["id"], "MIX-2", "grease", "asset_lost"),
        (covered["id"], "GEN-2", "oil change", "open_order_exists"),
        (clashing["id"], "GEN-2", "chains", "maintenance_conflict"),
        (blocked["id"], "PUMP-1", "oil change", "maintenance_conflict"),
    ]
    assert str(manual_cover["id"]) in result["skipped"][2]["detail"]
    for plan in (gen_oil, gen_filters, gen_belts, exc_done):
        after = get_plan(store, int(plan["id"]))
        assert after["last_done_at"] == fmt(at())
        assert after["last_meter"] == YARD[str(plan["asset_code"])][1]
        assert audit_actions(store, "service_plan", int(plan["id"]))[-1] == "service_plan.generate"
    for plan in (saw, old, covered, clashing, blocked, not_due, inactive):
        after = get_plan(store, int(plan["id"]))
        assert after["last_done_at"] == plan["last_done_at"]
        assert "service_plan.generate" not in audit_actions(store, "service_plan", int(plan["id"]))

    # Idempotent at the same instant: nothing new, same skips verbatim.
    second = generate_due_orders(store, ACTOR, at())
    assert (second["generated"], second["skipped"]) == ([], result["skipped"])
    # Cancelling a generated order does not rewind its plan clock.
    cancel_maintenance(store, ACTOR, int(generated[0]["id"]))
    assert [p["id"] for p in due_plans(store, at()) if p["asset_code"] == "GEN-1"] == []
    # One interval later: still-open orders cover filters/belts, oil rebooks.
    later = generate_due_orders(store, ACTOR, at(30))
    gen_later = [o for o in later["generated"] if o["asset_code"] == "GEN-1"]
    assert [(o["plan_id"], o["starts_at"], o["ends_at"]) for o in gen_later] == [
        (gen_oil["id"], fmt(at(30)), fmt(at(31)))
    ]
    skipped_later = {s["plan_id"]: s["reason"] for s in later["skipped"]}
    assert [skipped_later[p["id"]] for p in (gen_filters, gen_belts)] == ["open_order_exists"] * 2


def test_validation_precedence_and_boundaries(store: Store, yard: dict[str, int]) -> None:
    plan = create_plan(store, ACTOR, "GEN-1", "oil change", 30, last_done_at=at(-40))
    audits = audit_count(store)
    naive = datetime(2026, 1, 1, 9, 0)
    # Stacked faults pin the order: actor, name, days, meter, done, asset, duplicate.
    stacked: list[tuple[tuple[Any, ...], dict[str, Any], str]] = [
        ((" ", "NOPE", " ", 0), {"interval_meter": 0, "last_done_at": naive}, "blank"),
        ((ACTOR, "NOPE", "n" * 81, 0), {"interval_meter": 0, "last_done_at": naive}, "too_long"),
        ((ACTOR, "NOPE", "oil", 0), {"interval_meter": 0, "last_done_at": naive}, "bad_int"),
        ((ACTOR, "NOPE", "oil", 30), {"interval_meter": 0, "last_done_at": naive}, "bad_int"),
        ((ACTOR, "NOPE", "oil", 30), {"last_done_at": naive}, "bad_time"),
        ((ACTOR, "bad code!", "oil change", 30), {}, "bad_code"),
        ((ACTOR, "NOPE", "oil change", 30), {}, "asset_not_found"),
        ((ACTOR, "SAW-1", "oil change", 30), {}, "asset_retired"),
        ((ACTOR, "OLD-1", "oil change", 30), {}, "asset_lost"),
        ((ACTOR, "GEN-1", " oil change ", 30), {}, "duplicate_plan"),
    ]
    for args, kwargs, code in stacked:
        with pytest.raises(ERRORS[code]) as caught:
            create_plan(store, *args, **kwargs)
        assert caught.value.code == code
    # fmt: off
    for call, code in [
        (lambda: deactivate_plan(store, " ", 0), "blank"),
        (lambda: deactivate_plan(store, ACTOR, True), "bad_int"),
        (lambda: deactivate_plan(store, ACTOR, 2**63), "bad_int"),
        (lambda: deactivate_plan(store, ACTOR, 999), "service_plan_not_found"),
        (lambda: get_plan(store, "1"), "bad_int"),  # type: ignore[arg-type]
        (lambda: get_plan(store, 2**63 - 1), "service_plan_not_found"),
        (lambda: list_plans(store, "bad code!"), "bad_code"),
        (lambda: list_plans(store, "NOPE"), "asset_not_found"),
        (lambda: due_plans(store, naive), "bad_time"),
        (lambda: due_plans(store, at() + timedelta(microseconds=1)), "bad_time"),
        (lambda: due_plans(store, "2026-02-02T09:00:00Z"), "bad_time"),  # type: ignore[arg-type]
        (lambda: due_plans(store, 20260202), "bad_time"),  # type: ignore[arg-type]
        (lambda: generate_due_orders(store, " ", naive), "blank"),
        (lambda: generate_due_orders(store, ACTOR, naive), "bad_time"),
        *[(lambda tz=tz: due_plans(store, at().replace(tzinfo=tz)), "bad_time")
          for tz in (OffsetlessTz(), BrokenTz(), WideTz())],
        *[(lambda tz=tz: create_plan(store, ACTOR, "GEN-1", "x", 30,
           last_done_at=at().replace(tzinfo=tz)), "bad_time")
          for tz in (OffsetlessTz(), BrokenTz(), WideTz())],
        (lambda: due_plans(store, 10**5000), "bad_time"),  # type: ignore[arg-type]
        *[(lambda v=v: list_plans(store, active_only=v), "bad_bool")
          for v in ("no", 1, None)],
        (lambda: create_plan(store, ACTOR, "GEN-1", "x", 10**5000), "bad_int"),
        (lambda: create_plan(store, ACTOR, "GEN-1", "x", 30, interval_meter=10**5000), "bad_int"),
    ]:
        with pytest.raises(ERRORS[code]) as caught:
            call()
        assert caught.value.code == code
        assert len(caught.value.message) < 300
    assert audit_count(store) == audits
    assert projection(list_plans(store, active_only=False)) == projection([plan])
    for column, value, code in [("interval_days", "abc", "service_plan_corrupt"),
            ("interval_days", 30.5, "service_plan_corrupt"),
            ("interval_meter", "x", "service_plan_corrupt"),
            ("last_meter", "x", "service_plan_corrupt"),
            ("last_done_at", "2026-01-01T09:00:00.500Z", "bad_time"),
            ("last_done_at", "garbage", "bad_time")]:
        sql = f"UPDATE service_plans SET {column} = ? WHERE id = ?"  # noqa: S608
        store.connection.execute(sql, (value, plan["id"]))
        with pytest.raises(ERRORS[code]) as caught:
            due_plans(store, at())
        assert caught.value.code == code and len(caught.value.message) < 300
        store.connection.execute(sql, (plan[column], plan["id"]))
    # Exact boundaries: 80-char name, 120-char actor, 1/3650 days, int64 meter.
    edge = create_plan(store, "a" * 120, " GEN-2 ", f" {'n' * 80} ", 1, interval_meter=1,
                       last_done_at=at(30).astimezone(timezone(timedelta(hours=-5))))
    # fmt: on
    assert (edge["name"], edge["last_done_at"]) == ("n" * 80, fmt(at(30)))
    assert [p["id"] for p in due_plans(store, at())] == [plan["id"]]
    wide = create_plan(
        store, ACTOR, "EXC-1", "overhaul", 3650, interval_meter=2**63 - 1, last_done_at=at(-1)
    )
    assert wide["interval_days"] == 3650
    assert all(
        p["id"] != wide["id"] or p["reasons"] != ["meter"] for p in due_plans(store, at(3650))
    )


def test_current_register_and_name_reuse(store: Store, yard: dict[str, int]) -> None:
    generations = []
    for _ in range(3):
        plan = create_plan(
            store, ACTOR, "GEN-1", "oil change", 30, interval_meter=100, last_done_at=at(-40)
        )
        generations.append(plan)
        if len(generations) < 3:
            deactivate_plan(store, ACTOR, int(plan["id"]))
    third = generations[-1]
    assert [p["active"] for p in list_plans(store, "GEN-1", active_only=False)] == [0, 0, 1]
    # The register is read live: rename, meter move and status flip show at once.
    set_asset(store, yard["GEN-1"], code="GEN-9", meter_hours=450, status="maintenance")
    due = due_plans(store, at())
    assert [
        (p["id"], p["asset_code"], p["asset_status"], p["meter_since"], p["reasons"]) for p in due
    ] == [(third["id"], "GEN-9", "maintenance", -50, ["time"])]
    assert list_plans(store, "GEN-9")[0]["meter_hours"] == 450
    with pytest.raises(NotFoundError) as caught:
        list_plans(store, "GEN-1")
    assert caught.value.code == "asset_not_found"
    # Generation resets the meter clock to the current (lower) reading.
    result = generate_due_orders(store, ACTOR, at())
    assert [o["plan_id"] for o in result["generated"]] == [third["id"]]
    assert get_plan(store, int(third["id"]))["last_meter"] == 450
    # The old code is free: a fresh asset reusing it takes the same plan name.
    insert_asset(
        store, "GEN-1", insert_depot(store, "EAST"), insert_category(store, "TOOLS"), meter_hours=10
    )
    fresh = create_plan(store, ACTOR, "GEN-1", "oil change", 30, last_done_at=at(-40))
    assert fresh["last_meter"] == 10
    assert [p["asset_code"] for p in list_plans(store)] == ["GEN-9", "GEN-1"]


def test_cli_service_plan_law(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)

    def sp(*args: str) -> tuple[int, Any]:
        return run_cli_json(db, capsys, "service-plan", *args)

    def sp_ok(*args: str) -> Any:
        return cli_ok(db, capsys, "service-plan", *args)

    def create(name: str, days: str = "30", asset: str = "DRILL-1", last: str | None = None):
        args = ["create", "--asset", asset, "--name", name, "--interval-days", days]
        if last:
            args += ["--interval-meter", "100", "--last-done-at", last]
        return sp(*args)

    assert sp("due", "--as-of", "2026-02-02T09:00:00Z") == (0, [])
    code, plan = create("oil change", last="2026-01-01T09:00:00Z")
    assert code == 0
    assert (plan["asset_code"], plan["last_done_at"]) == ("DRILL-1", "2026-01-01T09:00:00Z")
    refusals = [
        (create("oil change"), 1, "duplicate_plan"),
        (create("x", asset="NOPE"), 1, "asset_not_found"),
        (create("x", days="0"), 2, "bad_int"),
        (sp("show", "999"), 1, "service_plan_not_found"),
        (sp("list", "--asset", "NOPE"), 1, "asset_not_found"),
    ]
    for (code, document), exit_code, error in refusals:
        assert (code, document["error"]) == (exit_code, error)
    code, due = sp("due", "--as-of", "2026-02-02T09:00:00Z")
    assert code == 1
    assert [(p["id"], p["reasons"], p["days_overdue"]) for p in due] == [(plan["id"], ["time"], 2)]
    code, result = sp("generate", "--as-of", "2026-02-02T09:00:00Z")
    assert code == 0
    assert [o["plan_id"] for o in result["generated"]] == [plan["id"]]
    assert result["skipped"] == []
    code, result = sp("generate", "--as-of", "2026-02-02T09:00:00Z")
    assert (code, result["generated"], result["skipped"]) == (0, [], [])
    assert sp_ok("show", str(plan["id"]))["last_done_at"] == "2026-02-02T09:00:00Z"
    # A covered due plan makes generate a partial answer: exit 1, clock kept.
    code, filters = create("filters", last="2026-01-01T09:00:00Z")
    assert code == 0
    window = "maintenance schedule --asset DRILL-1 --kind filters".split()  # noqa: SIM905
    cli_ok(db, capsys, *window, "--from", "2026-03-01T09:00:00Z", "--to", "2026-03-02T09:00:00Z")
    code, result = sp("generate", "--as-of", "2026-02-02T09:00:00Z")
    assert code == 1
    assert result["generated"] == []
    assert [(s["plan_id"], s["reason"]) for s in result["skipped"]] == [
        (filters["id"], "open_order_exists")
    ]
    assert sp_ok("deactivate", str(filters["id"]))["active"] == 0
    assert [p["id"] for p in sp_ok("list")] == [plan["id"]]
    assert [p["id"] for p in sp_ok("list", "--include-inactive")] == [plan["id"], filters["id"]]
