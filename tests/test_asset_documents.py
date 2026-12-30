"""Asset documents register: registration, expiry and required paperwork."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from conftest import insert_asset, insert_category, insert_depot, raises_code, seed_fleet
from kitward import asset_documents, registry
from kitward.errors import ConflictError, NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
AS_OF = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


def instant(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


@pytest.fixture()
def fleet(store: Store) -> Store:
    seed_fleet(store)
    return store


def register(store: Store, asset: str = "GEN-1", **overrides: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "kind": "certificate",
        "title": "Safety certificate 2026",
        "reference": "CERT-2026-001",
        "expires_at": instant("2027-01-01T00:00:00Z"),
        "as_of": AS_OF,
    }
    kwargs.update(overrides)
    return asset_documents.register_document(store, "tester", asset, **kwargs)


def audit_count(store: Store) -> int:
    row = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert row is not None
    return int(row["n"])


def test_register_returns_current_document_with_expiry(fleet: Store) -> None:
    document = register(fleet)
    assert document["asset_code"] == "GEN-1"
    assert document["asset_name"] == "Generator 5kW"
    assert document["asset_status"] == "available"
    assert document["category_code"] == "POWER"
    assert document["depot_code"] == "NORTH"
    assert document["kind"] == "certificate"
    assert document["title"] == "Safety certificate 2026"
    assert document["reference"] == "CERT-2026-001"
    assert document["expires_at"] == "2027-01-01T00:00:00Z"
    assert document["registered_by"] == "tester"
    assert document["readable"] is True
    assert document["current"] is True
    assert document["expired"] is False
    # 2026-06-01 09:00 to 2027-01-01 00:00 is 213 whole days.
    assert document["days_to_expiry"] == 213


def test_register_without_expiry_never_expires(fleet: Store) -> None:
    document = register(
        fleet, kind="manual", title="Operator manual", reference="MAN-GEN5", expires_at=None
    )
    assert document["expires_at"] is None
    assert document["expired"] is False
    assert document["days_to_expiry"] is None


def test_register_accepts_iso_text_with_offset(fleet: Store) -> None:
    document = register(fleet, expires_at="2027-01-01T02:00:00+02:00")
    assert document["expires_at"] == "2027-01-01T00:00:00Z"


def test_renewal_supersedes_previous_document(fleet: Store) -> None:
    register(fleet, expires_at=instant("2026-07-01T00:00:00Z"))
    renewed = register(
        fleet,
        title="Safety certificate 2027",
        reference="CERT-2027-001",
        expires_at=instant("2027-07-01T00:00:00Z"),
    )
    assert renewed["current"] is True
    documents = asset_documents.list_documents(fleet, "GEN-1", as_of=AS_OF)
    assert [document["reference"] for document in documents] == ["CERT-2026-001", "CERT-2027-001"]
    assert [document["current"] for document in documents] == [False, True]
    current = asset_documents.list_documents(fleet, "GEN-1", current_only=True, as_of=AS_OF)
    assert [document["reference"] for document in current] == ["CERT-2027-001"]


def test_duplicate_reference_refused_and_writes_nothing(fleet: Store) -> None:
    register(fleet)
    before = audit_count(fleet)
    with raises_code(ConflictError, "duplicate_document"):
        register(fleet, title="Same paper filed twice")
    assert audit_count(fleet) == before
    # The same reference on another asset, or another kind, is fine.
    register(fleet, asset="GEN-2")
    register(fleet, kind="warranty", title="Warranty card")


def test_register_refusals(fleet: Store) -> None:
    before = audit_count(fleet)
    with raises_code(NotFoundError, "asset_not_found"):
        register(fleet, asset="NOPE-1")
    with raises_code(ValidationError, "bad_choice"):
        register(fleet, kind="certifcate")
    with raises_code(ValidationError, "blank"):
        register(fleet, title="  ")
    with raises_code(ValidationError, "blank"):
        register(fleet, reference="")
    with raises_code(ValidationError, "bad_time"):
        register(fleet, expires_at=datetime(2027, 1, 1))  # naive
    with raises_code(ValidationError, "bad_time"):
        register(fleet, expires_at="next January")
    with raises_code(ValidationError, "blank"):
        asset_documents.register_document(fleet, " ", "GEN-1", "manual", "Manual", "MAN-1")
    assert audit_count(fleet) == before


def test_already_expired_document_registers_and_flags(fleet: Store) -> None:
    document = register(fleet, expires_at=instant("2026-05-01T00:00:00Z"))
    assert document["expired"] is True
    assert document["days_to_expiry"] == -32


def test_expiry_exactly_at_as_of_is_expired(fleet: Store) -> None:
    document = register(fleet, expires_at=AS_OF)
    assert document["expired"] is True
    assert document["days_to_expiry"] == 0


def test_list_documents_filters(fleet: Store) -> None:
    register(fleet)
    register(fleet, kind="manual", title="Operator manual", reference="MAN-GEN5", expires_at=None)
    register(fleet, asset="DRILL-1", reference="CERT-DRILL-1")
    assert len(asset_documents.list_documents(fleet, as_of=AS_OF)) == 3
    assert len(asset_documents.list_documents(fleet, "GEN-1", as_of=AS_OF)) == 2
    manuals = asset_documents.list_documents(fleet, kind="manual", as_of=AS_OF)
    assert [document["asset_code"] for document in manuals] == ["GEN-1"]
    with raises_code(NotFoundError, "asset_not_found"):
        asset_documents.list_documents(fleet, "NOPE-1")
    with raises_code(ValidationError, "bad_choice"):
        asset_documents.list_documents(fleet, kind="passport")


def test_unreadable_marker_surfaces_and_satisfies_nothing(fleet: Store) -> None:
    with fleet.transaction():
        fleet.audit("tester", asset_documents.REGISTERED_ACTION, "asset", 1, "not json")
    documents = asset_documents.list_documents(fleet, "GEN-1", as_of=AS_OF)
    assert len(documents) == 1
    assert documents[0]["readable"] is False
    assert documents[0]["kind"] is None
    assert documents[0]["current"] is False
    report = asset_documents.missing_required(fleet, {"POWER": ["certificate"]}, as_of=AS_OF)
    gen1 = next(row for row in report["missing"] if row["asset_code"] == "GEN-1")
    assert gen1["missing"] == [{"kind": "certificate", "reason": "absent", "expires_at": None}]


def test_expiring_documents_window_and_order(fleet: Store) -> None:
    register(fleet, expires_at=instant("2026-06-20T00:00:00Z"))  # within 30 days
    register(
        fleet, asset="GEN-2", reference="CERT-GEN2", expires_at=instant("2026-05-15T00:00:00Z")
    )
    register(
        fleet, asset="DRILL-1", reference="CERT-DRILL", expires_at=instant("2027-06-01T00:00:00Z")
    )
    register(
        fleet,
        asset="SAW-1",
        kind="manual",
        title="Saw manual",
        reference="MAN-SAW",
        expires_at=None,
    )
    report = asset_documents.expiring_documents(fleet, within_days=30, as_of=AS_OF)
    assert report["as_of"] == "2026-06-01T09:00:00Z"
    assert report["within_days"] == 30
    assert report["count"] == 2
    assert report["expired_count"] == 1
    assert [(d["asset_code"], d["expired"]) for d in report["documents"]] == [
        ("GEN-2", True),
        ("GEN-1", False),
    ]
    # A zero window still catches the already-expired document.
    report = asset_documents.expiring_documents(fleet, within_days=0, as_of=AS_OF)
    assert [d["asset_code"] for d in report["documents"]] == ["GEN-2"]


def test_expiring_ignores_superseded_and_retired(fleet: Store) -> None:
    register(fleet, expires_at=instant("2026-06-10T00:00:00Z"))
    register(fleet, reference="CERT-2027-001", expires_at=instant("2027-06-10T00:00:00Z"))
    register(fleet, asset="SAW-1", reference="CERT-SAW", expires_at=instant("2026-06-10T00:00:00Z"))
    registry.set_asset_status(fleet, "tester", "SAW-1", "retired")
    report = asset_documents.expiring_documents(fleet, within_days=30, as_of=AS_OF)
    assert report["count"] == 0
    with raises_code(ValidationError, "bad_int"):
        asset_documents.expiring_documents(fleet, within_days=-1)
    with raises_code(ValidationError, "bad_int"):
        asset_documents.expiring_documents(fleet, within_days=True)  # type: ignore[arg-type]


def test_missing_required_absent_expired_and_compliant(fleet: Store) -> None:
    register(fleet, kind="manual", title="Operator manual", reference="MAN-GEN5", expires_at=None)
    register(fleet)  # GEN-1 fully documented
    register(
        fleet, asset="GEN-2", reference="CERT-GEN2", expires_at=instant("2026-01-01T00:00:00Z")
    )
    register(
        fleet, asset="GEN-2", kind="manual", title="Manual", reference="MAN-GEN9", expires_at=None
    )
    # DRILL-1 and SAW-1 have nothing.
    report = asset_documents.missing_required(
        fleet, {"POWER": ["certificate", "manual"]}, as_of=AS_OF
    )
    assert report["requirements"] == {"POWER": ["certificate", "manual"]}
    assert report["checked_assets"] == 4
    assert report["compliant_assets"] == 1
    assert report["assets_with_gaps"] == 3
    by_asset = {row["asset_code"]: row["missing"] for row in report["missing"]}
    assert by_asset["GEN-2"] == [
        {"kind": "certificate", "reason": "expired", "expires_at": "2026-01-01T00:00:00Z"}
    ]
    assert by_asset["DRILL-1"] == [
        {"kind": "certificate", "reason": "absent", "expires_at": None},
        {"kind": "manual", "reason": "absent", "expires_at": None},
    ]
    assert by_asset["SAW-1"] == by_asset["DRILL-1"]


def test_missing_required_excludes_retired_and_unmapped(fleet: Store) -> None:
    registry.set_asset_status(fleet, "tester", "SAW-1", "lost")
    report = asset_documents.missing_required(fleet, {"POWER": ["insurance"]}, as_of=AS_OF)
    assert report["checked_assets"] == 3
    assert [row["asset_code"] for row in report["missing"]] == ["DRILL-1", "GEN-1", "GEN-2"]
    empty = asset_documents.missing_required(fleet, {}, as_of=AS_OF)
    assert empty["checked_assets"] == 0
    assert empty["missing"] == []


def test_missing_required_per_category(store: Store) -> None:
    with store.transaction():
        depot = insert_depot(store, "NORTH")
        power = insert_category(store, "POWER")
        lift = insert_category(store, "LIFT")
        insert_asset(store, "GEN-1", depot, power)
        insert_asset(store, "CRANE-1", depot, lift)
    asset_documents.register_document(
        store,
        "tester",
        "CRANE-1",
        "registration",
        "Crane registration",
        "REG-CRANE-1",
        as_of=AS_OF,
    )
    report = asset_documents.missing_required(
        store, {"POWER": ["manual"], "LIFT": ["registration", "insurance"]}, as_of=AS_OF
    )
    assert report["checked_assets"] == 2
    by_asset = {row["asset_code"]: row["missing"] for row in report["missing"]}
    assert by_asset == {
        "CRANE-1": [{"kind": "insurance", "reason": "absent", "expires_at": None}],
        "GEN-1": [{"kind": "manual", "reason": "absent", "expires_at": None}],
    }


def test_missing_required_validation(fleet: Store) -> None:
    with raises_code(NotFoundError, "category_not_found"):
        asset_documents.missing_required(fleet, {"POWERR": ["manual"]})
    with raises_code(ValidationError, "bad_choice"):
        asset_documents.missing_required(fleet, {"POWER": ["passport"]})
    with raises_code(ValidationError, "duplicate_kind"):
        asset_documents.missing_required(fleet, {"POWER": ["manual", "manual"]})
    with raises_code(ValidationError, "bad_requirements"):
        asset_documents.missing_required(fleet, {"POWER": "manual"})  # type: ignore[dict-item]
    with raises_code(ValidationError, "bad_requirements"):
        asset_documents.missing_required(fleet, ["manual"])  # type: ignore[arg-type]


def test_reads_write_nothing(fleet: Store) -> None:
    register(fleet)
    before = audit_count(fleet)
    asset_documents.list_documents(fleet, as_of=AS_OF)
    asset_documents.expiring_documents(fleet, as_of=AS_OF)
    asset_documents.missing_required(fleet, {"POWER": ["certificate"]}, as_of=AS_OF)
    assert audit_count(fleet) == before
