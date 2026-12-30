"""Property price history: exact timelines, markers, drift and refusals."""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    BrokenTz,
    OffsetlessTz,
    WideTz,
    audit_count,
    raises_code,
    run_cli_json,
    seed_registry_fleet,
)
from kitward import price_history as ph
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.store import Store

# fmt: off
UTC = timezone.utc
REG = "2026-01-01T00:00:00Z"
BASE = datetime(2026, 1, 1, tzinfo=UTC)
RATES = {"GEN-1": 10_000, "GEN-2": 15_000, "SAW-1": 2_500}

def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
def seed(store: Store, actor: str) -> dict[str, dict[str, Any]]:
    seed_registry_fleet(store, actor, list(RATES))
    with store.transaction() as conn:
        conn.execute("UPDATE assets SET created_at = ?", (REG,))
    return {code: {"initial": rate, "current": rate, "changes": []}
            for code, rate in RATES.items()}
def expected_history(code: str, model: dict[str, Any]) -> dict[str, Any]:
    changes = model["changes"]
    starts = [REG] + [c["changed_at"] for c in changes]
    rates = [model["initial"]] + [c["new_daily_rate_cents"] for c in changes]
    periods = [{"daily_rate_cents": rate, "effective_from": start,
                "effective_until": starts[i + 1] if i + 1 < len(starts) else None,
                "source": "initial" if i == 0 else "rate_change",
                "change_id": None if i == 0 else changes[i - 1]["id"]}
               for i, (start, rate) in enumerate(zip(starts, rates, strict=True))]
    return {"asset_code": code, "registered_at": REG,
            "initial_daily_rate_cents": model["initial"],
            "current_daily_rate_cents": model["current"], "consistent": True,
            "change_count": len(changes),
            "changes": [{"id": c["id"], "actor": c["actor"],
                         "recorded_at": c["recorded_at"], "parsed": True,
                         "old_daily_rate_cents": c["old_daily_rate_cents"],
                         "new_daily_rate_cents": c["new_daily_rate_cents"],
                         "delta_cents": c["delta_cents"], "reason": c["reason"],
                         "changed_at": c["changed_at"]} for c in changes],
            "periods": periods}
def expected_rate_at(code: str, model: dict[str, Any], moment: datetime) -> dict[str, Any]:
    text, chosen = stamp(moment), None
    for period in expected_history(code, model)["periods"]:
        until = period["effective_until"]
        if period["effective_from"] <= text and (until is None or text < until):
            chosen = period
    assert chosen is not None
    return {"asset_code": code, "at": text,
            "daily_rate_cents": chosen["daily_rate_cents"], "source": chosen["source"],
            "change_id": chosen["change_id"],
            "effective_from": chosen["effective_from"],
            "effective_until": chosen["effective_until"]}
def marker(store: Store, asset_id: int, detail: str, *, action: str = ph.RATE_CHANGE_ACTION,
           entity: str = "asset", actor: str = "seeder",
           created: str = "2026-02-01T09:00:00Z") -> int:
    with store.transaction() as conn:
        row = conn.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)", (actor, action, entity, asset_id, detail, created))
        return int(row.lastrowid or 0)
def add_asset(store: Store, code: str, rate: int) -> int:
    with store.transaction() as conn:
        row = conn.execute(
            "INSERT INTO assets(code, name, category_id, depot_id, daily_rate_cents, "
            "deposit_cents, replacement_cents, created_at) VALUES (?, ?, 1, 1, ?, 0, 0, ?)",
            (code, code, rate, REG))
        return int(row.lastrowid or 0)
def detail(code: str, old: int, new: int, reason: str = "hand written",
           changed: str = "2026-03-01T09:00:00Z", **extra: Any) -> str:
    body = {"asset_code": code, "old_daily_rate_cents": old,
            "new_daily_rate_cents": new, "reason": reason, "changed_at": changed}
    body.update(extra)
    return json.dumps(body, sort_keys=True)

def test_seeded_walk_exact_model(store: Store, actor: str) -> None:
    models = seed(store, actor)
    rng = random.Random(20261227)  # noqa: S311 - seeded test data
    offsets = dict.fromkeys(RATES, 0)
    counts = {"valid": 0, "same": 0, "zero": 0, "fault": 0, "offset": 0}
    pool = [0, 1, 999, 2_500, 10_000, 12_345, 99_999, 10**12]
    for step in range(180):
        code = rng.choice(list(RATES))
        model, before = models[code], audit_count(store)
        roll = rng.random()
        if roll < 0.72:  # a valid change, sometimes at the previous instant
            advance = 0 if rng.random() < 0.25 else rng.randrange(1, 6) * 86_400
            if offsets[code] + advance > 300 * 86_400:
                advance = 0
            offsets[code] += advance
            moment = BASE + timedelta(seconds=offsets[code])
            rate = rng.choice(pool)
            if rate == model["current"]:
                rate += 1
            reason = f"repricing {step}"
            spelling: Any = stamp(moment)
            if rng.random() < 0.3:
                spelling = (moment + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S+02:00")
                counts["offset"] += 1
            elif rng.random() < 0.3:
                spelling = moment
            result = ph.record_rate_change(
                store, f" {actor} ", f" {code} ", rate, f" {reason} ", at=spelling)
            assert result == {"id": result["id"], "asset_code": code, "actor": actor,
                              "old_daily_rate_cents": model["current"],
                              "new_daily_rate_cents": rate,
                              "delta_cents": rate - model["current"], "reason": reason,
                              "changed_at": stamp(moment),
                              "recorded_at": result["recorded_at"],
                              "current_daily_rate_cents": rate}
            model["changes"].append(result)
            model["current"] = rate
            counts["valid"] += 1
            counts["same"] += advance == 0 and len(model["changes"]) > 1
            counts["zero"] += rate == 0
            assert audit_count(store) == before + 1
        else:  # one injected fault, predicted exactly, writing nothing
            fault = rng.choice(["unchanged", "backdated", "future", "bad_rate", "blank"])
            at: Any = stamp(BASE + timedelta(seconds=offsets[code]))
            rate, reason, error, want = model["current"] + 7, "fault", ValidationError, "bad_time"
            if fault == "unchanged":
                rate, error, want = model["current"], StateError, "rate_unchanged"
            elif fault == "backdated" and offsets[code]:
                at = stamp(BASE + timedelta(seconds=offsets[code] - 1))
            elif fault == "future":
                at = "2999-01-01T00:00:00Z"
            elif fault == "bad_rate":
                rate, want = -5, "bad_money"
            elif fault == "blank":
                reason, want = "  ", "blank"
            else:
                rate, error, want = model["current"], StateError, "rate_unchanged"
            with raises_code(error, want):
                ph.record_rate_change(store, actor, code, rate, reason, at=at)
            counts["fault"] += 1
            assert audit_count(store) == before
        assert ph.rate_history(store, code) == expected_history(code, model)
        probe = BASE + timedelta(seconds=rng.randrange(0, 320 * 86_400))
        assert ph.rate_at(store, code, probe) == expected_rate_at(code, model, probe)
        if model["changes"]:
            edge = datetime.fromisoformat(
                model["changes"][-1]["changed_at"].replace("Z", "+00:00"))
            for moment in (edge - timedelta(seconds=1), edge, edge + timedelta(seconds=1)):
                if moment >= BASE:
                    assert ph.rate_at(store, code, moment) == \
                        expected_rate_at(code, model, moment)
    assert counts["valid"] >= 90 and counts["fault"] >= 30
    assert counts["same"] >= 3 and counts["zero"] >= 2 and counts["offset"] >= 5
    before = audit_count(store)
    for code, model in models.items():
        assert ph.rate_history(store, code) == expected_history(code, model)
    assert audit_count(store) == before  # reads write nothing

def test_validation_precedence_and_boundaries(store: Store, actor: str) -> None:
    models = seed(store, actor)
    march = "2026-03-01T09:00:00Z"
    cases: list[tuple[tuple[Any, ...], dict[str, Any], type[Exception], str]] = [
        ((" ", "", -1, ""), {"at": "junk"}, ValidationError, "blank"),  # actor first
        ((actor, "NOPE-1", -1, " "), {"at": "junk"}, ValidationError, "blank"),  # reason
        ((actor, "NOPE-1", -1, "why"), {"at": "junk"}, ValidationError, "bad_money"),  # rate
        ((actor, "NOPE-1", 5, "why"), {"at": "junk"}, ValidationError, "bad_time"),  # at parse
        ((actor, "NOPE-1", 5, "why"), {"at": "2999-01-01T00:00:00Z"},
         ValidationError, "bad_time"),  # future before existence
        ((actor, "bad code!", 5, "why"), {"at": march}, ValidationError, "bad_code"),
        ((actor, " ", 5, "why"), {"at": march}, ValidationError, "blank"),
        ((actor, "NOPE-1", 5, "why"), {"at": march}, NotFoundError, "asset_not_found"),
        ((actor, "GEN-1", 5, "why"), {"at": "2025-12-31T23:59:59Z"},
         ValidationError, "bad_time"),  # before registration
        (("x" * 121, "GEN-1", 5, "why"), {"at": march}, ValidationError, "too_long"),
        ((actor, "GEN-1", 5, "x" * 501), {"at": march}, ValidationError, "too_long"),
        ((actor, "GEN-1", None, "why"), {"at": march}, ValidationError, "bad_money"),
        ((actor, "GEN-1", True, "why"), {"at": march}, ValidationError, "bad_money"),
        ((actor, "GEN-1", 10**14 + 1, "why"), {"at": march}, ValidationError, "bad_money"),
        ((actor, "GEN-1", 10**5000, "why"), {"at": march}, ValidationError, "bad_money"),
        ((actor, "GEN-1", 5, None), {"at": march}, ValidationError, "blank"),
        ((actor, "GEN-1", 5, "why"), {"at": datetime(2026, 3, 1, 9)},
         ValidationError, "bad_time"),  # naive
        ((actor, "GEN-1", 5, "why"), {"at": "2026-03-01T09:00:00.500Z"},
         ValidationError, "bad_time"),  # fractional text
        ((actor, "GEN-1", 5, "why"),
         {"at": datetime(2026, 3, 1, 9, tzinfo=UTC, microsecond=1)},
         ValidationError, "bad_time"),  # fractional datetime
        ((actor, "GEN-1", 5, "why"), {"at": ""}, ValidationError, "bad_time"),
        ((actor, "GEN-1", 5, "why"), {"at": "2026-03-01"}, ValidationError, "bad_time"),
        ((actor, "GEN-1", 5, "why"), {"at": 42}, ValidationError, "bad_time"),
        ((actor, "GEN-1", 5, "why"),
         {"at": datetime(2026, 3, 1, 9, tzinfo=OffsetlessTz())},
         ValidationError, "bad_time"),  # offset-less tzinfo is naive in effect
        ((actor, "GEN-1", 5, "why"),
         {"at": datetime(2026, 3, 1, 9, tzinfo=BrokenTz())},
         ValidationError, "bad_time"),  # broken tzinfo must not crash raw
        ((actor, "GEN-1", 5, "why"),
         {"at": datetime(2026, 3, 1, 9, tzinfo=WideTz())},
         ValidationError, "bad_time"),  # a full day's offset is not an offset
        ((actor, "GEN-1", 5, "why"), {"at": "x" * 5000},
         ValidationError, "bad_time"),  # huge garbage never rendered whole
        ((actor, "GEN-1", 5, "why"), {"at": 10**5000},
         ValidationError, "bad_time"),  # absurd instant never rendered
    ]
    before = audit_count(store)
    for args, kwargs, error, code in cases:
        with raises_code(error, code) as caught:
            ph.record_rate_change(store, *args, **kwargs)
        assert len(str(caught.value)) < 300
    assert audit_count(store) == before
    assert ph.rate_history(store, "GEN-1") == expected_history("GEN-1", models["GEN-1"])
    # Reader precedence: instant shape, then existence, then registration.
    with raises_code(ValidationError, "bad_time"):
        ph.rate_at(store, "NOPE-1", "junk")
    with raises_code(NotFoundError, "asset_not_found"):
        ph.rate_at(store, "NOPE-1", "2025-01-01T00:00:00Z")
    with raises_code(StateError, "before_registration"):
        ph.rate_at(store, "GEN-1", "2025-12-31T23:59:59Z")
    with raises_code(ValidationError, "bad_code"):
        ph.rate_history(store, "bad code!")
    # Exact boundaries admitted: actor/reason caps, zero, storable cap, at
    # registration and at the previous change.
    first = ph.record_rate_change(store, "a" * 120, "GEN-1", 0, "r" * 500, at=REG)
    second = ph.record_rate_change(store, actor, "GEN-1", 10**14, "cap", at=REG)
    assert (first["new_daily_rate_cents"], second["delta_cents"]) == (0, 10**14)
    with raises_code(ValidationError, "bad_time"):  # monotonic beats unchanged
        ph.record_rate_change(store, actor, "GEN-1", 10**14, "back", at="2025-12-31T23:59:59Z")
    # Retired/lost refuse recording (status before the registration check)
    # while history and rate_at keep answering.
    for status in ("retired", "lost"):
        with store.transaction() as conn:
            conn.execute("UPDATE assets SET status = ? WHERE code = 'GEN-2'", (status,))
        with raises_code(StateError, f"asset_{status}"):
            ph.record_rate_change(store, actor, "GEN-2", 5, "late", at="2025-01-01T00:00:00Z")
        assert ph.rate_at(store, "GEN-2", march)["daily_rate_cents"] == 15_000
        assert ph.rate_history(store, "GEN-2")["consistent"] is True

def test_marker_matrix_and_chain_breaks(store: Store, actor: str) -> None:
    seed(store, actor)
    unreadable = ["not json", "[]", "{}", detail("OTHER-1", 100, 200),
                  detail("X-1", True, 200), detail("X-1", 100, -1),
                  json.dumps({"asset_code": "X-1", "old_daily_rate_cents": 100,
                              "new_daily_rate_cents": 200.5, "reason": "why",
                              "changed_at": "2026-03-01T09:00:00Z"}),
                  detail("X-1", 100, 200, reason="  "),
                  json.dumps({"asset_code": "X-1", "old_daily_rate_cents": 100,
                              "new_daily_rate_cents": 200, "reason": 7,
                              "changed_at": "2026-03-01T09:00:00Z"}),
                  detail("X-1", 100, 200, changed="2026-03-01T09:00:00.500Z"),
                  detail("X-1", 100, 200, changed="2026-03-01T09:00:00"),
                  detail("X-1", 100, 200, changed="junk"),
                  detail("X-1", 100, 200, extra=1),
                  json.dumps({"asset_code": "X-1", "old_daily_rate_cents": 100,
                              "new_daily_rate_cents": 200, "reason": "why"})]
    for index, body in enumerate(unreadable):
        code = f"X-{index}"
        asset_id = add_asset(store, code, 200)
        marker_id = marker(store, asset_id, body.replace("X-1", code))
        history = ph.rate_history(store, code)
        assert history["consistent"] is False and history["periods"] == []
        assert history["initial_daily_rate_cents"] == 200  # current, untrusted chain
        assert history["changes"] == [{"id": marker_id, "actor": "seeder",
                                        "recorded_at": "2026-02-01T09:00:00Z",
                                        "parsed": False, "old_daily_rate_cents": None,
                                        "new_daily_rate_cents": None, "delta_cents": None,
                                        "reason": None, "changed_at": None}]
        with raises_code(StateError, "rate_history_corrupt"):
            ph.rate_at(store, code, "2026-03-01T09:00:00Z")
        with raises_code(StateError, "rate_history_corrupt"):
            ph.record_rate_change(store, actor, code, 300, "on top",
                                  at="2026-04-01T09:00:00Z")
    # A readable hand-written marker: offset normalised, reason verbatim.
    asset_id = add_asset(store, "HAND-1", 200)
    marker(store, asset_id, detail("HAND-1", 100, 200, reason=" padded reason ",
                                   changed="2026-03-01T11:00:00+02:00"))
    history = ph.rate_history(store, "HAND-1")
    assert history["consistent"] is True
    assert history["initial_daily_rate_cents"] == 100
    assert history["changes"][0]["reason"] == " padded reason "
    assert history["changes"][0]["changed_at"] == "2026-03-01T09:00:00Z"
    assert ph.rate_at(store, "HAND-1", "2026-03-01T08:59:59Z")["daily_rate_cents"] == 100
    # Chain breaks: old-rate mismatch and backwards instants, both parsed.
    for code, second in (("BREAK-1", detail("BREAK-1", 999, 300,
                                            changed="2026-04-01T09:00:00Z")),
                         ("BREAK-2", detail("BREAK-2", 200, 300,
                                            changed="2026-02-01T09:00:00Z"))):
        asset_id = add_asset(store, code, 300)
        marker(store, asset_id, detail(code, 100, 200))
        marker(store, asset_id, second)
        history = ph.rate_history(store, code)
        assert history["consistent"] is False and history["periods"] == []
        assert [c["parsed"] for c in history["changes"]] == [True, True]
        with raises_code(StateError, "rate_history_corrupt"):
            ph.record_rate_change(store, actor, code, 400, "on top",
                                  at="2026-05-01T09:00:00Z")
    # Markers on another entity, action or asset are invisible.
    asset_id = add_asset(store, "QUIET-1", 500)
    marker(store, asset_id, detail("QUIET-1", 100, 500), entity="customer")
    marker(store, asset_id, detail("QUIET-1", 100, 500), action="asset.renamed")
    marker(store, asset_id + 999, detail("QUIET-1", 100, 500))
    history = ph.rate_history(store, "QUIET-1")
    assert history["change_count"] == 0 and history["consistent"] is True
    assert history["initial_daily_rate_cents"] == 500

def test_drift_is_flagged_never_backdated(store: Store, actor: str) -> None:
    models = seed(store, actor)
    model = models["GEN-1"]
    for rate, at in ((12_000, "2026-03-01T09:00:00Z"), (9_000, "2026-06-01T09:00:00Z")):
        model["changes"].append(ph.record_rate_change(store, actor, "GEN-1", rate,
                                                      "season", at=at))
        model["current"] = rate
    with store.transaction() as conn:
        conn.execute("UPDATE assets SET daily_rate_cents = 7777 WHERE code = 'GEN-1'")
    history = ph.rate_history(store, "GEN-1")
    expected = expected_history("GEN-1", model)
    expected.update(consistent=False, current_daily_rate_cents=7777)
    assert history == expected  # recorded periods still tile exactly
    assert ph.rate_at(store, "GEN-1", "2026-05-31T23:59:59Z")["daily_rate_cents"] == 12_000
    for at in ("2026-06-01T09:00:00Z", "2027-01-01T00:00:00Z"):
        assert ph.rate_at(store, "GEN-1", at) == {
            "asset_code": "GEN-1", "at": at, "daily_rate_cents": 7777,
            "source": "current_unrecorded", "change_id": None,
            "effective_from": None, "effective_until": None}
    # Drift refuses recording before monotonic and unchanged checks.
    with raises_code(StateError, "rate_history_drift"):
        ph.record_rate_change(store, actor, "GEN-1", 7777, "same", at="2026-01-01T00:00:00Z")
    # Reconciling the register to the recorded rate heals the history.
    with store.transaction() as conn:
        conn.execute("UPDATE assets SET daily_rate_cents = 9000 WHERE code = 'GEN-1'")
    assert ph.rate_history(store, "GEN-1") == expected_history("GEN-1", model)
    # Corrupt beats drift when both are present.
    with store.transaction() as conn:
        conn.execute("UPDATE assets SET daily_rate_cents = 1 WHERE code = 'GEN-1'")
        conn.execute("UPDATE audit_log SET detail = 'junk' WHERE action = ? "
                     "AND id = (SELECT MAX(id) FROM audit_log WHERE action = ?)",
                     (ph.RATE_CHANGE_ACTION, ph.RATE_CHANGE_ACTION))
    with raises_code(StateError, "rate_history_corrupt"):
        ph.record_rate_change(store, actor, "GEN-1", 8000, "on top",
                              at="2026-07-01T09:00:00Z")

def test_marker_and_register_land_together(store: Store, actor: str) -> None:
    seed(store, actor)
    result = ph.record_rate_change(store, "  ops lead ", "GEN-1", 12_345,
                                   "  Ünïcode\n=formula reason  ",
                                   at="2026-03-01T11:00:00+02:00")
    row = store.fetch_one("SELECT actor, action, entity, entity_id, detail, created_at "
                          "FROM audit_log WHERE id = ?", (result["id"],))
    asset = store.fetch_one("SELECT id, daily_rate_cents FROM assets WHERE code = 'GEN-1'")
    assert asset is not None and row is not None
    assert asset["daily_rate_cents"] == 12_345
    assert row["actor"] == "ops lead" and row["action"] == "asset.rate_change"
    assert row["entity"] == "asset" and row["entity_id"] == asset["id"]
    assert row["created_at"] == result["recorded_at"]
    assert row["detail"] == json.dumps(
        {"asset_code": "GEN-1", "changed_at": "2026-03-01T09:00:00Z",
         "new_daily_rate_cents": 12_345, "old_daily_rate_cents": 10_000,
         "reason": "Ünïcode\n=formula reason"}, sort_keys=True)
    other = store.fetch_one("SELECT daily_rate_cents FROM assets WHERE code = 'GEN-2'")
    assert other == {"daily_rate_cents": 15_000}  # neighbours untouched
    # Name and maintenance status do not disturb the timeline.
    with store.transaction() as conn:
        conn.execute("UPDATE assets SET name = 'Renamed', status = 'maintenance' "
                     "WHERE code = 'GEN-1'")
    assert ph.rate_history(store, "GEN-1")["consistent"] is True
    ph.record_rate_change(store, actor, "GEN-1", 13_000, "workshop rate",
                          at="2026-04-01T09:00:00Z")
    # Default instant is now: the change is in force from its own stamp.
    before = datetime.now(UTC).replace(microsecond=0)
    now_result = ph.record_rate_change(store, actor, "GEN-2", 16_000, "today")
    after = datetime.now(UTC).replace(microsecond=0)
    assert stamp(before) <= now_result["changed_at"] <= stamp(after)
    assert ph.rate_at(store, "GEN-2", now_result["changed_at"])["daily_rate_cents"] == 16_000
    assert ph.rate_history(store, "GEN-2")["consistent"] is True

def test_cli_rate_law(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                      actor: str) -> None:
    db = str(tmp_path / "kitward.db")
    opened = Store.open(db)
    models = seed(opened, actor)
    opened.close()
    code, changed = run_cli_json(db, capsys, "asset", "rate", "GEN-1",
                                 "--daily-rate", "120.00", "--reason", "spring",
                                 "--at", "2026-03-01T09:00:00Z")
    assert code == 0 and changed["old_daily_rate_cents"] == 10_000
    assert changed["new_daily_rate_cents"] == 12_000 and changed["delta_cents"] == 2_000
    models["GEN-1"]["changes"].append(changed)
    models["GEN-1"]["current"] = 12_000
    code, history = run_cli_json(db, capsys, "asset", "rate-history", "GEN-1")
    assert code == 0 and history == expected_history("GEN-1", models["GEN-1"])
    code, answer = run_cli_json(db, capsys, "asset", "rate-at", "GEN-1",
                                "--at", "2026-02-01T09:00:00Z")
    assert code == 0 and answer["daily_rate_cents"] == 10_000
    assert answer["source"] == "initial"
    code, refused = run_cli_json(db, capsys, "asset", "rate", "GEN-1",
                                 "--daily-rate", "120.00", "--reason", "same",
                                 "--at", "2026-04-01T09:00:00Z")
    assert code == 1 and refused["error"] == "rate_unchanged"
    code, refused = run_cli_json(db, capsys, "asset", "rate-history", "NOPE-1")
    assert code == 1 and refused["error"] == "asset_not_found"
    code, refused = run_cli_json(db, capsys, "asset", "rate-at", "GEN-1",
                                 "--at", "2025-12-31T23:59:59Z")
    assert code == 1 and refused["error"] == "before_registration"
    code, refused = run_cli_json(db, capsys, "asset", "rate", "GEN-1",
                                 "--daily-rate", "-1.00", "--reason", "bad",
                                 "--at", "2026-04-01T09:00:00Z")
    assert code == 2
    # Drift: history exits 1, rate-at after the change flags unrecorded.
    opened = Store.open(db)
    with opened.transaction() as conn:
        conn.execute("UPDATE assets SET daily_rate_cents = 7777 WHERE code = 'GEN-1'")
    opened.close()
    code, history = run_cli_json(db, capsys, "asset", "rate-history", "GEN-1")
    assert code == 1 and history["consistent"] is False
    assert history["current_daily_rate_cents"] == 7777
    code, answer = run_cli_json(db, capsys, "asset", "rate-at", "GEN-1",
                                "--at", "2026-04-01T09:00:00Z")
    assert code == 0 and answer["source"] == "current_unrecorded"
    assert answer["daily_rate_cents"] == 7777
# fmt: on
