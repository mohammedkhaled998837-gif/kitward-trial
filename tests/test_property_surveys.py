"""Property laws for post-rental surveys (see test_customer_surveys for examples)."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from conftest import insert_asset, insert_depot, raises_code, run_cli_json, seed_fleet
from kitward import customer_surveys as cs
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

VE, NE, SE, CE = ValidationError, NotFoundError, StateError, ConflictError

UTC, BASE = timezone.utc, datetime(2026, 2, 4, 9, 0, tzinfo=timezone.utc)
DEPOTS = [(code, f"{code.title()} depot") for code in ("NORTH", "SOUTH", "EAST", "WEST")]
CATEGORIES = [("POWER", "Power tools"), ("TOOLS", "Tools"), ("EMPTYCAT", "Emptycat")]
CUSTOMERS = [("CUST-1", "Alpha Builders", ""), ("CUST-2", "Beta Sites", "")]
CUSTOMERS += [("C-3", "=Formula Co", "call\nme"), ("CUST-BAD", "Blocked Co", "")]
# Asset id -> (code, depot, category); WEST and EMPTYCAT stay silent.
CODES = ("GEN-1", "GEN-2", "DRILL-1", "SAW-1", "MIX-1", "PUMP-1", "LIFT-1", "COMP-1")
DEPOT_OF = ("NORTH", "NORTH", "SOUTH", "SOUTH", "EAST", "EAST", "NORTH", "SOUTH")
CAT_OF = ("POWER", "POWER", "POWER", "POWER", "TOOLS", "POWER", "TOOLS", "TOOLS")
META = dict(enumerate(zip(CODES, DEPOT_OF, CAT_OF, strict=True), start=1))


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_world(store: Store) -> dict[str, Any]:
    seed_fleet(store)
    east = insert_depot(store, "EAST", name="East depot")
    insert_depot(store, "WEST", name="West depot")
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO categories(id, code, name, created_at) VALUES "
            "(2, 'TOOLS', 'Tools', '2026-01-01T00:00:00Z'), "
            "(3, 'EMPTYCAT', 'Emptycat', '2026-01-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO customers(id, code, name, contact, created_at) VALUES "
            "(4, 'C-3', '=Formula Co', 'call\nme', '2026-01-01T00:00:00Z')"
        )
    for code, depot, category in zip(
        ["MIX-1", "PUMP-1", "LIFT-1", "COMP-1"], [east, east, 1, 2], [2, 1, 2, 2], strict=True
    ):
        insert_asset(store, code, depot, category)
    return dict(assets=list(META), customers=[1, 2, 4, 3])


def make_rental(s: Store, cust: int, assets: list[int], returned: datetime | None) -> int:
    cursor = s.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
        "VALUES (?, '2026-01-02T09:00:00Z', '2026-01-04T09:00:00Z', 'fulfilled', "
        "'2026-01-02T09:00:00Z')",
        (cust,),
    )
    reservation_id = int(cursor.lastrowid or 0)
    s.connection.executemany(
        "INSERT INTO reservation_lines(reservation_id, asset_id, "
        "daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 0)",
        [(reservation_id, asset_id) for asset_id in assets],
    )
    cursor = s.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
        "created_at) VALUES (?, '2026-01-02T09:00:00Z', '2026-01-04T09:00:00Z', ?, ?, "
        "'2026-01-02T09:00:00Z')",
        (reservation_id, stamp(returned) if returned else None, "returned" if returned else "out"),
    )
    return int(cursor.lastrowid or 0)


def snapshot(store: Store) -> tuple[Any, ...]:
    query = "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
    tables = [row["name"] for row in store.fetch_all(query)]
    return tuple(
        (t, tuple(tuple(r.values()) for r in store.fetch_all(f"SELECT * FROM {t}")))  # noqa: S608
        for t in tables
    )


def figures(scores: list[int]) -> dict[str, Any]:
    total, count = sum(scores), len(scores)
    # Exact half-up average to two places, never a fabricated zero.
    average = ((200 * total + count) // (2 * count)) / 100 if count else None
    keys = ("count", "score_sum", "average_score", "low_score_count", "distribution")
    values = (count, total, average, sum(1 for s in scores if s <= 2))
    values += ({str(s): scores.count(s) for s in range(1, 6)},)
    return dict(zip(keys, values, strict=True))


def expected_survey(
    sid: int, rental: Any, who: str, score: int, text: str, when: datetime
) -> dict[str, Any]:
    code, name, contact = CUSTOMERS[rental["customer"]]
    meta = [META[asset_id] for asset_id in rental["assets"]]
    keys = ("id", "rental_id", "customer_code", "customer_name", "customer_contact")
    keys += ("score", "comment", "recorded_at", "recorded_by", "rental_status")
    keys += ("returned_at", "asset_codes", "depot_codes", "category_codes")
    values = (sid, rental["id"], code, name, contact, score, text, stamp(when), who)
    values += ("returned", stamp(rental["returned_at"]), sorted({m[0] for m in meta}))
    values += (sorted({m[1] for m in meta}), sorted({m[2] for m in meta}))
    return dict(zip(keys, values, strict=True))


def test_seeded_recording_walk(store: Store) -> None:
    world, rng, rentals = build_world(store), random.Random(20260205), []
    for _ in range(48):
        returned = (
            None
            if rng.random() < 0.15
            else BASE + timedelta(days=rng.randrange(20), seconds=rng.randrange(3600))
        )
        rental = dict(
            zip(
                ("customer", "returned_at", "assets"),
                (rng.randrange(4), returned, rng.sample(world["assets"], rng.randrange(4))),
                strict=True,
            )
        )
        rental["id"] = make_rental(
            store, world["customers"][rental["customer"]], rental["assets"], returned
        )
        rentals.append(rental)
    model: list[dict[str, Any]] = []
    surveyed: set[int] = set()
    outcomes: dict[str, int] = {}
    faults = ["clean"] * 6 + ["actor", "rental_id", "score", "comment", "moment", "unknown"]
    for _ in range(240):
        rental = rng.choice(rentals)
        actor: Any = rng.choice(["tester", " sam ", "ops-lead"])
        score: Any = rng.randrange(1, 6)
        comment: Any = rng.choice(
            ["", "  Great kit  ", "late\nagain", "=SUM(A1)", "é" * 40, "x" * 1000]
        )
        rental_id: Any = rental["id"]
        returned = rental["returned_at"] or BASE
        moment = returned + timedelta(days=rng.randrange(10), seconds=rng.choice([0, 1, 59]))
        bad_at = (moment.replace(tzinfo=None), moment.replace(microsecond=500000), "garbage", 5)
        at: Any = rng.choice(
            [moment, stamp(moment), moment.astimezone(timezone(timedelta(hours=2)))]
        )
        fault = rng.choice(faults)  # one injected fault at most per operation
        if fault == "actor":
            actor = rng.choice(["", "  ", "x" * 121, 5])
        elif fault == "rental_id":
            rental_id = rng.choice([0, -3, True, "3", 2**63, 10**5000])
        elif fault == "score":
            score = rng.choice([0, 6, True, 4.5, "5", None])
        elif fault == "comment":
            comment = rng.choice(["x" * 1001, 5, b"bytes"])
        elif fault == "moment":
            at = rng.choice([*bad_at, returned - timedelta(seconds=1)])
            if isinstance(at, datetime) and at.tzinfo is not None and not at.microsecond:
                moment = at  # the before-return fault names its own instant
        elif fault == "unknown":
            rental_id = 9999

        def bad_int(value: Any, low: int, high: int) -> bool:
            return isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high

        # Predict in the module's validation order; first matching check wins.
        checks = [
            (not isinstance(actor, str) or not actor.strip(), (VE, "blank")),
            (isinstance(actor, str) and len(actor.strip()) > 120, (VE, "too_long")),
            (bad_int(rental_id, 1, 2**63 - 1) or bad_int(score, 1, 5), (VE, "bad_int")),
            (not isinstance(comment, str), (VE, "bad_text")),
            (isinstance(comment, str) and len(comment.strip()) > 1000, (VE, "too_long")),
            (at in bad_at, (VE, "bad_time")),
            (rental_id == 9999, (NE, "rental_not_found")),
            (rental["returned_at"] is None, (SE, "rental_not_returned")),
            (
                rental["returned_at"] is not None and moment < rental["returned_at"],
                (VE, "bad_time"),
            ),
            (rental["id"] in surveyed, (CE, "duplicate_survey")),
        ]
        error = next((err for failed, err in checks if failed), None)
        if error is not None:
            outcomes[error[1]] = outcomes.get(error[1], 0) + 1
            with raises_code(*error):
                cs.record_survey(store, actor, rental_id, score, comment, at=at)
        else:
            outcomes["recorded"] = outcomes.get("recorded", 0) + 1
            survey = cs.record_survey(store, actor, rental_id, score, comment, at=at)
            expected = expected_survey(
                len(model) + 1, rental, actor.strip(), score, comment.strip(), moment
            )
            assert survey == expected
            model.append(expected)
            surveyed.add(rental["id"])
        assert cs.list_surveys(store) == dict(surveys=model, count=len(model), unreadable_records=0)
    needed = ("recorded", "duplicate_survey", "rental_not_returned", "rental_not_found")
    needed += ("bad_time", "bad_int", "blank")
    for outcome in needed:
        assert outcomes.get(outcome, 0) >= 2, outcomes
    assert len(model) >= 25


def surveyed_world(store: Store) -> list[dict[str, Any]]:
    """36 surveys recorded out of chronological order; model in id order."""
    world, rng, jobs = build_world(store), random.Random(777), []
    for index in range(36):
        rental = {
            "customer": rng.randrange(4),
            "returned_at": BASE + timedelta(days=index),
            "assets": rng.sample(world["assets"], rng.randrange(4)),
        }
        rental["id"] = make_rental(
            store, world["customers"][rental["customer"]], rental["assets"], rental["returned_at"]
        )
        moment = rental["returned_at"] + timedelta(
            days=rng.randrange(30), seconds=rng.randrange(86400)
        )
        jobs.append((rental, rng.randrange(1, 6), f"note {index}", moment))
    rng.shuffle(jobs)
    model = []
    for rental, score, comment, moment in jobs:
        survey = cs.record_survey(store, "tester", rental["id"], score, comment, at=moment)
        expected = expected_survey(len(model) + 1, rental, "tester", score, comment, moment)
        assert survey == expected
        model.append(expected)
    return model


def test_summary_list_and_followups_model(store: Store) -> None:
    model, rng = surveyed_world(store), random.Random(42)
    times = sorted(s["recorded_at"] for s in model)
    bounds: list[tuple[Any, Any]] = [
        (None, None),
        (times[0], None),
        (None, times[-1]),
        (times[5], times[5]),
        (times[10], times[20]),
    ]
    for _ in range(25):
        first, second = sorted(rng.sample(times, 2))
        bounds += [(first, second), (first, None), (None, second)]

    def group(
        rows: list[tuple[str, str]], key: str, chosen: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        return [
            {"code": code, "name": name, **figures([s["score"] for s in chosen if code in s[key]])}
            for code, name in sorted(rows)
        ]

    before = snapshot(store)
    for starts, ends in bounds:
        if starts is not None and ends is not None and ends <= starts:
            with raises_code(VE, "bad_window"):
                cs.survey_summary(store, starts_at=starts, ends_at=ends)
            continue
        chosen = [s for s in model if (starts or "") <= s["recorded_at"] < (ends or "9999")]
        expected = {
            "starts_at": starts,
            "ends_at": ends,
            **figures([s["score"] for s in chosen]),
            "by_depot": group(DEPOTS, "depot_codes", chosen),
            "by_category": group(CATEGORIES, "category_codes", chosen),
            "unreadable_records": 0,
        }
        assert cs.survey_summary(store, starts_at=starts, ends_at=ends) == expected
        # Group counts cover cross-group hires once per group touched.
        assert sum(row["count"] for row in expected["by_depot"]) == sum(
            len(s["depot_codes"]) for s in chosen
        )
    # Offset bounds name the same instants and echo back normalised.
    summary = cs.survey_summary(
        store,
        starts_at="2026-02-10T10:00:00+01:00",
        ends_at=datetime(2026, 3, 1, 9, 0, tzinfo=timezone(timedelta(hours=-1))),
    )
    assert (summary["starts_at"], summary["ends_at"]) == (
        "2026-02-10T09:00:00Z",
        "2026-03-01T10:00:00Z",
    )
    for code, *_ in CUSTOMERS:
        chosen = [s for s in model if s["customer_code"] == code]
        assert cs.list_surveys(store, customer_code=f"  {code}  ") == {
            "surveys": chosen,
            "count": len(chosen),
            "unreadable_records": 0,
        }
    for cap in range(1, 6):
        chosen = [s for s in model if s["score"] <= cap]
        assert cs.list_surveys(store, max_score=cap)["surveys"] == chosen
        combined = [s for s in chosen if s["customer_code"] == "CUST-2"]
        assert cs.list_surveys(store, customer_code="CUST-2", max_score=cap)["surveys"] == combined
        assert cs.low_score_followups(store, threshold=cap) == {
            "threshold": cap,
            "followups": chosen,
            "count": len(chosen),
            "unreadable_records": 0,
        }
    # Oldest first is recording (id) order, not recorded_at order.
    listed = cs.list_surveys(store)["surveys"]
    assert [s["id"] for s in listed] == sorted(s["id"] for s in listed)
    assert [s["recorded_at"] for s in listed] != sorted(s["recorded_at"] for s in listed)
    assert snapshot(store) == before


def test_validation_precedence_and_boundaries(store: Store) -> None:
    world = build_world(store)
    returned = make_rental(store, 1, [world["assets"][0]], BASE)
    still_out = make_rental(store, 1, [world["assets"][0]], None)
    fresh = make_rental(store, 1, [world["assets"][1]], BASE)
    cs.record_survey(store, "tester", returned, 3, at=BASE)
    before = snapshot(store)
    cases: list[tuple[tuple[Any, ...], dict[str, Any], type[Exception], str]] = [
        (("  ", 0, 9), {}, VE, "blank"),  # actor first
        (("x" * 121, 0, 9), {}, VE, "too_long"),
        (("tester", 0, 9), {}, VE, "bad_int"),  # rental before score
        (("tester", fresh, 9), dict(comment="x" * 1001), VE, "bad_int"),
        (("tester", fresh, 5), dict(comment=5, at="junk"), VE, "bad_text"),
        (("tester", fresh, 5), dict(comment="x" * 1001, at="junk"), VE, "too_long"),
        (("tester", 9999, 5), dict(at="junk"), VE, "bad_time"),
        (("tester", still_out, 5), dict(at=BASE), SE, "rental_not_returned"),
        (("tester", returned, 5), dict(at=BASE - timedelta(seconds=1)), VE, "bad_time"),
        (("tester", returned, 5), dict(at=BASE), CE, "duplicate_survey"),
        (("tester", 2**63 - 1, 5), dict(at=BASE), NE, "rental_not_found"),
    ]
    for args, kwargs, error, code in cases:
        with raises_code(error, code):
            cs.record_survey(store, *args, **kwargs)
    with raises_code(VE, "bad_int") as caught:
        cs.record_survey(store, "tester", 10**5000, 5, at=BASE)
    assert len(str(caught.value)) < 200  # absurd ids are never rendered
    # Filter validation order: customer shape, existence, then score cap.
    with raises_code(VE, "blank"):
        cs.list_surveys(store, customer_code=" ", max_score=9)
    with raises_code(VE, "bad_code"):
        cs.list_surveys(store, customer_code="NO PE", max_score=9)
    with raises_code(NE, "customer_not_found"):
        cs.list_surveys(store, customer_code="NOPE-1", max_score=9)
    for cap in (0, 6, True, 10**5000):
        with raises_code(VE, "bad_int"):
            cs.list_surveys(store, max_score=cap)
        with raises_code(VE, "bad_int"):
            cs.low_score_followups(store, threshold=cap)
    with raises_code(VE, "bad_time"):
        cs.survey_summary(store, starts_at="junk", ends_at="also junk")
    with raises_code(VE, "bad_window"):
        cs.survey_summary(store, starts_at=stamp(BASE), ends_at=stamp(BASE))
    assert snapshot(store) == before
    # Boundaries admitted exactly: 120-char actor, 1000-char comment, at return.
    survey = cs.record_survey(store, "a" * 120, fresh, 1, " " + "x" * 1000 + " ", at=BASE)
    assert survey["recorded_by"] == "a" * 120 and len(survey["comment"]) == 1000


def test_corrupt_marker_matrix(store: Store) -> None:
    world = build_world(store)
    good = dict(score=4, comment="ok", recorded_at="2026-02-05T10:00:00+01:00")
    overrides = [dict(score=v) for v in (True, 4.0, "4", 0, 6, None)]
    overrides += [dict(comment=v) for v in (5, None)]
    overrides += [
        dict(recorded_at=v) for v in (5, None, "garbage", "2026-02-05T09:00:00", "2026-02-05")
    ]
    details: list[Any] = ["not json", "[]", '"text"', "5", "null", "{}"]
    details += [{**good, **override} for override in overrides]
    details += [{k: v for k, v in good.items() if k != key} for key in good]
    rentals = []
    insert_marker = (
        "INSERT INTO audit_log(actor, action, entity, entity_id, detail, "
        "created_at) VALUES ('hand', ?, ?, ?, ?, '2026-02-05T09:00:00Z')"
    )
    with store.transaction() as conn:
        for detail in details:
            rental_id = make_rental(store, 1, [world["assets"][0]], BASE)
            rentals.append(rental_id)
            conn.execute(
                insert_marker,
                (
                    cs.RECORDED_ACTION,
                    "rental",
                    rental_id,
                    detail if isinstance(detail, str) else json.dumps(detail),
                ),
            )
        for entity_id in (9999, None, "abc", 1.5):  # orphans are unreadable too
            conn.execute(insert_marker, (cs.RECORDED_ACTION, "rental", entity_id, json.dumps(good)))
    unreadable = len(details) + 4
    summary = cs.survey_summary(store)
    assert (summary["count"], summary["average_score"]) == (0, None)
    assert summary["unreadable_records"] == unreadable
    assert cs.list_surveys(store)["unreadable_records"] == unreadable
    assert cs.low_score_followups(store)["unreadable_records"] == unreadable
    # Unreadable markers are not window-filtered away.
    windowed = cs.survey_summary(
        store, starts_at="2030-01-01T00:00:00Z", ends_at="2030-02-01T00:00:00Z"
    )
    assert windowed["count"] == 0 and windowed["unreadable_records"] == unreadable
    before = snapshot(store)
    for rental_id in rentals:  # a corrupt marker blocks recording, writing nothing
        with raises_code(SE, "survey_corrupt"):
            cs.record_survey(store, "tester", rental_id, 5, at=BASE)
    assert snapshot(store) == before
    # Wrong entity/action markers are not surveys and do not block.
    other = make_rental(store, 1, [world["assets"][0]], BASE)
    with store.transaction() as conn:
        for entity, action in (("asset", cs.RECORDED_ACTION), ("rental", "rental.returned")):
            conn.execute(insert_marker, (action, entity, other, json.dumps(good)))
    assert cs.record_survey(store, "tester", other, 2, at=BASE)["score"] == 2
    # A readable hand-written marker lists exactly (offset normalised) and
    # takes duplicate precedence over a corrupt marker beside it.
    hand = make_rental(store, 2, [world["assets"][2]], BASE)
    with store.transaction() as conn:
        for detail in (json.dumps(good), "not json"):
            conn.execute(insert_marker, (cs.RECORDED_ACTION, "rental", hand, detail))
    listed = [s for s in cs.list_surveys(store)["surveys"] if s["rental_id"] == hand]
    assert len(listed) == 1 and listed[0]["recorded_at"] == "2026-02-05T09:00:00Z"
    assert listed[0]["recorded_by"] == "hand" and listed[0]["depot_codes"] == ["SOUTH"]
    with raises_code(CE, "duplicate_survey"):
        cs.record_survey(store, "tester", hand, 5, at=BASE)


def test_current_register_attribution(store: Store) -> None:
    world = build_world(store)
    rental_id = make_rental(store, 1, [world["assets"][0]], BASE)  # GEN-1 NORTH/POWER
    lineless = make_rental(store, 3, [], BASE)  # blocked customer, no lines
    cs.record_survey(store, "tester", rental_id, 2, "meh", at=BASE)
    blocked = cs.record_survey(store, "tester", lineless, 1, at=BASE)
    assert blocked["asset_codes"] == blocked["depot_codes"] == []
    summary = cs.survey_summary(store)
    assert summary["count"] == 2  # headline counts the line-less hire once
    assert sum(row["count"] for row in summary["by_depot"]) == 1
    with store.transaction() as conn:
        for statement, params in (
            ("UPDATE assets SET depot_id=2, category_id=2, status='retired' WHERE id=1", ()),
            ("UPDATE depots SET name='South renamed', active=0 WHERE id=2", ()),
            ("UPDATE customers SET name='Alpha renamed', contact='new@example' WHERE id=1", ()),
            ("UPDATE rentals SET status='out', returned_at=NULL WHERE id=?", (rental_id,)),
        ):
            conn.execute(statement, params)
    insert_depot(store, "NEWDEPOT")
    listed = cs.list_surveys(store)["surveys"][0]
    assert listed["depot_codes"] == ["SOUTH"] and listed["category_codes"] == ["TOOLS"]
    assert listed["customer_name"] == "Alpha renamed"
    assert listed["customer_contact"] == "new@example"
    assert listed["rental_status"] == "out" and listed["returned_at"] is None
    summary = cs.survey_summary(store)
    by_depot = {row["code"]: row for row in summary["by_depot"]}
    assert by_depot["SOUTH"]["count"] == 1 and by_depot["SOUTH"]["name"] == "South renamed"
    assert by_depot["NORTH"]["count"] == 0 and by_depot["NEWDEPOT"]["average_score"] is None
    by_category = {row["code"]: row for row in summary["by_category"]}
    assert by_category["TOOLS"]["count"] == 1 and by_category["EMPTYCAT"]["count"] == 0
    assert cs.low_score_followups(store)["followups"][0]["customer_contact"] == "new@example"


def test_cli_survey_law(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    with Store.open(tmp_path / "kitward.db") as store:
        world = build_world(store)
        returned = make_rental(store, 1, [world["assets"][0]], BASE)
        other = make_rental(store, 2, [world["assets"][2]], BASE)
        still_out = make_rental(store, 1, [world["assets"][1]], None)
    at = ("--at", "2026-02-05T09:00:00Z")

    def run(*args: str) -> tuple[int, dict[str, Any]]:
        return run_cli_json(db, capsys, "survey", *args)

    status, recorded = run("record", str(returned), "--score", "2", "--comment", " late ", *at)
    assert status == 0 and recorded["score"] == 2 and recorded["comment"] == "late"
    assert recorded["depot_codes"] == ["NORTH"] and recorded["recorded_by"] == "tester"
    assert run("record", str(other), "--score", "5", *at)[0] == 0
    status, listing = run("list", "--max-score", "2")
    assert status == 0 and listing["count"] == 1
    assert listing["surveys"][0]["rental_id"] == returned
    status, document = run("followups")
    assert status == 1 and document["count"] == 1  # work waiting is a negative answer
    status, document = run("followups", "--threshold", "1")
    assert status == 0 and document["count"] == 0
    for args, expected_status, code in [
        (("record", str(returned), "--score", "5", *at), 1, "duplicate_survey"),
        (("record", str(still_out), "--score", "5", *at), 1, "rental_not_returned"),
        (("record", "9999", "--score", "5", *at), 1, "rental_not_found"),
        (("record", str(other), "--score", "9", *at), 2, "bad_int"),
        (("list", "--customer", "NOPE-1"), 1, "customer_not_found"),
        (
            ("summary", "--from", "2026-03-01T00:00:00Z", "--to", "2026-02-01T00:00:00Z"),
            2,
            "bad_window",
        ),
    ]:
        status, document = run(*args)
        assert (status, document["error"]) == (expected_status, code), args
