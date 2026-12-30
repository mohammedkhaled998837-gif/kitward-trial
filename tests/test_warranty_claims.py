"""Warranty claims against the current warranty document."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from conftest import raises_code, seed_fleet
from kitward import asset_documents, warranty_claims
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

UTC = timezone.utc
AT = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


def instant(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


@pytest.fixture()
def fleet(store: Store) -> Store:
    seed_fleet(store)
    asset_documents.register_document(
        store,
        "tester",
        "GEN-1",
        "warranty",
        "Manufacturer warranty",
        "WAR-GEN1-2026",
        expires_at=instant("2027-01-01T00:00:00Z"),
        as_of=AT,
    )
    return store


def open_claim(store: Store, asset: str = "GEN-1", **overrides: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "description": "Alternator failure",
        "claimed_cents": 125_000,
        "at": AT,
    }
    kwargs.update(overrides)
    return warranty_claims.open_claim(store, "tester", asset, **kwargs)


def audit_count(store: Store) -> int:
    row = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert row is not None
    return int(row["n"])


def test_open_claim_snapshots_current_warranty(fleet: Store) -> None:
    claim = open_claim(fleet)
    assert claim["asset_code"] == "GEN-1"
    assert claim["asset_name"] == "Generator 5kW"
    assert claim["category_code"] == "POWER"
    assert claim["depot_code"] == "NORTH"
    assert claim["description"] == "Alternator failure"
    assert claim["claimed_cents"] == 125_000
    assert claim["status"] == "open"
    assert claim["opened_by"] == "tester"
    assert claim["opened_at"] == "2026-06-01T09:00:00Z"
    assert claim["approved_cents"] is None
    assert claim["resolved_by"] is None
    document = claim["warranty_document"]
    assert document["title"] == "Manufacturer warranty"
    assert document["reference"] == "WAR-GEN1-2026"
    assert document["expires_at"] == "2027-01-01T00:00:00Z"
    assert isinstance(document["id"], int)


def test_open_claim_refused_without_warranty_document(fleet: Store) -> None:
    before = audit_count(fleet)
    with raises_code(StateError, "no_current_warranty"):
        open_claim(fleet, "GEN-2")
    assert audit_count(fleet) == before


def test_open_claim_refused_when_warranty_expired_at_claim_instant(fleet: Store) -> None:
    before = audit_count(fleet)
    # Expiring exactly at the claim instant no longer covers it.
    with raises_code(StateError, "no_current_warranty"):
        open_claim(fleet, at=instant("2027-01-01T00:00:00Z"))
    with raises_code(StateError, "no_current_warranty"):
        open_claim(fleet, at=instant("2027-06-01T00:00:00Z"))
    assert audit_count(fleet) == before
    claim = open_claim(fleet, at=instant("2026-12-31T23:59:59Z"))
    assert claim["status"] == "open"


def test_superseded_warranty_does_not_cover_claim(fleet: Store) -> None:
    asset_documents.register_document(
        fleet,
        "tester",
        "GEN-1",
        "warranty",
        "Extended warranty",
        "WAR-GEN1-EXT",
        expires_at=instant("2026-05-01T00:00:00Z"),
        as_of=AT,
    )
    # The current document is expired even though the superseded one
    # would still have covered the claim instant.
    with raises_code(StateError, "no_current_warranty"):
        open_claim(fleet)


def test_warranty_without_expiry_covers_indefinitely(fleet: Store) -> None:
    asset_documents.register_document(
        fleet, "tester", "GEN-2", "warranty", "Lifetime cover", "WAR-GEN2-LIFE", as_of=AT
    )
    claim = open_claim(fleet, "GEN-2", at=instant("2040-01-01T00:00:00Z"))
    assert claim["warranty_document"]["expires_at"] is None


def test_duplicate_open_claim_refused_but_distinct_claim_allowed(fleet: Store) -> None:
    open_claim(fleet)
    before = audit_count(fleet)
    with raises_code(ConflictError, "duplicate_warranty_claim"):
        open_claim(fleet)
    assert audit_count(fleet) == before
    other = open_claim(fleet, description="Starter motor failure")
    assert other["status"] == "open"
    assert warranty_claims.list_claims(fleet, "GEN-1")["count"] == 2


def test_resolve_approved_exact_amount_and_terminal(fleet: Store) -> None:
    claim = open_claim(fleet)
    resolved = warranty_claims.resolve_claim(
        fleet,
        "adjuster",
        claim["id"],
        100_000,
        note="Parts covered, labour excluded",
        at=instant("2026-06-15T10:00:00Z"),
    )
    assert resolved["status"] == "approved"
    assert resolved["approved_cents"] == 100_000
    assert resolved["claimed_cents"] == 125_000
    assert resolved["resolution_note"] == "Parts covered, labour excluded"
    assert resolved["resolved_by"] == "adjuster"
    assert resolved["resolved_at"] == "2026-06-15T10:00:00Z"
    before = audit_count(fleet)
    with raises_code(StateError, "warranty_claim_resolved"):
        warranty_claims.resolve_claim(fleet, "adjuster", claim["id"], rejected=True)
    assert audit_count(fleet) == before


def test_resolve_rejected_pays_nothing(fleet: Store) -> None:
    claim = open_claim(fleet)
    resolved = warranty_claims.resolve_claim(
        fleet, "adjuster", claim["id"], rejected=True, note="Wear and tear", at=AT
    )
    assert resolved["status"] == "rejected"
    assert resolved["approved_cents"] == 0
    assert resolved["resolution_note"] == "Wear and tear"


def test_resolve_approved_at_full_claim_and_zero(fleet: Store) -> None:
    full = open_claim(fleet)
    resolved = warranty_claims.resolve_claim(fleet, "adjuster", full["id"], 125_000, at=AT)
    assert resolved["approved_cents"] == 125_000
    zero = open_claim(fleet, description="Cosmetic damage", claimed_cents=5_000)
    resolved_zero = warranty_claims.resolve_claim(fleet, "adjuster", zero["id"], 0, at=AT)
    assert resolved_zero["status"] == "approved"
    assert resolved_zero["approved_cents"] == 0


def test_resolve_refusals_write_nothing(fleet: Store) -> None:
    claim = open_claim(fleet)
    before = audit_count(fleet)
    with raises_code(ValidationError, "approved_exceeds_claimed"):
        warranty_claims.resolve_claim(fleet, "adjuster", claim["id"], 125_001, at=AT)
    with raises_code(ValidationError, "bad_outcome"):
        warranty_claims.resolve_claim(fleet, "adjuster", claim["id"], 1, rejected=True, at=AT)
    with raises_code(ValidationError, "bad_outcome"):
        warranty_claims.resolve_claim(fleet, "adjuster", claim["id"], at=AT)
    with raises_code(ValidationError, "bad_time"):
        warranty_claims.resolve_claim(
            fleet, "adjuster", claim["id"], 1, at=instant("2026-06-01T08:59:59Z")
        )
    with raises_code(NotFoundError, "warranty_claim_not_found"):
        warranty_claims.resolve_claim(fleet, "adjuster", 999_999, 1, at=AT)
    with raises_code(ValidationError, "bad_int"):
        warranty_claims.resolve_claim(fleet, "adjuster", 10**30, 1, at=AT)
    assert audit_count(fleet) == before
    assert warranty_claims.list_claims(fleet, status="open")["count"] == 1


def test_list_claims_filters_and_unknown_asset(fleet: Store) -> None:
    first = open_claim(fleet)
    open_claim(fleet, description="Starter motor failure", claimed_cents=40_000)
    warranty_claims.resolve_claim(fleet, "adjuster", first["id"], 100_000, at=AT)
    all_claims = warranty_claims.list_claims(fleet)
    assert all_claims["count"] == 2
    assert [c["description"] for c in all_claims["claims"]] == [
        "Alternator failure",
        "Starter motor failure",
    ]
    assert all_claims["unreadable_records"] == 0
    open_only = warranty_claims.list_claims(fleet, "GEN-1", status="open")
    assert [c["claimed_cents"] for c in open_only["claims"]] == [40_000]
    assert warranty_claims.list_claims(fleet, "GEN-2")["count"] == 0
    with raises_code(NotFoundError, "asset_not_found"):
        warranty_claims.list_claims(fleet, "NOPE-1")
    with raises_code(ValidationError, "bad_choice"):
        warranty_claims.list_claims(fleet, status="pending")


def test_claim_summary_exact_totals(fleet: Store) -> None:
    approved = open_claim(fleet)
    warranty_claims.resolve_claim(fleet, "adjuster", approved["id"], 100_000, at=AT)
    rejected = open_claim(fleet, description="Starter motor failure", claimed_cents=40_000)
    warranty_claims.resolve_claim(fleet, "adjuster", rejected["id"], rejected=True, at=AT)
    open_claim(fleet, description="Fuel pump failure", claimed_cents=60_000)
    summary = warranty_claims.claim_summary(fleet)
    assert summary["asset_code"] is None
    assert summary["claim_count"] == 3
    assert summary["claimed_cents"] == 225_000
    assert summary["approved_cents"] == 100_000
    assert summary["open_claimed_cents"] == 60_000
    assert summary["by_status"] == {
        "open": {"count": 1, "claimed_cents": 60_000, "approved_cents": 0},
        "approved": {"count": 1, "claimed_cents": 125_000, "approved_cents": 100_000},
        "rejected": {"count": 1, "claimed_cents": 40_000, "approved_cents": 0},
    }
    assert summary["unreadable_records"] == 0
    per_asset = warranty_claims.claim_summary(fleet, "GEN-1")
    assert per_asset["asset_code"] == "GEN-1"
    assert per_asset["claimed_cents"] == 225_000
    empty = warranty_claims.claim_summary(fleet, "GEN-2")
    assert empty["claim_count"] == 0
    assert empty["claimed_cents"] == 0


def test_open_claim_bad_inputs_write_nothing(fleet: Store) -> None:
    before = audit_count(fleet)
    with raises_code(ValidationError, "blank"):
        open_claim(fleet, description="  ")
    with raises_code(ValidationError, "bad_int"):
        open_claim(fleet, claimed_cents=0)
    with raises_code(ValidationError, "bad_int"):
        open_claim(fleet, claimed_cents=-1)
    with raises_code(ValidationError, "bad_money"):
        open_claim(fleet, claimed_cents=10**30)
    with raises_code(ValidationError, "bad_time"):
        open_claim(fleet, at=datetime(2026, 6, 1, 9, 0))
    with raises_code(ValidationError, "bad_time"):
        open_claim(fleet, at=datetime(2026, 6, 1, 9, 0, 0, 500, tzinfo=UTC))
    with raises_code(NotFoundError, "asset_not_found"):
        open_claim(fleet, "NOPE-1")
    assert audit_count(fleet) == before


def test_corrupt_marker_counted_and_never_resolved(fleet: Store) -> None:
    with fleet.transaction() as conn:
        conn.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES ('tester', ?, 'asset', 1, 'not json', '2026-06-01T09:00:00Z')",
            (warranty_claims.OPENED_ACTION,),
        )
        claim_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    listing = warranty_claims.list_claims(fleet)
    assert listing["count"] == 0
    assert listing["unreadable_records"] == 1
    assert warranty_claims.claim_summary(fleet)["unreadable_records"] == 1
    with raises_code(StateError, "warranty_claim_corrupt"):
        warranty_claims.resolve_claim(fleet, "adjuster", claim_id, 1, at=AT)
