"""Property laws for warranty claims (see test_warranty_claims for examples)."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from typing import Any

import pytest

import conftest
from conftest import audit_count, raises_code, run_cli_json, seed_fleet
from kitward import warranty_claims as wc
from kitward.asset_documents import register_document
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store
from kitward.warranty_claims import claim_summary, list_claims, open_claim, resolve_claim

VE, NE, SE, CE = ValidationError, NotFoundError, StateError, ConflictError
UTC, BASE = timezone.utc, datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc)
# fmt: off
META = {"GEN-1": ("Generator 5kW", "NORTH"), "GEN-2": ("Generator 9kW", "NORTH"),
        "DRILL-1": ("Rotary drill", "SOUTH"), "SAW-1": ("Cut-off saw", "SOUTH")}
EXPIRY: dict[str, datetime | None] = {"GEN-1": datetime(2027, 1, 1, tzinfo=UTC),
                                      "GEN-2": None, "DRILL-1": datetime(2026, 5, 1, tzinfo=UTC)}
# fmt: on
KEYS = ("id", "asset_code", "asset_name", "asset_status", "category_code", "depot_code")
KEYS += ("description", "claimed_cents", "status", "opened_by", "opened_at")
KEYS += ("warranty_document", "approved_cents", "resolution_note", "resolved_by", "resolved_at")


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# fmt: off
def register(store: Store, code: str, name: str, reference: str,
             expiry: datetime | None) -> dict[str, Any]:
    return register_document(store, "tester", code, "warranty", name, reference, expiry, as_of=BASE)


def world(store: Store) -> dict[str, dict[str, Any]]:
    """Seeded fleet; returns the warranty snapshot each asset claims under."""
    seed_fleet(store)
    snapshots = {}
    for code, expiry in EXPIRY.items():
        title, reference = f"{code} warranty", f"WAR-{code}"
        document = register(store, code, title, reference, expiry)
        snapshots[code] = {"id": document["id"], "title": title, "reference": reference,
                           "expires_at": stamp(expiry) if expiry else None}
    return snapshots


def claim_model(claim_id: int, code: str, description: str, claimed: int, actor: str,
                moment: datetime, snapshot: dict[str, Any]) -> dict[str, Any]:
    name, depot = META[code]
    values = (claim_id, code, name, "available", "POWER", depot, description, claimed)
    values += ("open", actor, stamp(moment), snapshot, None, None, None, None)
    return dict(zip(KEYS, values, strict=True))


def resolved_model(claim: dict[str, Any], status: str, approved: int, note: str,
                   moment: datetime = BASE) -> None:
    keys = ("status", "approved_cents", "resolution_note", "resolved_by", "resolved_at")
    claim.update(zip(keys, (status, approved, note, "adjuster", stamp(moment)), strict=True))


def summary_model(claims: list[dict[str, Any]], asset_code: str | None = None,
                  unreadable: int = 0) -> dict[str, Any]:
    scoped = [c for c in claims if asset_code is None or c["asset_code"] == asset_code]
    by_status = {}
    for status in wc.CLAIM_STATUSES:
        subset = [c for c in scoped if c["status"] == status]
        by_status[status] = {"count": len(subset),
                             "claimed_cents": sum(c["claimed_cents"] for c in subset),
                             "approved_cents": sum(c["approved_cents"] or 0 for c in subset)}
    return {"asset_code": asset_code, "claim_count": len(scoped),
            "claimed_cents": sum(c["claimed_cents"] for c in scoped),
            "approved_cents": sum(c["approved_cents"] or 0 for c in scoped),
            "open_claimed_cents": by_status["open"]["claimed_cents"], "by_status": by_status,
            "unreadable_records": unreadable}
# fmt: on


def listing_model(claims: list[dict[str, Any]], unreadable: int = 0) -> dict[str, Any]:
    return {"claims": claims, "count": len(claims), "unreadable_records": unreadable}


def test_seeded_claim_walk(store: Store) -> None:
    snapshots, rng = world(store), random.Random(20260601)
    model: list[dict[str, Any]] = []
    counters: dict[str, int] = {}
    expected_audit = audit_count(store)

    def refuse(error: type[Exception], code: str, call: Any) -> None:
        with raises_code(error, code):
            call()
        counters[code] = counters.get(code, 0) + 1

    # fmt: off
    for _ in range(240):
        if rng.random() < 0.55:
            code = rng.choice([*META, "GEN-1", "GEN-2", "NOPE-1"])
            description = rng.choice(["Alternator failure", "Starter motor", "Fuel pump"])
            claimed = rng.choice([1_000, 5_000])
            moment = BASE + timedelta(days=rng.randint(-70, 400), seconds=rng.randint(0, 86399))
            actor = rng.choice(["tester", " adjuster ", "sam"])
            args: list[Any] = [actor, code, description, claimed]
            at: Any = moment
            fault = rng.choice([None] * 6 + ["blank_actor", "blank_desc", "long_desc",
                                             "zero", "bool", "huge", "naive", "fractional"])
            # Fault name -> (args index or -1 for at, replacement, expected code).
            faults = {"blank_actor": (0, "  ", "blank"), "blank_desc": (2, " ", "blank"),
                      "long_desc": (2, "x" * 501, "too_long"), "zero": (3, 0, "bad_int"),
                      "bool": (3, True, "bad_int"), "huge": (3, 10**15, "bad_money"),
                      "naive": (-1, moment.replace(tzinfo=None), "bad_time"),
                      "fractional": (-1, moment.replace(microsecond=500), "bad_time")}
            fault_code = None
            if fault:
                index, value, fault_code = faults[fault]
                if index < 0:
                    at = value
                else:
                    args[index] = value
            call = partial(open_claim, store, *args, at=at)
            expiry = EXPIRY.get(code, BASE)
            covered = code in EXPIRY and (expiry is None or moment < expiry)
            wanted = (code, "open", description, claimed)
            duplicate = any((c["asset_code"], c["status"], c["description"],
                             c["claimed_cents"]) == wanted for c in model)
            checks = [(fault_code, (VE, fault_code)), (code not in META, (NE, "asset_not_found")),
                      (not covered, (SE, "no_current_warranty")),
                      (duplicate, (CE, "duplicate_warranty_claim"))]
            error = next((err for failed, err in checks if failed), None)
            if error is not None:
                refuse(error[0], error[1], call)
            else:
                claim = call()
                expected = claim_model(claim["id"], code, description, claimed, actor.strip(),
                                       moment, snapshots[code])
                assert claim == expected
                model.append(expected)
                expected_audit += 1
                counters["opened"] = counters.get("opened", 0) + 1
        else:
            target = rng.choice(model) if model and rng.random() < 0.85 else None
            rejected = rng.random() < 0.4
            approved: Any = None if rejected else rng.choice([0, 500, 5_000])
            if target and not rejected and rng.random() < 0.7:
                total = target["claimed_cents"]
                approved = rng.choice([0, total // 2, total, total + 1, total + 1])
            opened = (datetime.strptime(target["opened_at"], "%Y-%m-%dT%H:%M:%SZ")
                      .replace(tzinfo=UTC) if target else BASE)
            moment = opened + timedelta(days=rng.randint(-1, 30))
            args = ["adjuster", target["id"] if target else 999_999, approved]
            kwargs: dict[str, Any] = dict(rejected=rejected, at=moment,
                                          note=rng.choice(["", " covered ", "wear and tear"]))
            fault = rng.choice([None] * 6 + ["both", "neither", "negative", "huge",
                                             "bad_note", "naive"])
            faults = {"both": (dict(approved=1, rejected=True), "bad_outcome"),
                      "neither": (dict(approved=None, rejected=False), "bad_outcome"),
                      "negative": (dict(approved=-1, rejected=False), "bad_int"),
                      "huge": (dict(approved=10**15, rejected=False), "bad_money"),
                      "bad_note": (dict(note=42), "bad_text"),
                      "naive": (dict(at=moment.replace(tzinfo=None)), "bad_time")}
            fault_code = None
            if fault:
                changes, fault_code = faults[fault]
                if "approved" in changes:
                    args[2] = changes.pop("approved")
                kwargs.update(changes)
            call = partial(resolve_claim, store, *args, **kwargs)
            checks = [(fault_code, (VE, fault_code)),
                      (target is None, (NE, "warranty_claim_not_found")),
                      (target is not None and target["status"] != "open",
                       (SE, "warranty_claim_resolved")),
                      (target is not None and args[2] is not None
                       and args[2] > target["claimed_cents"], (VE, "approved_exceeds_claimed")),
                      (moment < opened, (VE, "bad_time"))]
            error = next((err for failed, err in checks if failed), None)
            if error is not None:
                refuse(error[0], error[1], call)
            else:
                resolved = call()
                status = "rejected" if kwargs["rejected"] else "approved"
                paid = 0 if kwargs["rejected"] else args[2]
                resolved_model(target, status, paid, kwargs["note"].strip(), moment)
                assert resolved == target
                expected_audit += 1
                counters[status] = counters.get(status, 0) + 1
        assert list_claims(store) == listing_model(model)
        assert claim_summary(store) == summary_model(model)
        assert audit_count(store) == expected_audit
    needed = ("opened", "approved", "rejected", "duplicate_warranty_claim", "no_current_warranty",
              "warranty_claim_resolved", "approved_exceeds_claimed", "bad_outcome", "bad_time")
    # fmt: on
    assert all(counters.get(name, 0) >= 2 for name in needed), counters
    assert counters["opened"] >= 15


def test_filters_duplicate_law_and_current_register(store: Store) -> None:
    snapshots = world(store)
    first = open_claim(store, "tester", "GEN-1", "Alternator", 100, at=BASE)
    assert first["warranty_document"] == snapshots["GEN-1"]
    resolve_claim(store, "adjuster", first["id"], 40, note="part", at=BASE)
    resolved_model(first, "approved", 40, "part")
    # Same description/amount again once resolved, and on another asset while
    # open; padding duplicates, different amount/case does not.
    again = open_claim(store, "tester", "GEN-1", "Alternator", 100, at=BASE)
    other_asset = open_claim(store, "tester", "GEN-2", "Alternator", 100, at=BASE)
    with raises_code(CE, "duplicate_warranty_claim"):
        open_claim(store, "tester", "GEN-1", "  Alternator  ", 100, at=BASE)
    different_amount = open_claim(store, "tester", "GEN-1", "Alternator", 101, at=BASE)
    different_case = open_claim(store, "tester", "GEN-1", "alternator", 100, at=BASE)
    rejected = open_claim(store, "tester", "GEN-1", "Starter", 200, at=BASE)
    resolve_claim(store, "adjuster", rejected["id"], rejected=True, at=BASE)
    resolved_model(rejected, "rejected", 0, "")
    model = [first, again, other_asset, different_amount, different_case, rejected]
    before = audit_count(store)
    for asset in (None, "GEN-1", " GEN-2 ", "DRILL-1", "SAW-1"):
        code = asset.strip() if asset else None
        assert claim_summary(store, asset) == summary_model(model, code)
        for status in (None, "open", "approved", "rejected"):
            scoped = [c for c in model if code is None or c["asset_code"] == code]
            if status:
                scoped = [c for c in scoped if c["status"] == status]
            assert list_claims(store, asset, status=status) == listing_model(scoped)
    assert audit_count(store) == before  # reads write nothing
    with raises_code(VE, "bad_choice"):  # status is judged before the asset
        list_claims(store, "NOPE-1", status="Open")
    for bad_status in ("", "pending", 123):
        with raises_code(VE, "bad_choice"):
            list_claims(store, status=bad_status)  # type: ignore[arg-type]
    cases = (("  ", VE, "blank"), ("bad code!", VE, "bad_code"), ("NOPE-1", NE, "asset_not_found"))
    for asset, error, code in cases:
        with raises_code(error, code):
            list_claims(store, asset)
        with raises_code(error, code):
            claim_summary(store, asset)
    # Renewal supersedes the paper, never a snapshot; context is current.
    register(store, "GEN-1", "Extended", "WAR-GEN1-EXT", datetime(2028, 1, 1, tzinfo=UTC))
    renewed = open_claim(store, "tester", "GEN-1", "Fuel pump", 300, at=BASE)
    assert renewed["warranty_document"]["reference"] == "WAR-GEN1-EXT"
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO categories(id, code, name, created_at) "
            "VALUES (2, 'TOOLS', 'Tools', '2026-01-01T00:00:00Z')"
        )
        conn.execute("UPDATE depots SET code = 'SOUTHERN' WHERE id = 2")
        conn.execute(
            "UPDATE assets SET name = 'Generator renamed', depot_id = 2, "
            "category_id = 2, status = 'retired' WHERE code = 'GEN-1'"
        )
    listed = list_claims(store, "GEN-1")["claims"]
    context = ("Generator renamed", "retired", "TOOLS", "SOUTHERN")
    keys = ("asset_name", "asset_status", "category_code", "depot_code")
    assert all(tuple(e[k] for k in keys) == context for e in listed)
    assert listed[0]["warranty_document"] == snapshots["GEN-1"]
    # Expired document blocks until renewed; retired assets may claim.
    with raises_code(SE, "no_current_warranty"):
        open_claim(store, "tester", "DRILL-1", "Chuck", 500, at=BASE)
    register(store, "DRILL-1", "Renewed", "WAR-DRILL-NEW", datetime(2027, 6, 1, tzinfo=UTC))
    with store.transaction() as conn:
        conn.execute("UPDATE assets SET status = 'retired' WHERE code = 'DRILL-1'")
    drill = open_claim(store, "tester", "DRILL-1", "Chuck", 500, at=BASE)
    assert drill["asset_status"] == "retired"
    assert drill["warranty_document"]["reference"] == "WAR-DRILL-NEW"  # retired may claim


def test_validation_precedence_and_boundaries(store: Store) -> None:
    world(store)
    claim = open_claim(store, "tester", "GEN-1", "Alternator", 1_000, at=BASE)
    resolved = open_claim(store, "tester", "GEN-1", "Starter", 500, at=BASE)
    resolve_claim(store, "adjuster", resolved["id"], 500, at=BASE)
    before = audit_count(store)
    naive, early = BASE.replace(tzinfo=None), BASE - timedelta(seconds=1)
    # fmt: off
    open_cases: list[tuple[type[Exception], str, dict[str, Any]]] = [
        (VE, "blank", {"actor": " ", "description": " "}),
        (VE, "bad_code", {"asset_code": "bad code!", "description": " "}),
        (VE, "blank", {"description": " ", "claimed_cents": 0}),
        (VE, "blank", {"description": None}), (VE, "bad_int", {"claimed_cents": True}),
        (VE, "bad_int", {"claimed_cents": 0, "at": naive}),
        (VE, "bad_money", {"claimed_cents": 10**14 + 1, "at": naive}),
        (VE, "bad_time", {"at": naive, "asset_code": "NOPE-1"}),
        *[(VE, "bad_time", {"at": v}) for v in ("2026-06-01T09:00:00",
            "2026-06-01T09:00:00.500Z", 10**5000, BASE.replace(tzinfo=conftest.OffsetlessTz()),
            BASE.replace(tzinfo=conftest.BrokenTz()), BASE.replace(tzinfo=conftest.WideTz()),
            datetime(9999, 12, 31, 23, 59, 59, tzinfo=timezone(timedelta(hours=-1))))],
        (NE, "asset_not_found", {"asset_code": "NOPE-1"}),
        (SE, "no_current_warranty", {"asset_code": "SAW-1"}),
        (SE, "no_current_warranty", {"asset_code": "DRILL-1"}),  # expired at BASE
        (VE, "too_long", {"actor": "a" * 121}), (VE, "too_long", {"description": "d" * 501}),
    ]
    cid, rid = claim["id"], resolved["id"]
    resolve_cases: list[tuple[type[Exception], str, tuple[Any, ...], dict[str, Any]]] = [
        (VE, "blank", (" ", 0), {}),
        (VE, "bad_int", ("adjuster", 0), {"approved_cents": 1, "rejected": True}),
        (VE, "bad_int", ("adjuster", 2**63), {"approved_cents": 1}),
        (VE, "bad_outcome", ("adjuster", cid), {"approved_cents": -1, "rejected": True}),
        (VE, "bad_outcome", ("adjuster", cid), {"note": 42}),
        (VE, "bad_int", ("adjuster", cid), {"approved_cents": -1, "note": 42}),
        (VE, "bad_money", ("adjuster", cid), {"approved_cents": 10**15, "note": 42}),
        (VE, "bad_bool", ("adjuster", cid), {"rejected": "yes", "note": 42}),
        (VE, "bad_bool", ("adjuster", cid), {"approved_cents": 1, "rejected": None}),
        (VE, "bad_text", ("adjuster", cid), {"approved_cents": 1, "note": 42, "at": naive}),
        (VE, "bad_text", ("adjuster", cid), {"approved_cents": 1, "note": None}),
        (VE, "bad_time", ("adjuster", cid),
         {"approved_cents": 1, "at": "2026-06-01T09:00:00.500Z"}),
        (VE, "too_long", ("adjuster", cid), {"approved_cents": 1, "note": "n" * 501}),
        (VE, "bad_time", ("adjuster", 999_999), {"approved_cents": 1, "at": naive}),
        (NE, "warranty_claim_not_found", ("adjuster", 2**63 - 1), {"approved_cents": 1}),
        (SE, "warranty_claim_resolved", ("adjuster", rid), {"approved_cents": 501, "at": early}),
        (VE, "approved_exceeds_claimed", ("adjuster", cid), {"approved_cents": 1_001, "at": early}),
        (VE, "bad_time", ("adjuster", cid), {"approved_cents": 1, "at": early}),
    ]
    # fmt: on
    for error, code, overrides in open_cases:
        # fmt: off
        kwargs: dict[str, Any] = {"actor": "tester", "asset_code": "GEN-1",
                                  "description": "Fuel pump", "claimed_cents": 100,
                                  "at": BASE, **overrides}
        # fmt: on
        with raises_code(error, code):
            open_claim(store, **kwargs)
    for error, code, args, kwargs in resolve_cases:
        with raises_code(error, code):
            resolve_claim(store, *args, **{"at": BASE, **kwargs})
    with raises_code(VE, "bad_int") as caught:
        resolve_claim(store, "adjuster", 10**5000, 1, at=BASE)
    assert len(str(caught.value)) < 300  # absurd ids are described, never rendered
    with raises_code(VE, "bad_choice") as caught:
        list_claims(store, status="x" * 5000)
    assert len(str(caught.value)) < 300  # huge statuses likewise
    assert audit_count(store) == before
    # Boundaries: longest actor/description/note, largest amount, offset text.
    big = open_claim(store, "a" * 120, "GEN-2", "d" * 500, 10**14, at="2026-06-01T11:00:00+02:00")
    assert big["opened_at"] == stamp(BASE) and big["claimed_cents"] == 10**14
    done = resolve_claim(store, "adjuster", big["id"], 10**14, note="n" * 500, at=BASE)
    assert done["status"] == "approved" and done["approved_cents"] == 10**14
    with raises_code(SE, "no_current_warranty"):  # cover ends at expiry itself
        open_claim(store, "tester", "GEN-1", "Late", 1, at=datetime(2027, 1, 1, tzinfo=UTC))
    last = open_claim(
        store, "tester", "GEN-1", "Late", 1, at=datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC)
    )
    assert last["status"] == "open"
    # An expired current document is judged before the duplicate check.
    register(store, "GEN-2", "Lapsed", "WAR-GEN2-LAPSED", datetime(2026, 5, 1, tzinfo=UTC))
    with raises_code(SE, "no_current_warranty"):
        open_claim(store, "tester", "GEN-2", "d" * 500, 10**14, at=BASE)


def raw_marker(store: Store, action: str, asset: int, detail: Any, *, entity: str = "asset") -> int:
    text = detail if isinstance(detail, str) else json.dumps(detail)
    with store.transaction() as conn:
        cursor = conn.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES ('hand', ?, ?, ?, ?, '2026-06-01T09:00:00Z')",
            (action, entity, asset, text),
        )
        return int(cursor.lastrowid or 0)


def opened_detail(**overrides: Any) -> dict[str, Any]:
    # fmt: off
    detail: dict[str, Any] = {"description": "Hand claim", "claimed_cents": 7_000,
        "opened_at": "2026-06-01T11:00:00+02:00",
        "warranty_document": {"id": 77, "title": "Paper", "reference": "WAR-HAND",
                              "expires_at": "2027-06-01T02:00:00+02:00"}}
    # fmt: on
    detail.update(overrides)
    return detail


def test_corrupt_marker_matrix(store: Store) -> None:
    world(store)
    document = opened_detail()["warranty_document"]
    # fmt: off
    corrupt_opened: list[Any] = [
        "not json", ["a", "list"], opened_detail(description=" "), opened_detail(description=42),
        opened_detail(claimed_cents=True), opened_detail(opened_at="2026-06-01T09:00:00"),
        opened_detail(opened_at="2026-06-01T09:00:00.500Z"),
        opened_detail(warranty_document="paper"),
        opened_detail(warranty_document={**document, "id": True}),
        opened_detail(warranty_document={**document, "title": " "}),
        opened_detail(warranty_document={**document, "reference": ""}),
        opened_detail(warranty_document={**document, "expires_at": 42}),
        opened_detail(warranty_document={**document, "expires_at": "2027-06-01"}),
    ]
    # fmt: on
    corrupt_ids = [raw_marker(store, wc.OPENED_ACTION, 1, d) for d in corrupt_opened]
    # Wrong entity, wrong action and a vanished asset are invisible.
    wrong_action = raw_marker(store, "warranty_claim.noted", 1, opened_detail())
    raw_marker(store, wc.OPENED_ACTION, 1, opened_detail(), entity="customer")
    raw_marker(store, wc.OPENED_ACTION, 999, opened_detail())
    assert list_claims(store) == listing_model([], len(corrupt_opened))
    assert claim_summary(store) == summary_model([], unreadable=len(corrupt_opened))
    with raises_code(SE, "warranty_claim_corrupt"):
        resolve_claim(store, "adjuster", corrupt_ids[0], 1, at=BASE)
    with raises_code(NE, "warranty_claim_not_found"):
        resolve_claim(store, "adjuster", wrong_action, 1, at=BASE)
    hand_id = raw_marker(store, wc.OPENED_ACTION, 1, opened_detail())  # readable hand claim
    snapshot = {**document, "expires_at": "2027-06-01T00:00:00Z"}
    hand = claim_model(hand_id, "GEN-1", "Hand claim", 7_000, "hand", BASE, snapshot)
    unreadable = len(corrupt_opened)
    assert list_claims(store)["claims"] == [hand]

    def resolved_detail(**overrides: Any) -> dict[str, Any]:
        # fmt: off
        detail: dict[str, Any] = {"claim_id": hand_id, "outcome": "approved",
                                  "approved_cents": 7_000, "note": "",
                                  "resolved_at": stamp(BASE)}
        # fmt: on
        detail.update(overrides)
        return detail

    # fmt: off
    corrupt_resolved = [
        "not json", resolved_detail(claim_id=True), resolved_detail(claim_id=0),
        resolved_detail(outcome="pending"), resolved_detail(approved_cents=-1),
        resolved_detail(outcome="rejected", approved_cents=1), resolved_detail(note=None),
        resolved_detail(resolved_at="2026-06-01"), resolved_detail(claim_id=999_999),
        resolved_detail(resolved_at="2026-06-01T09:00:00.500Z"),
    ]
    # fmt: on
    for detail in corrupt_resolved:
        raw_marker(store, wc.RESOLVED_ACTION, 1, detail)
        unreadable += 1
    raw_marker(store, wc.RESOLVED_ACTION, 2, resolved_detail())  # wrong asset
    unreadable += 1
    # A resolution written before its claim exists cannot resolve it either.
    row = store.fetch_one("SELECT COALESCE(MAX(id), 0) AS n FROM audit_log")
    assert row is not None
    future_id = int(row["n"]) + 2
    raw_marker(store, wc.RESOLVED_ACTION, 1, resolved_detail(claim_id=future_id))
    unreadable += 1
    second_id = raw_marker(
        store, wc.OPENED_ACTION, 2, opened_detail(description="Second hand claim")
    )
    assert second_id == future_id
    second = claim_model(second_id, "GEN-2", "Second hand claim", 7_000, "hand", BASE, snapshot)
    assert list_claims(store) == listing_model([hand, second], unreadable)
    # Hand claim resolves via API; further hand resolution is unreadable.
    done = resolve_claim(store, "adjuster", hand_id, 6_000, note="settled", at=BASE)
    resolved_model(hand, "approved", 6_000, "settled")
    assert done == hand
    raw_marker(store, wc.RESOLVED_ACTION, 1, resolved_detail())
    unreadable += 1
    assert list_claims(store) == listing_model([hand, second], unreadable)
    assert claim_summary(store) == summary_model([hand, second], unreadable=unreadable)
    assert claim_summary(store, "GEN-1") == summary_model(
        [hand, second], "GEN-1", unreadable=unreadable - 1
    )


def test_cli_warranty_law(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    opened = Store.open(tmp_path / "kitward.db")
    seed_fleet(opened)
    opened.close()

    def cli(*args: str) -> tuple[int, Any]:
        return run_cli_json(db, capsys, *args)

    def open_cli(asset: str) -> tuple[int, Any]:
        args = ("warranty-claim", "open", asset, "--description", "Alternator")
        args += ("--claimed", "1250.00", "--at", "2026-06-01T09:00:00Z")
        return cli(*args)

    args = ("document", "register", "GEN-1", "--kind", "warranty", "--title", "Paper")
    args += ("--reference", "WAR-1", "--expires-at", "2027-01-01T00:00:00Z")
    code, _ = cli(*args)
    assert code == 0
    code, claim = open_cli("GEN-1")
    assert code == 0 and claim["claimed_cents"] == 125_000 and claim["status"] == "open"
    cases = (("GEN-1", "duplicate_warranty_claim"), ("SAW-1", "no_current_warranty"))
    cases += (("NOPE-1", "asset_not_found"),)
    for asset, error in cases:
        code, document = open_cli(asset)
        assert (code, document["error"]) == (1, error)
    code, listing = cli("warranty-claim", "list", "--status", "open")
    assert code == 0 and listing["count"] == 1
    code, summary = cli("warranty-claim", "summary")
    assert code == 1 and summary["open_claimed_cents"] == 125_000
    resolve = ("warranty-claim", "resolve", str(claim["id"]))
    for extra in (("--approved", "1000.00", "--rejected"), ()):
        code, error = cli(*resolve, *extra)
        assert (code, error["error"]) == (2, "bad_outcome")
    args = (*resolve, "--approved", "1000.00", "--note", "parts only")
    code, resolved = cli(*args, "--at", "2026-06-02T09:00:00Z")
    assert code == 0 and resolved["status"] == "approved" and resolved["approved_cents"] == 100_000
    code, summary = cli("warranty-claim", "summary", "--asset", "GEN-1")
    assert code == 0 and summary["open_claimed_cents"] == 0
    code, error = cli(*resolve, "--rejected", "--at", "2026-06-03T09:00:00Z")
    assert (code, error["error"]) == (1, "warranty_claim_resolved")
