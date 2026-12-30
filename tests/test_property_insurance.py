"""Property laws for the insurance register (see test_insurance for examples)."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from cli_drivers import run_cli_json, seed_cli
from conftest import BrokenTz, OffsetlessTz, WideTz, audit_count, raises_code, seed_fleet
from kitward import insurance
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

UTC = timezone.utc
ACTOR = "tester"
EPOCH = datetime(2026, 1, 1, tzinfo=UTC)
ASSETS = ["GEN-1", "GEN-2", "DRILL-1", "SAW-1"]
NAMES = ("Generator 5kW", "Generator 9kW", "Rotary drill", "Cut-off saw")
DEPOTS = ("NORTH", "NORTH", "SOUTH", "SOUTH")
META = dict(zip(ASSETS, zip(NAMES, DEPOTS, strict=True), strict=True))


def fmt(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


KEYS = ("audit_id", "asset_code", "insurer", "policy_number", "premium_cents", "excess_cents")
FIELDS = ("insurer", "policy_number", "premium_cents", "starts_at", "ends_at", "excess_cents")


def projection(policies: list[dict[str, Any]], moment: datetime) -> list[dict[str, Any]]:
    """The model as ``list_policies`` should render it, in register order."""
    ordered = sorted(policies, key=lambda p: (p["asset_code"], p["starts"], p["audit_id"]))
    extra = ("asset_name", "depot_code", "asset_status", "starts_at")
    extra += ("ends_at", "recorded_by", "state")
    rows = []
    for p in ordered:
        state = (
            "upcoming" if moment < p["starts"] else ("active" if moment < p["ends"] else "expired")
        )
        values = (*META[p["asset_code"]], "available", fmt(p["starts"]))
        values += (fmt(p["ends"]), ACTOR, state)
        rows.append({key: p[key] for key in KEYS} | dict(zip(extra, values, strict=True)))
    return rows


def entry(
    result: dict[str, Any], asset: str, fields: dict[str, Any], starts: datetime, ends: datetime
) -> dict[str, Any]:
    values = (result["audit_id"], asset, fields["insurer"].strip())
    values += tuple(fields[k] for k in ("policy_number", "premium_cents", "excess_cents"))
    return dict(zip((*KEYS, "starts", "ends"), (*values, starts, ends), strict=True))


def listed(store: Store, moment: datetime, asset: str | None = None) -> list[dict[str, Any]]:
    result = insurance.list_policies(store, asset, as_of=moment)
    assert result["as_of"] == fmt(moment)
    return [{k: v for k, v in p.items() if k != "recorded_at"} for p in result["policies"]]


@pytest.fixture()
def fleet(store: Store) -> Store:
    seed_fleet(store)
    return store


def test_seeded_recording_walk(fleet: Store) -> None:
    rng = random.Random(20261226)
    base = audit_count(fleet)
    model: list[dict[str, Any]] = []
    counters = {"recorded": 0, "overlap": 0}
    fault_fields = ("actor", "insurer", "policy_number", "premium_cents")
    fault_fields += ("excess_cents", "starts_at", "ends_at", "asset")
    for step in range(260):
        asset = rng.choice(ASSETS)
        starts = EPOCH + timedelta(days=rng.randint(-365, 1095), seconds=rng.choice([0, 3600]))
        ends = starts + timedelta(days=rng.randint(1, 120))
        values = (
            rng.choice(["Acme Mutual", "  Harbour & Co  "]),
            f"POL-{step}",
            rng.choice([0, 1, 125000, 10**14]),
        )
        values += (starts, ends, rng.choice([0, 50000]))
        kwargs: dict[str, Any] = dict(zip(FIELDS, values, strict=True))
        actor, code = ACTOR, asset
        fault = rng.choice([None, None, None, *fault_fields]) if step else None
        faults = {
            "actor": ("blank", None),
            "insurer": ("blank", ""),
            "policy_number": ("too_long", "x" * 101),
            "premium_cents": ("bad_money", rng.choice([-1, True, 10**14 + 1])),
            "excess_cents": ("bad_money", 12.5),
            "starts_at": (
                "bad_time",
                rng.choice([starts.replace(tzinfo=None), fmt(starts).replace("Z", ".500Z")]),
            ),
            "ends_at": ("bad_window", starts),
            "asset": ("asset_not_found", None),
        }
        if fault == "actor":
            actor = "   "
        elif fault == "asset":
            code = "NOPE-1"
        elif fault is not None:
            kwargs[fault] = faults[fault][1]
        overlaps = any(
            p["asset_code"] == asset and starts < p["ends"] and p["starts"] < ends for p in model
        )
        if fault is not None:
            counters[fault] = counters.get(fault, 0) + 1
            error = NotFoundError if fault == "asset" else ValidationError
            with raises_code(error, faults[fault][0]):
                insurance.record_policy(fleet, actor, code, **kwargs)
        elif overlaps:
            counters["overlap"] += 1
            with raises_code(ConflictError, "insurance_overlap"):
                insurance.record_policy(fleet, actor, code, **kwargs)
        else:
            result = insurance.record_policy(fleet, actor, code, **kwargs)
            counters["recorded"] += 1
            model.append(entry(result, asset, kwargs, starts, ends))
            assert result["insurer"] == kwargs["insurer"].strip()
            assert (result["starts_at"], result["ends_at"]) == (fmt(starts), fmt(ends))
        assert audit_count(fleet) == base + counters["recorded"]
        if step % 20 == 0 or step == 259:
            moment = EPOCH + timedelta(days=365)
            assert listed(fleet, moment) == projection(model, moment)
            for one in ASSETS:
                mine = [p for p in model if p["asset_code"] == one]
                assert listed(fleet, moment, one) == projection(mine, moment)
    assert counters["recorded"] >= 30
    assert counters["overlap"] >= 10
    for fault in fault_fields:
        assert counters[fault] >= 2, counters


def seed_model(store: Store) -> list[dict[str, Any]]:
    """Touching windows, gaps, and shared end instants across the fleet."""
    span_assets = ("GEN-1", "GEN-1", "GEN-1", "GEN-2", "GEN-2", "DRILL-1", "DRILL-1", "SAW-1")
    span_days = (
        (-400, -40),
        (-40, 30),
        (90, 455),
        (-10, 30),
        (30, 31),
        (-400, -399),
        (0, 30),
        (400, 401),
    )
    model = []
    for index, (asset, (start_day, end_day)) in enumerate(zip(span_assets, span_days, strict=True)):
        starts, ends = EPOCH + timedelta(days=start_day), EPOCH + timedelta(days=end_day)
        values = ("Acme Mutual", f"POL-{index}", 1000 * index, starts, ends, 500)
        fields = dict(zip(FIELDS, values, strict=True))
        result = insurance.record_policy(store, ACTOR, asset, **fields)
        model.append(entry(result, asset, fields, starts, ends))
    return model


def test_coverage_listing_and_expiry_model(fleet: Store) -> None:
    model = seed_model(fleet)
    before = audit_count(fleet)
    instants = {EPOCH + timedelta(days=d) for d in (-401, -40, 0, 30, 31, 90, 455)}
    for policy in model:
        for edge in (policy["starts"], policy["ends"]):
            instants.update({edge - timedelta(seconds=1), edge, edge + timedelta(seconds=1)})
    rng = random.Random(7)
    instants.update(EPOCH + timedelta(days=rng.randint(-450, 500)) for _ in range(40))
    for moment in sorted(instants):
        assert listed(fleet, moment) == projection(model, moment)
        for asset in ASSETS:
            mine = sorted((p for p in model if p["asset_code"] == asset), key=lambda p: p["starts"])
            covering = next((p for p in mine if p["starts"] <= moment < p["ends"]), None)
            upcoming = next((p for p in mine if p["starts"] > moment), None)
            result = insurance.coverage_check(fleet, asset, moment)
            assert result["covered"] is (covering is not None)
            assert result["at"] == fmt(moment)
            assert result["next_policy_starts_at"] == (
                fmt(upcoming["starts"]) if upcoming else None
            )
            if covering is None:
                assert result["policy"] is None
            else:
                assert result["policy"]["policy_number"] == covering["policy_number"]
                assert result["policy"]["state"] == "active"
        for within in (0, 1, 30, 31, 365, 3650):
            horizon = moment + timedelta(days=within)
            due = [p for p in model if p["starts"] <= moment < p["ends"] <= horizon]
            due.sort(key=lambda p: (p["ends"], p["asset_code"]))
            result = insurance.expiring_policies(fleet, moment, within)
            assert result["within_days"] == within
            assert result["unreadable_records"] == 0
            seen = [
                (
                    p["asset_code"],
                    p["policy_number"],
                    p["days_remaining"],
                    p["seconds_remaining"],
                    p["state"],
                )
                for p in result["policies"]
            ]
            expected = [
                (
                    p["asset_code"],
                    p["policy_number"],
                    (p["ends"] - moment).days,
                    int((p["ends"] - moment).total_seconds()),
                    "active",
                )
                for p in due
            ]
            assert seen == expected, (moment, within)
    assert audit_count(fleet) == before  # every read above wrote nothing


def record(store: Store, asset: str = "GEN-1", **overrides: Any) -> dict[str, Any]:
    defaults = ("Acme Mutual", "POL-1", 100, EPOCH, EPOCH + timedelta(days=365), 0)
    kwargs: dict[str, Any] = dict(zip(FIELDS, defaults, strict=True))
    kwargs.update(overrides)
    actor = kwargs.pop("actor", ACTOR)
    return insurance.record_policy(store, actor, asset, **kwargs)


def test_validation_precedence_and_boundaries(fleet: Store) -> None:
    before = audit_count(fleet)
    stacked: list[tuple[dict[str, Any], str, type[Exception], str]] = [
        ({"actor": " ", "insurer": ""}, "NOPE-1", ValidationError, "blank"),
        ({"insurer": "x" * 201, "premium_cents": -1}, "NOPE-1", ValidationError, "too_long"),
        ({"policy_number": " ", "premium_cents": -1}, "NOPE-1", ValidationError, "blank"),
        ({"premium_cents": -1, "excess_cents": -1}, "NOPE-1", ValidationError, "bad_money"),
        ({"excess_cents": True, "starts_at": "junk"}, "NOPE-1", ValidationError, "bad_money"),
        ({"starts_at": "junk", "ends_at": "junk"}, "NOPE-1", ValidationError, "bad_time"),
        ({"ends_at": EPOCH}, "NOPE-1", ValidationError, "bad_window"),
        ({}, "NOPE-1", NotFoundError, "asset_not_found"),
        ({}, "bad code!", ValidationError, "bad_code"),
        ({}, "  ", ValidationError, "blank"),
        ({}, None, ValidationError, "blank"),  # type: ignore[dict-item]
    ]
    for overrides, asset, error, code in stacked:
        with raises_code(error, code):
            record(fleet, asset, **overrides)  # type: ignore[arg-type]
    bad_moments: list[Any] = [
        EPOCH.replace(tzinfo=tz) for tz in (None, OffsetlessTz(), BrokenTz(), WideTz())
    ]
    bad_moments += [
        EPOCH.replace(microsecond=1),
        "2026-01-01T00:00:00.500Z",
        "2026-01-01",
        20260101,
        "",
        0,
        datetime(9999, 12, 31, 23, tzinfo=timezone(timedelta(hours=-5))),
        "9999-12-31T23:00:00-05:00",
    ]
    for bad in bad_moments:
        with raises_code(ValidationError, "bad_time"):
            record(fleet, starts_at=bad)
        with raises_code(ValidationError, "bad_time"):
            insurance.list_policies(fleet, "NOPE-1", as_of=bad)  # moment judged first
        with raises_code(ValidationError, "bad_time"):
            insurance.coverage_check(fleet, "NOPE-1", bad)
        with raises_code(ValidationError, "bad_time"):
            insurance.expiring_policies(fleet, bad, -1)  # moment before horizon
    for bad_days in (-1, 3651, True, 1.5, "30", None, 10**5000):
        with raises_code(ValidationError, "bad_int") as caught:
            insurance.expiring_policies(fleet, EPOCH, bad_days)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    # A horizon past the last representable instant refuses typed, never
    # a raw OverflowError; a zero horizon there still answers.
    last_day = datetime(9999, 12, 31, tzinfo=UTC)
    with raises_code(ValidationError, "bad_time"):
        insurance.expiring_policies(fleet, last_day, 1)
    assert insurance.expiring_policies(fleet, last_day, 0)["policies"] == []
    # Huge refused values are described, never rendered whole.
    for huge in ("x" * 5000, ["x" * 5000]):
        with raises_code(ValidationError, "bad_int") as caught:
            insurance.expiring_policies(fleet, EPOCH, huge)  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    with raises_code(ValidationError, "bad_code") as caught:
        record(fleet, " " * 5000 + "bad!")
    assert len(str(caught.value)) < 300
    assert audit_count(fleet) == before
    # Exact boundaries admitted: field caps, storable cents, one-second
    # window, offset text normalised, padded code and text stripped.
    result = record(
        fleet,
        " GEN-1 ",
        actor="a" * 120,
        insurer="i" * 200,
        policy_number="p" * 100,
        premium_cents=10**14,
        excess_cents=10**14,
        starts_at="2026-01-01T02:00:00+02:00",
        ends_at="2026-01-01T00:00:01Z",
    )
    assert result["starts_at"] == "2026-01-01T00:00:00Z"
    assert result["ends_at"] == "2026-01-01T00:00:01Z"
    assert insurance.expiring_policies(fleet, EPOCH, 3650)["within_days"] == 3650
    assert insurance.expiring_policies(fleet, EPOCH, 0)["policies"] == []
    # Retired and lost assets may still be recorded: the register states
    # what was bought, it does not judge whether it should have been.
    for asset, status in (("GEN-2", "retired"), ("SAW-1", "lost")):
        with fleet.transaction() as conn:
            conn.execute("UPDATE assets SET status = ? WHERE code = ?", (status, asset))
        assert record(fleet, asset, policy_number=f"POL-{status}")["asset_status"] == status


def marker(store: Store, asset_id: int, detail: Any, **row: Any) -> None:
    text = detail if isinstance(detail, (str, bytes)) else json.dumps(detail)
    params = (
        row.get("actor", ACTOR),
        row.get("action", insurance.POLICY_ACTION),
        row.get("entity", "asset"),
        asset_id,
        text,
    )
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, "
            "created_at) VALUES (?, ?, ?, ?, ?, '2026-01-02T00:00:00Z')",
            params,
        )


def good_detail(**overrides: Any) -> dict[str, Any]:
    defaults = ("Acme Mutual", "POL-HAND", 700, "2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z", 70)
    detail = dict(zip(FIELDS, defaults, strict=True))
    detail.update(overrides)
    return detail


def test_corrupt_marker_matrix(fleet: Store) -> None:
    record(fleet)  # GEN-1 readable policy under the corrupt neighbours
    corrupt_fields = {
        "insurer": ["  ", "i" * 201, None],
        "policy_number": ["p" * 101],
        "premium_cents": [True, 1.0, -1, 10**14 + 1, "700"],
        "excess_cents": [None],
        "starts_at": ["2026-01-01T00:00:00.500Z", "2026-01-01", 20260101],
        "ends_at": ["2026-01-01T00:00:00Z", "2025-01-01T00:00:00Z"],
    }
    variants: list[Any] = [
        "not json",
        '["a", "list"]',
        '"text"',
        "42",
        b"\xff\xfe blob",
        {k: v for k, v in good_detail().items() if k != "insurer"},
    ]
    variants += [
        good_detail(**{field: value})
        for field, values in corrupt_fields.items()
        for value in values
    ]
    for index, detail in enumerate(variants):
        marker(fleet, 1 if index % 2 == 0 else 2, detail)  # GEN-1 and GEN-2
    marker(fleet, 999, "not json")  # orphan: no asset to join, invisible
    marker(fleet, 4, "not json", entity="customer")  # wrong entity: invisible
    marker(fleet, 4, "not json", action="insurance.other")  # wrong action: invisible
    # A readable hand marker: padded text stripped, offset normalised.
    marker(
        fleet,
        3,
        good_detail(insurer="  Harbour & Co ", starts_at="2026-01-01T02:00:00+02:00"),
    )
    result = insurance.list_policies(fleet, as_of=EPOCH + timedelta(days=30))
    assert result["unreadable_records"] == len(variants)
    seen = [(p["asset_code"], p["policy_number"], p["insurer"]) for p in result["policies"]]
    assert seen == [("DRILL-1", "POL-HAND", "Harbour & Co"), ("GEN-1", "POL-1", "Acme Mutual")]
    hand = result["policies"][0]
    assert (hand["starts_at"], hand["premium_cents"], hand["state"]) == (
        "2026-01-01T00:00:00Z",
        700,
        "active",
    )
    only_gen2 = insurance.list_policies(fleet, "GEN-2", as_of=EPOCH)
    assert only_gen2["policies"] == []
    assert only_gen2["unreadable_records"] == len(variants) // 2
    expiring = insurance.expiring_policies(fleet, EPOCH + timedelta(days=364), 2)
    assert expiring["unreadable_records"] == len(variants)
    assert [p["asset_code"] for p in expiring["policies"]] == ["DRILL-1", "GEN-1"]
    # Corrupt cover refuses recording and coverage for that asset —
    # judged before overlap — while clean assets answer normally.
    for asset in ("GEN-1", "GEN-2"):
        with raises_code(StateError, "insurance_record_corrupt"):
            record(fleet, asset, policy_number="POL-NEW")
        with raises_code(StateError, "insurance_record_corrupt"):
            insurance.coverage_check(fleet, asset, EPOCH)
    assert insurance.coverage_check(fleet, "DRILL-1", EPOCH)["covered"] is True
    assert insurance.coverage_check(fleet, "SAW-1", EPOCH)["covered"] is False
    assert record(fleet, "SAW-1", policy_number="POL-SAW")["asset_code"] == "SAW-1"


def test_current_register_attribution(fleet: Store) -> None:
    record(fleet)
    record(fleet, "DRILL-1", policy_number="POL-DRILL")
    with fleet.transaction() as conn:
        conn.execute("UPDATE depots SET name = 'Northern', code = 'NORTH-2' WHERE id = 1")
        conn.execute(
            "UPDATE assets SET name = 'Generator 5kW (rebuilt)', depot_id = 2, "
            "status = 'retired' WHERE code = 'GEN-1'"
        )
        conn.execute("UPDATE assets SET code = 'DRILL-9' WHERE code = 'DRILL-1'")
    moment = EPOCH + timedelta(days=30)
    listed_now = insurance.list_policies(fleet, as_of=moment)["policies"]
    assert [
        (p["asset_code"], p["asset_name"], p["depot_code"], p["asset_status"]) for p in listed_now
    ] == [
        ("DRILL-9", "Rotary drill", "SOUTH", "available"),
        ("GEN-1", "Generator 5kW (rebuilt)", "SOUTH", "retired"),
    ]
    coverage = insurance.coverage_check(fleet, " GEN-1 ", moment)
    assert coverage["depot_code"] == "SOUTH" and coverage["covered"] is True
    with raises_code(NotFoundError, "asset_not_found"):
        insurance.coverage_check(fleet, "DRILL-1", moment)
    assert insurance.coverage_check(fleet, "DRILL-9", moment)["covered"] is True
    expiring = insurance.expiring_policies(fleet, EPOCH + timedelta(days=364), 1)
    assert [p["asset_code"] for p in expiring["policies"]] == ["DRILL-9", "GEN-1"]
    # A vanished asset's markers join to nothing and vanish with it.
    with fleet.transaction() as conn:
        conn.execute("DELETE FROM assets WHERE code = 'GEN-1'")
    after = insurance.list_policies(fleet, as_of=moment)
    assert [p["asset_code"] for p in after["policies"]] == ["DRILL-9"]
    assert after["unreadable_records"] == 0


def test_cli_insurance_law(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    options = [
        ("--insurer", "Acme"),
        ("--policy-number", "POL-CLI"),
        ("--premium", "1250.00"),
        ("--from", "2026-01-01T00:00:00Z"),
        ("--to", "2027-01-01T00:00:00Z"),
        ("--excess", "500.00"),
    ]
    record_args = ["insurance", "record", "DRILL-1"]
    record_args += [part for pair in options for part in pair]

    def run(*args: str) -> tuple[int, Any]:
        return run_cli_json(db, capsys, *args)

    status, document = run(*record_args)
    assert status == 0
    assert (document["asset_code"], document["depot_code"]) == ("DRILL-1", "MAIN")
    assert (document["premium_cents"], document["excess_cents"]) == (125000, 50000)
    status, document = run(
        "insurance", "list", "--asset", "DRILL-1", "--as-of", "2026-06-01T00:00:00Z"
    )
    assert status == 0 and document["unreadable_records"] == 0
    assert [(p["policy_number"], p["state"]) for p in document["policies"]] == [
        ("POL-CLI", "active")
    ]
    status, document = run("insurance", "coverage", "DRILL-1", "--at", "2026-06-01T00:00:00Z")
    assert status == 0 and document["covered"] is True
    assert document["next_policy_starts_at"] is None
    status, document = run("insurance", "coverage", "DRILL-1", "--at", "2027-01-01T00:00:00Z")
    assert status == 1 and document["covered"] is False  # end instant: not covered
    status, document = run(
        "insurance", "expiring", "--as-of", "2026-12-01T00:00:00Z", "--within-days", "31"
    )
    assert status == 1  # work waiting: a policy ends inside the horizon
    assert [(p["asset_code"], p["days_remaining"]) for p in document["policies"]] == [
        ("DRILL-1", 31)
    ]
    status, document = run(
        "insurance", "expiring", "--as-of", "2026-12-01T00:00:00Z", "--within-days", "30"
    )
    assert status == 0 and document["policies"] == []
    cases = [
        (record_args, 1, "insurance_overlap"),
        (("insurance", "coverage", "NOPE-1"), 1, "asset_not_found"),
        (("insurance", "list", "--asset", "NOPE-1"), 1, "asset_not_found"),
        (("insurance", "expiring", "--within-days", "-1"), 2, "bad_int"),
        (("insurance", "expiring", "--within-days", "3651"), 2, "bad_int"),
    ]
    for args, expected_status, code in cases:
        status, document = run(*args)
        assert (status, document["error"]) == (expected_status, code), args
