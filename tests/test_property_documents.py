"""Property laws for the asset documents register, against a model."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
from __future__ import annotations

import json
import random
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    BrokenTz,
    OffsetlessTz,
    WideTz,
    insert_asset,
    insert_category,
    insert_depot,
    raises_code,
    run_cli_json,
    seed_fleet,
    write_json_file,
)
from kitward import asset_documents as docs
from kitward.errors import ConflictError, NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
AS_OF = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
KINDS = docs.DOCUMENT_KINDS
# code -> (name, depot, category, status)
ASSETS = {
    "GEN-1": ("Generator", "NORTH", "POWER", "available"),
    "GEN-2": ("Generator two", "NORTH", "POWER", "maintenance"),
    "DRILL-1": ("Drill", "SOUTH", "TOOL", "available"),
    "SAW-1": ("Saw", "SOUTH", "TOOL", "retired"),
    "PUMP-1": ("Pump", "EAST", "POWER", "lost"),
    "CRANE-1": ("Crane", "EAST", "LIFT", "available"),
}
KEYS = (  # noqa: SIM905
    "asset_code asset_name asset_status category_code depot_code kind title reference "
    "expires_at registered_by readable current expired days_to_expiry"
).split()


def build(store: Store) -> dict[str, int]:
    ids: dict[str, int] = {}
    with store.transaction():
        depots = {
            c: insert_depot(store, c, active=0 if c == "EAST" else 1)
            for c in ("NORTH", "SOUTH", "EAST")
        }
        cats = {c: insert_category(store, c) for c in ("POWER", "TOOL", "LIFT", "EMPTYCAT")}
        for code, (name, depot, category, status) in ASSETS.items():
            ids[code] = insert_asset(
                store, code, depots[depot], cats[category], name=name, status=status
            )
    return ids


def iso(moment: datetime | None) -> str | None:
    return None if moment is None else moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def proj(documents: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    return [tuple(d[key] for key in KEYS) for d in documents]


def audit_count(store: Store) -> int:
    row = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert row is not None
    return int(row["n"])


def reg(
    store: Store, asset: str, kind: str, ref: str, expiry: datetime | None = None
) -> dict[str, Any]:
    return docs.register_document(
        store, "tester", asset, kind, "Paper", ref, expires_at=expiry, as_of=AS_OF
    )


def test_seeded_registration_walk(store: Store) -> None:
    build(store)
    rng = random.Random(20260601)
    entries: list[dict[str, Any]] = []
    counters = {"ok": 0, "duplicate": 0, "invalid": 0, "supersede": 0, "expired": 0}
    expiries = [
        None,
        AS_OF - timedelta(days=40),
        AS_OF,
        AS_OF + timedelta(hours=23),
        AS_OF + timedelta(days=400),
    ]
    for step in range(240):
        asset = rng.choice([*ASSETS, "NOPE-1"])
        kind = rng.choice([*KINDS, "passport", "Certificate"])
        reference = f"REF-{rng.randrange(8)}"
        title = rng.choice([f"Paper {step}", "  Padded title  ", "Café — cert 北京", "  "])
        actor = rng.choice(["tester", "  clerk  ", ""])
        expiry = rng.choice(expiries)
        before = audit_count(store)
        try:
            result = docs.register_document(
                store, actor, asset, kind, title, f" {reference} ", expires_at=expiry, as_of=AS_OF
            )
        except (ValidationError, NotFoundError, ConflictError) as error:
            assert audit_count(store) == before
            if error.code == "duplicate_document":
                counters["duplicate"] += 1
                assert any(
                    e["asset_code"] == asset and e["kind"] == kind and e["reference"] == reference
                    for e in entries
                )
            else:
                counters["invalid"] += 1
        else:
            counters["ok"] += 1
            if any(
                e["asset_code"] == asset and e["kind"] == kind and e["current"] for e in entries
            ):
                counters["supersede"] += 1
            for entry in entries:
                if entry["asset_code"] == asset and entry["kind"] == kind:
                    entry["current"] = False
            name, depot, category, status = ASSETS[asset]
            # fmt: off
            values = (
                asset, name, status, category, depot, kind, title.strip(), reference,
                iso(expiry), actor.strip(), True, True, expiry is not None and expiry <= AS_OF,
                None if expiry is None else (expiry - AS_OF).days,
            )
            # fmt: on
            entries.append(dict(zip(KEYS, values, strict=True)))
            counters["expired"] += entries[-1]["expired"]
            assert proj([result]) == proj([entries[-1]]) and result["id"] > 0
        listed = docs.list_documents(store, as_of=AS_OF)
        assert proj(listed) == proj(entries)
        assert [d["id"] for d in listed] == sorted(d["id"] for d in listed)
        current = docs.list_documents(store, current_only=True, as_of=AS_OF)
        assert proj(current) == proj([e for e in entries if e["current"]])
        assert len(current) == len({(e["asset_code"], e["kind"]) for e in entries})
    assert counters["ok"] >= 60 and counters["duplicate"] >= 5 and counters["expired"] >= 5
    assert counters["invalid"] >= 10 and counters["supersede"] >= 20
    for kind in KINDS:
        assert proj(docs.list_documents(store, kind=kind, as_of=AS_OF)) == proj(
            [e for e in entries if e["kind"] == kind]
        )
    assert proj(docs.list_documents(store, " GEN-1 ", as_of=AS_OF)) == proj(
        [e for e in entries if e["asset_code"] == "GEN-1"]
    )


def test_expiring_model_across_windows(store: Store) -> None:
    build(store)
    plan = [  # (asset, kind, expiry offset seconds or None); last per pair is current
        ("GEN-1", "certificate", -86400),
        ("GEN-1", "certificate", 30 * 86400),
        ("GEN-1", "manual", None),
        ("GEN-1", "insurance", 0),
        ("GEN-2", "certificate", 1),
        ("GEN-2", "warranty", 30 * 86400 + 1),
        ("DRILL-1", "certificate", -1),
        ("DRILL-1", "manual", 365 * 86400),
        ("SAW-1", "certificate", -999999),
        ("PUMP-1", "certificate", -999999),
        ("CRANE-1", "registration", 90 * 86400),
        ("CRANE-1", "other", None),
    ]
    current: dict[tuple[str, str], int | None] = {}
    for index, (asset, kind, offset) in enumerate(plan):
        expiry = None if offset is None else AS_OF + timedelta(seconds=offset)
        reg(store, asset, kind, f"REF-{index}", expiry)
        current[(asset, kind)] = offset
    before = audit_count(store)
    for shift in (-40 * 86400, -1, 0, 1, 30 * 86400, 400 * 86400):
        moment = AS_OF + timedelta(seconds=shift)
        for within in (0, 1, 30, 90, 365, 3650):
            expected = []
            for (asset, kind), offset in current.items():
                if offset is None or ASSETS[asset][3] not in ("available", "maintenance"):
                    continue
                expiry = AS_OF + timedelta(seconds=offset)
                if expiry <= moment + timedelta(days=within):
                    expected.append(
                        (iso(expiry), asset, kind, expiry <= moment, (expiry - moment).days)
                    )
            expected.sort()
            report = docs.expiring_documents(store, within_days=within, as_of=moment)
            assert report["as_of"] == iso(moment) and report["within_days"] == within
            assert [
                (d["expires_at"], d["asset_code"], d["kind"], d["expired"], d["days_to_expiry"])
                for d in report["documents"]
            ] == expected
            assert report["count"] == len(expected)
            assert report["expired_count"] == sum(1 for row in expected if row[3])
    assert audit_count(store) == before


def test_missing_required_model(store: Store) -> None:
    build(store)
    held: dict[tuple[str, str], datetime | None] = {}

    def give(asset: str, kind: str, expiry: datetime | None, ref: str) -> None:
        reg(store, asset, kind, ref, expiry)
        held[(asset, kind)] = expiry

    give("GEN-1", "certificate", AS_OF + timedelta(days=10), "C1")
    give("GEN-1", "manual", None, "M1")
    give("GEN-2", "certificate", AS_OF - timedelta(seconds=1), "C2")
    give("GEN-2", "certificate", AS_OF + timedelta(days=10), "C2B")  # renewal cures expiry
    give("DRILL-1", "certificate", AS_OF, "C3")  # expires exactly at as_of
    give("SAW-1", "certificate", AS_OF + timedelta(days=10), "C4")  # retired: excluded
    give("CRANE-1", "registration", None, "R1")
    mappings: list[dict[str, list[str]]] = [
        {"POWER": ["certificate", "manual"]},
        {
            "POWER": ["manual", "certificate", "insurance"],
            "TOOL": ["certificate"],
            "LIFT": ["registration", "insurance"],
            "EMPTYCAT": ["manual"],
        },
        {"TOOL": [], "POWER": ["other"]},
        {},
    ]
    before = audit_count(store)
    for mapping in mappings:
        report = docs.missing_required(store, mapping, as_of=AS_OF)
        expected_missing, checked, compliant = [], 0, 0
        for asset in sorted(ASSETS, key=lambda a: (ASSETS[a][2], a)):
            name, depot, category, status = ASSETS[asset]
            kinds = mapping.get(category)
            if not kinds or status not in ("available", "maintenance"):
                continue
            checked += 1
            gaps = []
            for kind in kinds:
                expiry = held.get((asset, kind))
                if (asset, kind) not in held:
                    gaps.append({"kind": kind, "reason": "absent", "expires_at": None})
                elif expiry is not None and expiry <= AS_OF:
                    gaps.append({"kind": kind, "reason": "expired", "expires_at": iso(expiry)})
            if gaps:
                expected_missing.append(
                    dict(
                        asset_code=asset,
                        asset_name=name,
                        asset_status=status,
                        category_code=category,
                        depot_code=depot,
                        missing=gaps,
                    )
                )
            else:
                compliant += 1
        assert report == {
            "as_of": iso(AS_OF),
            "requirements": {c: list(k) for c, k in sorted(mapping.items())},
            "checked_assets": checked,
            "compliant_assets": compliant,
            "assets_with_gaps": len(expected_missing),
            "missing": expected_missing,
        }
    assert audit_count(store) == before


def test_corrupt_marker_matrix(store: Store) -> None:
    ids = build(store)
    fractional = "2027-01-01T00:00:00.5Z"
    unreadable = [
        "not json",
        "[1, 2]",
        "null",
        json.dumps({"kind": "passport", "title": "T", "reference": "R1"}),
        json.dumps({"kind": 7, "title": "T", "reference": "R3"}),
        json.dumps({"kind": "manual", "title": "  ", "reference": "R4"}),
        json.dumps({"kind": "manual", "title": 9, "reference": "R5"}),
        json.dumps({"kind": "manual", "title": "T", "reference": None}),
        json.dumps({"kind": "manual", "title": "T", "reference": "R7", "expires_at": 5}),
        json.dumps({"kind": "manual", "title": "T", "reference": "R8", "expires_at": True}),
        json.dumps({"kind": "manual", "title": "T", "reference": "R9", "expires_at": "soon"}),
        json.dumps({"kind": "other", "title": "T", "reference": "F1", "expires_at": fractional}),
        json.dumps(
            {
                "kind": "manual",
                "title": "T",
                "reference": "R10",
                "expires_at": "2027-01-01T00:00:00",
            }
        ),
    ]
    with store.transaction():
        for detail in unreadable:
            store.audit("tester", docs.REGISTERED_ACTION, "asset", ids["GEN-1"], detail)
        # Readable hand marker: extra fields ignored, padding preserved, offset normalised.
        fields = {
            "kind": "manual",
            "title": "  Hand manual ",
            "reference": " HAND-1 ",
            "extra": [1],
            "expires_at": "2027-01-01T02:00:00+02:00",
        }
        hand_detail = json.dumps(fields)
        store.audit("clerk", docs.REGISTERED_ACTION, "asset", ids["GEN-1"], hand_detail)
        store.audit("tester", "asset_document.other", "asset", ids["GEN-1"], "ignored")
        store.audit("tester", docs.REGISTERED_ACTION, "customer", ids["GEN-1"], "ignored")
        store.audit("tester", docs.REGISTERED_ACTION, "asset", 999999, "orphan")
    listed = docs.list_documents(store, "GEN-1", as_of=AS_OF)
    assert len(listed) == len(unreadable) + 1
    broken, hand = listed[:-1], listed[-1]
    assert all(
        not d["readable"]
        and d["kind"] is None
        and d["title"] is None
        and d["reference"] is None
        and d["expires_at"] is None
        and not d["current"]
        and not d["expired"]
        and d["days_to_expiry"] is None
        for d in broken
    )
    hand_fields = ("readable", "current", "title", "reference", "expires_at", "registered_by")
    expected = (True, True, "  Hand manual ", " HAND-1 ", "2027-01-01T00:00:00Z", "clerk")
    assert tuple(hand[key] for key in hand_fields) == expected
    assert docs.list_documents(store, "GEN-1", kind="certificate", as_of=AS_OF) == []
    assert [
        d["reference"] for d in docs.list_documents(store, "GEN-1", current_only=True, as_of=AS_OF)
    ] == [" HAND-1 "]
    # Corrupt markers never block a reference; readable duplicates do.
    reg(store, "GEN-1", "manual", "R1")
    copy = json.dumps({"kind": "manual", "title": "Copy", "reference": "R1", "expires_at": None})
    with store.transaction():
        store.audit("tester", docs.REGISTERED_ACTION, "asset", ids["GEN-1"], copy)
    manuals = docs.list_documents(store, "GEN-1", kind="manual", as_of=AS_OF)
    assert [d["current"] for d in manuals] == [False, False, True]
    with raises_code(ConflictError, "duplicate_document"):
        reg(store, "GEN-1", "manual", "R1")


def test_validation_precedence_and_boundaries(store: Store) -> None:
    build(store)
    reg(store, "GEN-1", "manual", "MAN-1")
    before = audit_count(store)
    base: dict[str, Any] = dict(
        actor="tester",
        asset_code="GEN-1",
        kind="manual",
        title="T",
        reference="NEW-1",
        expires_at=None,
        as_of=AS_OF,
    )
    cases: list[tuple[dict[str, Any], type[Exception], str]] = [
        ({"actor": " ", "kind": "bad"}, ValidationError, "blank"),
        ({"actor": "x" * 121, "kind": "bad"}, ValidationError, "too_long"),
        ({"kind": 10**5000}, ValidationError, "bad_choice"),
        ({"title": " ", "reference": " "}, ValidationError, "blank"),
        ({"title": "x" * 201, "reference": " "}, ValidationError, "too_long"),
        ({"reference": "x" * 501, "expires_at": "soon"}, ValidationError, "too_long"),
        ({"expires_at": "soon", "as_of": "later"}, ValidationError, "bad_time"),
        ({"expires_at": datetime(2027, 1, 1), "asset_code": "NOPE-1"}, ValidationError, "bad_time"),
        ({"expires_at": date(2027, 1, 1)}, ValidationError, "bad_time"),
        ({"expires_at": AS_OF.replace(microsecond=1)}, ValidationError, "bad_time"),
        ({"expires_at": "2027-01-01T00:00:00.500Z"}, ValidationError, "bad_time"),
        ({"expires_at": AS_OF.replace(tzinfo=OffsetlessTz())}, ValidationError, "bad_time"),
        ({"expires_at": AS_OF.replace(tzinfo=BrokenTz())}, ValidationError, "bad_time"),
        ({"expires_at": AS_OF.replace(tzinfo=WideTz())}, ValidationError, "bad_time"),
        ({"expires_at": 10**5000}, ValidationError, "bad_time"),
        ({"expires_at": "9999-12-31T23:00:00-02:00"}, ValidationError, "bad_time"),
        ({"as_of": AS_OF.replace(microsecond=1)}, ValidationError, "bad_time"),
        ({"as_of": "later", "asset_code": "NOPE-1"}, ValidationError, "bad_time"),
        ({"asset_code": "NOPE-1", "reference": "MAN-1"}, NotFoundError, "asset_not_found"),
        ({"asset_code": "bad code!"}, ValidationError, "bad_code"),
        ({"reference": " MAN-1 "}, ConflictError, "duplicate_document"),
    ]
    for overrides, error, code in cases:
        with raises_code(error, code) as caught:
            docs.register_document(store, **{**base, **overrides})
        assert len(str(caught.value)) < 300
    assert audit_count(store) == before
    admitted = docs.register_document(
        store,
        "a" * 120,
        " GEN-1 ",
        "certificate",
        "t" * 200,
        "r" * 500,
        expires_at="2027-06-01T11:00:00+02:00",
        as_of="2026-06-01T11:00:00+02:00",
    )
    assert admitted["expires_at"] == "2027-06-01T09:00:00Z"
    assert admitted["registered_by"] == "a" * 120
    # Read-side precedence: kind, then as_of, then asset; window before as_of.
    with raises_code(ValidationError, "bad_choice"):
        docs.list_documents(store, "NOPE-1", kind="bad", as_of="later")
    with raises_code(ValidationError, "bad_time"):
        docs.list_documents(store, "NOPE-1", as_of="later")
    with raises_code(NotFoundError, "asset_not_found"):
        docs.list_documents(store, "NOPE-1", as_of=AS_OF)
    for current_only in ("no", 1, None):
        with raises_code(ValidationError, "bad_bool"):
            docs.list_documents(store, current_only=current_only)  # type: ignore[arg-type]
    for within in (-1, 3651, True, 1.5, "30", 10**5000):
        with raises_code(ValidationError, "bad_int") as caught:
            docs.expiring_documents(store, within_days=within, as_of="later")  # type: ignore[arg-type]
        assert len(str(caught.value)) < 300
    assert docs.expiring_documents(store, within_days=3650, as_of=AS_OF)["within_days"] == 3650
    requirement_cases: list[tuple[Any, type[Exception], str]] = [
        (["manual"], ValidationError, "bad_requirements"),
        ({"POWER": "manual"}, ValidationError, "bad_requirements"),
        ({"NOPE": ["passport"]}, NotFoundError, "category_not_found"),
        ({"POWER": ["manual", "passport", "manual"]}, ValidationError, "bad_choice"),
        ({" POWER ": ["manual"], "POWER": ["manual"]}, ValidationError, "duplicate_category"),
        ({"POWER": ["manual"], "NOPE": ["manual"]}, NotFoundError, "category_not_found"),
    ]
    for mapping, error, code in requirement_cases:
        with raises_code(error, code):
            docs.missing_required(store, mapping, as_of="later")
    generated = docs.missing_required(
        store, {"POWER": (k for k in ["manual", "certificate"])}, as_of=AS_OF
    )
    assert generated["requirements"] == {"POWER": ["manual", "certificate"]}


def test_current_register_attribution(store: Store) -> None:
    build(store)
    for asset in ASSETS:
        reg(store, asset, "certificate", f"CERT-{asset}", AS_OF - timedelta(days=1))
    with store.transaction() as conn:
        conn.execute(
            "UPDATE assets SET name = 'Renamed gen', depot_id = "
            "(SELECT id FROM depots WHERE code = 'SOUTH'), category_id = "
            "(SELECT id FROM categories WHERE code = 'TOOL'), status = 'maintenance' "
            "WHERE code = 'GEN-1'"
        )
    gen1 = docs.list_documents(store, "GEN-1", as_of=AS_OF)[0]
    assert (
        gen1["asset_name"],
        gen1["depot_code"],
        gen1["category_code"],
        gen1["asset_status"],
    ) == ("Renamed gen", "SOUTH", "TOOL", "maintenance")
    expiring = docs.expiring_documents(store, within_days=0, as_of=AS_OF)
    # Retired/lost out, maintenance in.
    assert [d["asset_code"] for d in expiring["documents"]] == [
        "CRANE-1",
        "DRILL-1",
        "GEN-1",
        "GEN-2",
    ]
    assert expiring["expired_count"] == 4
    # Retired/lost paperwork stays current; renewal reports still ignore it.
    for asset in ("SAW-1", "PUMP-1"):
        renewed = reg(store, asset, "certificate", f"FILE-{asset}", AS_OF)
        assert renewed["current"] is True and renewed["expired"] is True
    again = docs.expiring_documents(store, within_days=0, as_of=AS_OF)["documents"]
    assert [d["asset_code"] for d in again] == ["CRANE-1", "DRILL-1", "GEN-1", "GEN-2"]


def test_cli_document_law(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    opened = Store.open(tmp_path / "kitward.db")
    seed_fleet(opened)
    opened.close()

    def cli(*args: str) -> tuple[int, Any]:
        return run_cli_json(db, capsys, "document", *args)

    def register(asset: str, kind: str, ref: str, *extra: str) -> tuple[int, Any]:
        return cli(
            "register", asset, "--kind", kind, "--title", "Paper", "--reference", ref, *extra
        )

    code, document = register(
        "GEN-1", "certificate", "CERT-OLD", "--expires-at", "2020-01-01T00:00:00Z"
    )
    assert code == 0 and document["current"] is True and document["expired"] is True
    code, document = register("GEN-1", "certificate", "CERT-OLD")
    assert code == 1 and document["error"] == "duplicate_document"
    code, document = register("NOPE-1", "manual", "M1")
    assert code == 1 and document["error"] == "asset_not_found"
    code, listing = cli("list", "GEN-1", "--current-only")
    assert code == 0 and [d["reference"] for d in listing] == ["CERT-OLD"]
    code, report = cli("expiring", "--within-days", "0")
    assert code == 1 and report["expired_count"] == 1 and report["count"] == 1
    code, _ = register("GEN-1", "certificate", "CERT-NEW", "--expires-at", "2999-01-01T00:00:00Z")
    assert code == 0
    code, report = cli("expiring", "--within-days", "0")
    assert code == 0 and report["count"] == 0
    requirements = write_json_file(tmp_path / "req.json", {"POWER": ["certificate", "manual"]})
    code, report = cli("missing", "--requirements-file", requirements)
    assert code == 1 and report["assets_with_gaps"] == 4
    gen1 = next(row for row in report["missing"] if row["asset_code"] == "GEN-1")
    assert gen1["missing"] == [{"kind": "manual", "reason": "absent", "expires_at": None}]
    unknown = write_json_file(tmp_path / "req2.json", {"EMPTYCAT": ["manual"]})
    code, report = cli("missing", "--requirements-file", unknown)
    assert (code, report["error"]) == (1, "category_not_found")
