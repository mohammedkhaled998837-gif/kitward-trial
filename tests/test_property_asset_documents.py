"""Property laws for asset documents: current paper, expiry, requirements."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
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
LIVE = ("available", "maintenance")

# fmt: off


def build(store: Store) -> dict[str, int]:
    ids: dict[str, int] = {}
    with store.transaction():
        depots = {
            code: insert_depot(store, code, active=0 if code == "EAST" else 1)
            for code in ("NORTH", "SOUTH", "EAST")
        }
        cats = {code: insert_category(store, code) for code in ("POWER", "TOOL", "LIFT", "EMPTY")}
        for code, (name, depot, category, status) in ASSETS.items():
            ids[code] = insert_asset(
                store, code, depots[depot], cats[category], name=name, status=status
            )
    return ids


def iso(moment: datetime | None) -> str | None:
    return None if moment is None else moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def audit_count(store: Store) -> int:
    row = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert row is not None
    return int(row["n"])


def expected(
    doc_id: int,
    asset: str,
    kind: str | None,
    title: str | None,
    reference: str | None,
    expiry: datetime | None,
    actor: str,
    registered_at: str,
    *,
    readable: bool = True,
    current: bool = False,
    moment: datetime = AS_OF,
    meta: tuple[str, str, str, str] | None = None,
) -> dict[str, Any]:
    name, depot, category, status = meta if meta is not None else ASSETS[asset]
    return {
        "id": doc_id,
        "asset_code": asset,
        "asset_name": name,
        "asset_status": status,
        "category_code": category,
        "depot_code": depot,
        "kind": kind,
        "title": title,
        "reference": reference,
        "expires_at": iso(expiry),
        "registered_by": actor,
        "registered_at": registered_at,
        "readable": readable,
        "current": current,
        "expired": expiry is not None and expiry <= moment,
        "days_to_expiry": None if expiry is None else (expiry - moment).days,
    }


def reg(
    store: Store,
    asset: str,
    kind: str,
    reference: str,
    expiry: datetime | None = None,
    *,
    title: str = "Paper",
    actor: str = "tester",
) -> dict[str, Any]:
    return docs.register_document(
        store, actor, asset, kind, title, reference, expires_at=expiry, as_of=AS_OF
    )


def hand(store: Store, asset_id: int, detail: str, actor: str = "clerk") -> None:
    with store.transaction():
        store.audit(actor, docs.REGISTERED_ACTION, "asset", asset_id, detail)


def test_seeded_walk_with_unreadable_and_current_register(store: Store) -> None:
    ids = build(store)
    rng = random.Random(20260602)
    model: list[dict[str, Any]] = []
    counters = {"ok": 0, "duplicate": 0, "invalid": 0, "unreadable": 0, "supersede": 0}
    expiries = [None, AS_OF - timedelta(seconds=1), AS_OF, AS_OF + timedelta(days=9)]
    for step in range(180):
        asset = rng.choice([*ASSETS, "NOPE-1"])
        kind = rng.choice([*KINDS, "passport"])
        reference = rng.choice([f"REF-{rng.randrange(6)}", f"ref-{rng.randrange(6)}"])
        expiry = rng.choice(expiries)
        before = audit_count(store)
        if step % 29 == 28 and asset in ASSETS:  # unreadable newest paper
            hand(store, ids[asset], rng.choice(["junk", "[]", '{"kind": "manual"}']))
            counters["unreadable"] += 1
            row = store.fetch_one("SELECT MAX(id) AS id, created_at FROM audit_log")
            assert row is not None
            model.append(
                expected(
                    int(row["id"]), asset, None, None, None, None, "clerk", str(row["created_at"]),
                    readable=False,
                )
            )
        else:
            try:
                result = reg(store, asset, kind, f" {reference} ", expiry, actor=" clerk ")
            except (ValidationError, NotFoundError, ConflictError) as error:
                assert audit_count(store) == before
                counters["duplicate" if error.code == "duplicate_document" else "invalid"] += 1
                if error.code == "duplicate_document":
                    assert any(
                        d["asset_code"] == asset and d["kind"] == kind
                        and d["reference"] == reference
                        for d in model
                    )
            else:
                counters["ok"] += 1
                counters["supersede"] += any(
                    d["asset_code"] == asset and d["kind"] == kind and d["current"] for d in model
                )
                for doc in model:
                    if doc["asset_code"] == asset and doc["kind"] == kind:
                        doc["current"] = False
                entry = expected(
                    result["id"], asset, kind, "Paper", reference, expiry, "clerk",
                    result["registered_at"], current=True,
                )
                assert result == entry
                model.append(entry)
        assert docs.list_documents(store, as_of=AS_OF) == model
        assert docs.list_documents(store, current_only=True, as_of=AS_OF) == [
            d for d in model if d["current"]
        ]
        if step % 30 == 29:
            for one_kind in KINDS:
                assert docs.list_documents(store, kind=one_kind, as_of=AS_OF) == [
                    d for d in model if d["kind"] == one_kind
                ]
    assert counters["ok"] >= 50 and counters["duplicate"] >= 3 and counters["invalid"] >= 5
    assert counters["unreadable"] >= 3 and counters["supersede"] >= 20
    # Current register: rename, recode, move and restatus follow the asset id.
    with store.transaction() as conn:
        conn.execute(
            "UPDATE assets SET code = 'GEN-9', name = 'Renamed', status = 'maintenance', "
            "depot_id = (SELECT id FROM depots WHERE code = 'SOUTH'), "
            "category_id = (SELECT id FROM categories WHERE code = 'TOOL') WHERE code = 'GEN-1'"
        )
    moved = [d for d in model if d["asset_code"] == "GEN-1"]
    for doc in moved:
        doc.update(
            asset_code="GEN-9", asset_name="Renamed", asset_status="maintenance",
            depot_code="SOUTH", category_code="TOOL",
        )
    assert docs.list_documents(store, "GEN-9", as_of=AS_OF) == moved
    with raises_code(NotFoundError, "asset_not_found"):
        docs.list_documents(store, "GEN-1", as_of=AS_OF)
    current = next(d for d in moved if d["current"])
    with raises_code(ConflictError, "duplicate_document"):
        reg(store, "GEN-9", str(current["kind"]), str(current["reference"]))


def test_expiry_day_boundaries_and_horizon(store: Store) -> None:
    build(store)
    offsets = [-86401, -86400, -86399, -1, 0, 1, 86399, 86400, 30 * 86400, 30 * 86400 + 1]
    assets = ["GEN-1", "GEN-2", "DRILL-1", "CRANE-1"]
    plan: list[tuple[str, str, int]] = []
    for index, offset in enumerate(offsets):
        asset, kind = assets[index % 4], KINDS[index // 4]
        plan.append((asset, kind, offset))
        result = reg(store, asset, kind, f"E{index}", AS_OF + timedelta(seconds=offset))
        assert result["expired"] is (offset <= 0)
        assert result["days_to_expiry"] == timedelta(seconds=offset).days
    # Renewal may shorten cover, or remove expiry entirely; only current lapses.
    reg(store, "GEN-1", "certificate", "SHORT", AS_OF - timedelta(seconds=5))
    reg(store, "GEN-2", "certificate", "FOREVER", None)
    reg(store, "SAW-1", "certificate", "RETIRED", AS_OF - timedelta(days=9))
    reg(store, "PUMP-1", "certificate", "LOST", AS_OF - timedelta(days=9))
    before = audit_count(store)
    for within in (0, 1, 30, 3650):
        horizon = AS_OF + timedelta(days=within)
        due = []
        for asset, kind, offset in plan:
            if (asset, kind) in {("GEN-1", "certificate"), ("GEN-2", "certificate")}:
                continue
            expiry = AS_OF + timedelta(seconds=offset)
            if expiry <= horizon:
                due.append((iso(expiry), asset, kind, expiry <= AS_OF, offset))
        due.append((iso(AS_OF - timedelta(seconds=5)), "GEN-1", "certificate", True, -5))
        due.sort(key=lambda row: (row[0], row[1], row[2]))
        report = docs.expiring_documents(store, within_days=within, as_of=AS_OF)
        assert report["count"] == len(due)
        assert report["expired_count"] == sum(1 for row in due if row[3])
        assert [
            (d["expires_at"], d["asset_code"], d["kind"], d["expired"]) for d in report["documents"]
        ] == [(row[0], row[1], row[2], row[3]) for row in due]
    # Offset spellings of one as_of judge identically, in every reader.
    spelled = "2026-06-01T11:00:00+02:00"
    assert docs.expiring_documents(store, within_days=30, as_of=spelled) == (
        docs.expiring_documents(store, within_days=30, as_of=AS_OF)
    )
    assert docs.list_documents(store, as_of=spelled) == docs.list_documents(store, as_of=AS_OF)
    # The last representable day still answers a zero-width window exactly.
    far = docs.expiring_documents(store, within_days=0, as_of="9999-12-31T00:00:00Z")
    assert far["as_of"] == "9999-12-31T00:00:00Z" and far["expired_count"] == far["count"] > 0
    edge = docs.expiring_documents(store, within_days=1, as_of="9999-12-30T00:00:00Z")
    assert edge["count"] == far["count"]
    for within, as_of in ((1, "9999-12-31T00:00:00Z"), (3650, "9999-01-01T00:00:00Z")):
        with raises_code(ValidationError, "bad_time"):
            docs.expiring_documents(store, within_days=within, as_of=as_of)
    assert audit_count(store) == before


def test_missing_requirements_shapes_order_and_cures(store: Store) -> None:
    ids = build(store)
    reg(store, "GEN-1", "manual", "M1")
    reg(store, "GEN-1", "certificate", "C-OLD", AS_OF - timedelta(seconds=1))
    reg(store, "GEN-2", "certificate", "C2", AS_OF)  # expired exactly at as_of
    reg(store, "DRILL-1", "certificate", "C3", AS_OF + timedelta(seconds=1))
    hand(store, ids["DRILL-1"], "junk")  # unreadable newest cannot cure or revoke
    readable = {"kind": "manual", "title": "Hand", "reference": "HM", "expires_at": None}
    hand(store, ids["CRANE-1"], json.dumps(readable))
    kinds = ["manual", "certificate"]
    mapping: dict[str, Any] = {
        "TOOL": ("certificate", "manual"),
        "POWER": kinds,
        "LIFT": (k for k in ["manual", "insurance"]),
        "EMPTY": ["manual"],
    }
    before = audit_count(store)
    report = docs.missing_required(store, mapping, as_of=AS_OF)
    assert kinds == ["manual", "certificate"]  # caller lists are not mutated
    assert report["requirements"] == {
        "EMPTY": ["manual"],
        "LIFT": ["manual", "insurance"],
        "POWER": ["manual", "certificate"],
        "TOOL": ["certificate", "manual"],
    }
    assert (report["checked_assets"], report["compliant_assets"], report["assets_with_gaps"]) == (
        4, 0, 4,
    )
    gaps = {row["asset_code"]: row["missing"] for row in report["missing"]}
    assert [row["asset_code"] for row in report["missing"]] == [
        "CRANE-1", "GEN-1", "GEN-2", "DRILL-1",
    ]
    assert gaps["GEN-1"] == [
        {"kind": "certificate", "reason": "expired",
         "expires_at": iso(AS_OF - timedelta(seconds=1))}
    ]
    assert gaps["GEN-2"] == [
        {"kind": "manual", "reason": "absent", "expires_at": None},
        {"kind": "certificate", "reason": "expired", "expires_at": iso(AS_OF)},
    ]
    assert gaps["DRILL-1"] == [{"kind": "manual", "reason": "absent", "expires_at": None}]
    assert gaps["CRANE-1"] == [{"kind": "insurance", "reason": "absent", "expires_at": None}]
    # A renewal cures GEN-1; a shortening renewal then reopens the same gap.
    reg(store, "GEN-1", "certificate", "C-NEW", AS_OF + timedelta(days=30))
    cured = docs.missing_required(store, {"POWER": ["manual", "certificate"]}, as_of=AS_OF)
    assert cured["compliant_assets"] == 1
    assert [row["asset_code"] for row in cured["missing"]] == ["GEN-2"]
    reg(store, "GEN-1", "certificate", "C-SHORT", AS_OF)
    reopened = docs.missing_required(store, {"POWER": ["manual", "certificate"]}, as_of=AS_OF)
    assert reopened["compliant_assets"] == 0 and reopened["assets_with_gaps"] == 2
    # Empty kind lists require nothing and check nobody, but echo exactly.
    empty = docs.missing_required(store, {"POWER": [], "TOOL": []}, as_of=AS_OF)
    assert empty == {
        "as_of": iso(AS_OF),
        "requirements": {"POWER": [], "TOOL": []},
        "checked_assets": 0,
        "compliant_assets": 0,
        "assets_with_gaps": 0,
        "missing": [],
    }
    assert audit_count(store) == before + 2


def test_marker_matrix_current_and_duplicate_scope(store: Store) -> None:
    ids = build(store)
    first = reg(store, "GEN-1", "manual", "MAN-1", AS_OF + timedelta(days=3))
    # Unreadable newest paper leaves the readable current document in force.
    hand(store, ids["GEN-1"], '{"kind": ["manual"], "title": "T", "reference": "X"}')
    listed = docs.list_documents(store, "GEN-1", as_of=AS_OF)
    assert [d["current"] for d in listed] == [True, False]
    assert listed[0]["id"] == first["id"] and listed[1]["readable"] is False
    # Missing expires_at reads as never expiring; duplicate keys keep the last.
    hand(
        store,
        ids["GEN-1"],
        '{"kind": "certificate", "kind": "warranty", "title": "W", "reference": "WAR-1"}',
    )
    warranty = docs.list_documents(store, "GEN-1", kind="warranty", as_of=AS_OF)
    assert len(warranty) == 1 and warranty[0]["expires_at"] is None
    assert warranty[0]["current"] is True and warranty[0]["expired"] is False
    # Hand paper is trusted verbatim beyond API length limits (direct-write
    # boundary), and a readable hand marker supersedes the API document.
    long_title = "T" * 5000
    detail = {"kind": "manual", "title": long_title, "reference": " HAND-9 ", "expires_at": None}
    hand(store, ids["GEN-1"], json.dumps(detail))
    manuals = docs.list_documents(store, "GEN-1", kind="manual", as_of=AS_OF)
    assert [d["current"] for d in manuals] == [False, True]
    assert manuals[1]["title"] == long_title and manuals[1]["reference"] == " HAND-9 "
    # Duplicate scope is exact reference within asset and kind, case included.
    reg(store, "GEN-1", "manual", "man-1")  # case differs from MAN-1
    reg(store, "GEN-2", "manual", "MAN-1")  # same reference, another asset
    reg(store, "GEN-1", "certificate", "MAN-1")  # same reference, another kind
    with raises_code(ConflictError, "duplicate_document"):
        reg(store, "GEN-1", "manual", "MAN-1", title="Filed again")
    # Audit row is exact: stripped actor, sorted JSON detail, asset entity.
    made = reg(
        store, "DRILL-1", "other", "NOTE-1", AS_OF, title="Café — note", actor="  clerk  "
    )
    row = store.fetch_one("SELECT * FROM audit_log WHERE id = ?", (made["id"],))
    assert row is not None
    assert (row["actor"], row["action"], row["entity"], row["entity_id"]) == (
        "clerk", docs.REGISTERED_ACTION, "asset", ids["DRILL-1"],
    )
    assert json.loads(str(row["detail"])) == {
        "kind": "other", "title": "Café — note", "reference": "NOTE-1", "expires_at": iso(AS_OF),
    }
    assert list(json.loads(str(row["detail"]))) == ["expires_at", "kind", "reference", "title"]
    assert made["registered_at"] == row["created_at"]


def test_validation_precedence_and_bounded_refusals(store: Store) -> None:
    build(store)
    reg(store, "GEN-1", "manual", "MAN-1")
    before = audit_count(store)
    base: dict[str, Any] = dict(
        actor="tester", asset_code="GEN-1", kind="manual", title="T",
        reference="NEW-1", expires_at=None, as_of=AS_OF,
    )
    cases: list[tuple[dict[str, Any], type[Exception], str]] = [
        ({"actor": None, "kind": "bad"}, ValidationError, "blank"),
        ({"kind": ["manual"], "title": " "}, ValidationError, "bad_choice"),
        ({"kind": "MANUAL"}, ValidationError, "bad_choice"),
        ({"title": None, "reference": " "}, ValidationError, "blank"),
        ({"reference": b"MAN-2", "expires_at": "soon"}, ValidationError, "blank"),
        ({"expires_at": AS_OF.replace(tzinfo=OffsetlessTz()), "as_of": "later"},
         ValidationError, "bad_time"),
        ({"expires_at": AS_OF.replace(tzinfo=BrokenTz())}, ValidationError, "bad_time"),
        ({"expires_at": AS_OF.replace(tzinfo=WideTz())}, ValidationError, "bad_time"),
        ({"as_of": "2026-06-01T09:00:00.500Z", "asset_code": "NOPE-1"},
         ValidationError, "bad_time"),
        ({"asset_code": None, "reference": "MAN-1"}, ValidationError, "blank"),
        ({"asset_code": "x" * 5000}, ValidationError, "too_long"),
        ({"asset_code": "NOPE-1", "reference": "MAN-1"}, NotFoundError, "asset_not_found"),
        ({"expires_at": "x" * 5000}, ValidationError, "bad_time"),
        ({"as_of": "x" * 5000}, ValidationError, "bad_time"),
    ]
    for overrides, error, code in cases:
        with raises_code(error, code) as caught:
            docs.register_document(store, **{**base, **overrides})
        assert len(str(caught.value)) < 300
    # Readers: kind, then current_only, then as_of, then asset.
    with raises_code(ValidationError, "bad_choice"):
        docs.list_documents(store, "NOPE-1", kind="bad", current_only="no", as_of="later")  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_bool"):
        docs.list_documents(store, "NOPE-1", current_only=1, as_of="later")  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_time"):
        docs.list_documents(store, "NOPE-1", as_of="later")
    with raises_code(ValidationError, "bad_int"):
        docs.expiring_documents(store, within_days=10**5000, as_of="later")
    # Requirements: category shape, duplicate, existence, kinds shape, kind, dup.
    requirement_cases: list[tuple[Any, type[Exception], str]] = [
        ({1: ["manual"], "POWER": ["manual"]}, ValidationError, "blank"),
        ({" POWER ": ["manual"], "POWER": "manual"}, ValidationError, "duplicate_category"),
        ({"NOPE": "manual"}, NotFoundError, "category_not_found"),
        ({"POWER": b"manual"}, ValidationError, "bad_requirements"),
        ({"POWER": ["manual", None, "manual"]}, ValidationError, "bad_choice"),
        ({"POWER": ["manual", "manual"]}, ValidationError, "duplicate_kind"),
        ({"POWER": ["manual"]}, ValidationError, "bad_time"),  # as_of judged last
    ]
    for mapping, error, code in requirement_cases:
        with raises_code(error, code) as caught:
            docs.missing_required(store, mapping, as_of="later")
        assert len(str(caught.value)) < 300
    assert audit_count(store) == before
    # Exact boundaries admitted: every kind, retired/lost assets included.
    for index, kind in enumerate(KINDS):
        made = reg(store, "SAW-1", kind, f"FILE-{index}")
        assert made["current"] is True and made["asset_status"] == "retired"
    assert reg(store, "PUMP-1", "other", "LOST-FILE")["asset_status"] == "lost"


def test_cli_document_law(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    opened = Store.open(tmp_path / "kitward.db")
    seed_fleet(opened)
    opened.close()

    def cli(*args: str) -> tuple[int, Any]:
        return run_cli_json(db, capsys, "document", *args)

    code, made = cli(
        "register", "GEN-1", "--kind", "certificate", "--title", "Cert",
        "--reference", "CERT-1", "--expires-at", "2999-01-01T00:00:00Z",
    )
    assert code == 0 and made["current"] is True and made["expired"] is False
    code, listing = cli("list", "--kind", "certificate", "--current-only")
    assert code == 0 and [d["reference"] for d in listing] == ["CERT-1"]
    code, error = cli("list", "--kind", "passport")
    assert (code, error["error"]) == (2, "bad_choice")
    code, error = cli("list", "NOPE-1")
    assert (code, error["error"]) == (1, "asset_not_found")
    code, report = cli("expiring", "--within-days", "30")
    assert code == 0 and report["count"] == 0 and report["expired_count"] == 0
    code, error = cli("expiring", "--within-days", "-1")
    assert (code, error["error"]) == (2, "bad_int")
    with pytest.raises(SystemExit) as exited:  # argparse: unusable input
        cli("expiring", "--within-days", "soon")
    assert exited.value.code == 2
    capsys.readouterr()
    requirements = write_json_file(tmp_path / "req.json", {"POWER": ["certificate", "manual"]})
    code, report = cli("missing", "--requirements-file", requirements)
    assert code == 1 and report["assets_with_gaps"] == 4 and report["compliant_assets"] == 0
    gen1 = next(row for row in report["missing"] if row["asset_code"] == "GEN-1")
    assert gen1["missing"] == [{"kind": "manual", "reason": "absent", "expires_at": None}]
    bad_shape = write_json_file(tmp_path / "req2.json", ["manual"])
    code, error = cli("missing", "--requirements-file", bad_shape)
    assert (code, error["error"]) == (2, "bad_file")
    code, error = cli("missing", "--requirements-file", str(tmp_path / "absent.json"))
    assert (code, error["error"]) == (2, "bad_file")
    duplicate = write_json_file(tmp_path / "req3.json", {"POWER": ["manual", "manual"]})
    code, error = cli("missing", "--requirements-file", duplicate)
    assert (code, error["error"]) == (2, "duplicate_kind")
# fmt: on
