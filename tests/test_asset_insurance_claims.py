"""Insurance claims: incident-date cover, excess, exact settlement."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from conftest import raises_code, seed_fleet
from kitward import asset_insurance_claims as claims
from kitward import insurance
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

UTC = timezone.utc
ACTOR = "tester"


def instant(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


@pytest.fixture()
def fleet(store: Store) -> Store:
    seed_fleet(store)
    insurance.record_policy(
        store,
        ACTOR,
        "GEN-1",
        "Acme Mutual",
        "POL-100",
        125000,
        instant("2026-01-01T00:00:00Z"),
        instant("2027-01-01T00:00:00Z"),
        50000,
    )
    insurance.record_policy(
        store,
        ACTOR,
        "GEN-1",
        "Acme Mutual",
        "POL-101",
        130000,
        instant("2027-01-01T00:00:00Z"),
        instant("2028-01-01T00:00:00Z"),
        25000,
    )
    insurance.record_policy(
        store,
        ACTOR,
        "GEN-2",
        "Acme Mutual",
        "POL-200",
        90000,
        instant("2026-01-01T00:00:00Z"),
        instant("2027-01-01T00:00:00Z"),
        25000,
    )
    return store


def audit_count(store: Store) -> int:
    row = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert row is not None
    return int(row["n"])


def file_gen1(store: Store, **overrides: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "description": "Forklift reversed into the generator",
        "claimed_cents": 200000,
        "incident_at": instant("2026-12-20T10:00:00Z"),
        "filed_at": instant("2027-01-05T09:00:00Z"),
        "reference": "CLM-9001",
    }
    kwargs.update(overrides)
    return claims.file_claim(store, ACTOR, "GEN-1", **kwargs)


def test_file_claim_snapshots_policy_covering_incident(fleet: Store) -> None:
    # Filed after the renewal started, but the incident fell under
    # POL-100, so that policy -- and its 50000 excess -- is claimed on.
    result = file_gen1(fleet)
    assert result["asset_code"] == "GEN-1"
    assert result["depot_code"] == "NORTH"
    assert result["description"] == "Forklift reversed into the generator"
    assert result["claimed_cents"] == 200000
    assert result["incident_at"] == "2026-12-20T10:00:00Z"
    assert result["filed_at"] == "2027-01-05T09:00:00Z"
    assert result["reference"] == "CLM-9001"
    assert result["status"] == "open"
    assert result["filed_by"] == ACTOR
    assert result["approved_cents"] is None
    assert result["payout_cents"] is None
    policy = result["policy"]
    assert policy["insurer"] == "Acme Mutual"
    assert policy["policy_number"] == "POL-100"
    assert policy["premium_cents"] == 125000
    assert policy["excess_cents"] == 50000
    assert policy["starts_at"] == "2026-01-01T00:00:00Z"
    assert policy["ends_at"] == "2027-01-01T00:00:00Z"
    assert policy["audit_id"] > 0
    assert result["id"] > policy["audit_id"]


def test_incident_boundaries_follow_policy_window(fleet: Store) -> None:
    at_start = file_gen1(
        fleet,
        description="New year incident",
        incident_at="2026-01-01T02:00:00+02:00",
        filed_at=instant("2026-01-02T00:00:00Z"),
    )
    assert at_start["incident_at"] == "2026-01-01T00:00:00Z"
    assert at_start["policy"]["policy_number"] == "POL-100"

    # The renewal starts the instant POL-100 ends, so an incident at
    # that instant belongs to POL-101 with its lower excess.
    at_renewal = file_gen1(
        fleet,
        description="Renewal day incident",
        incident_at=instant("2027-01-01T00:00:00Z"),
        filed_at=instant("2027-01-02T00:00:00Z"),
    )
    assert at_renewal["policy"]["policy_number"] == "POL-101"
    assert at_renewal["policy"]["excess_cents"] == 25000

    before = audit_count(fleet)
    with raises_code(StateError, "no_covering_policy"):
        file_gen1(
            fleet,
            description="Before any cover",
            incident_at=instant("2025-12-31T23:59:59Z"),
            filed_at=instant("2026-01-02T00:00:00Z"),
        )
    # An asset with no policy at all has nothing to claim against.
    with raises_code(StateError, "no_covering_policy"):
        claims.file_claim(
            fleet,
            ACTOR,
            "SAW-1",
            "Dropped off the bench",
            10000,
            instant("2026-06-01T00:00:00Z"),
            filed_at=instant("2026-06-02T00:00:00Z"),
        )
    assert audit_count(fleet) == before


def test_duplicate_open_claim_refused_distinct_allowed(fleet: Store) -> None:
    first = file_gen1(fleet)
    before = audit_count(fleet)
    with raises_code(ConflictError, "duplicate_insurance_claim"):
        file_gen1(fleet)
    assert audit_count(fleet) == before

    distinct = file_gen1(fleet, description="Second, separate knock")
    assert distinct["id"] != first["id"]
    # Once the first is settled, the same incident may be filed again
    # as a supplementary claim.
    claims.settle_claim(fleet, ACTOR, first["id"], 200000, at=instant("2027-02-01T00:00:00Z"))
    again = file_gen1(fleet)
    assert again["status"] == "open"


def test_settle_deducts_excess_exactly(fleet: Store) -> None:
    claim = file_gen1(fleet)
    settled = claims.settle_claim(
        fleet,
        ACTOR,
        claim["id"],
        180000,
        note="Repair invoice agreed",
        at=instant("2027-02-01T12:00:00Z"),
    )
    assert settled["status"] == "settled"
    assert settled["approved_cents"] == 180000
    assert settled["excess_applied_cents"] == 50000
    assert settled["payout_cents"] == 130000
    assert settled["unrecovered_cents"] == 70000
    assert settled["settlement_note"] == "Repair invoice agreed"
    assert settled["settled_by"] == ACTOR
    assert settled["settled_at"] == "2027-02-01T12:00:00Z"


def test_settle_approved_below_excess_pays_nothing(fleet: Store) -> None:
    claim = file_gen1(fleet, claimed_cents=40000)
    settled = claims.settle_claim(
        fleet, ACTOR, claim["id"], 40000, at=instant("2027-02-01T00:00:00Z")
    )
    assert settled["status"] == "settled"
    assert settled["approved_cents"] == 40000
    assert settled["excess_applied_cents"] == 40000
    assert settled["payout_cents"] == 0
    assert settled["unrecovered_cents"] == 40000


def test_reject_pays_nothing_and_is_terminal(fleet: Store) -> None:
    claim = file_gen1(fleet)
    rejected = claims.settle_claim(
        fleet,
        ACTOR,
        claim["id"],
        rejected=True,
        note="Wear and tear, not insured damage",
        at=instant("2027-02-01T00:00:00Z"),
    )
    assert rejected["status"] == "rejected"
    assert rejected["approved_cents"] == 0
    assert rejected["excess_applied_cents"] == 0
    assert rejected["payout_cents"] == 0
    assert rejected["unrecovered_cents"] == 200000

    before = audit_count(fleet)
    with raises_code(StateError, "insurance_claim_settled"):
        claims.settle_claim(fleet, ACTOR, claim["id"], 100000, at=instant("2027-02-02T00:00:00Z"))
    assert audit_count(fleet) == before


def test_settle_refusals_write_nothing(fleet: Store) -> None:
    claim = file_gen1(fleet)
    before = audit_count(fleet)
    with raises_code(ValidationError, "approved_exceeds_claimed"):
        claims.settle_claim(fleet, ACTOR, claim["id"], 200001, at=instant("2027-02-01T00:00:00Z"))
    with raises_code(ValidationError, "bad_outcome"):
        claims.settle_claim(fleet, ACTOR, claim["id"], 100, rejected=True)
    with raises_code(ValidationError, "bad_outcome"):
        claims.settle_claim(fleet, ACTOR, claim["id"])
    with raises_code(ValidationError, "bad_money"):
        claims.settle_claim(fleet, ACTOR, claim["id"], -1)
    with raises_code(ValidationError, "bad_money"):
        claims.settle_claim(fleet, ACTOR, claim["id"], 10**30)
    with raises_code(ValidationError, "bad_time"):
        # Settled the second before it was filed.
        claims.settle_claim(fleet, ACTOR, claim["id"], 100000, at=instant("2027-01-05T08:59:59Z"))
    with raises_code(NotFoundError, "insurance_claim_not_found"):
        claims.settle_claim(fleet, ACTOR, 999999, 100)
    with raises_code(ValidationError, "bad_int"):
        claims.settle_claim(fleet, ACTOR, 10**30, 100)
    assert audit_count(fleet) == before
    listed = claims.list_claims(fleet, "GEN-1")
    assert listed["claims"][0]["status"] == "open"


def test_list_claims_filters_and_order(fleet: Store) -> None:
    first = file_gen1(fleet)
    second = claims.file_claim(
        fleet,
        ACTOR,
        "GEN-2",
        "Crushed by a falling pallet",
        100000,
        instant("2026-06-01T00:00:00Z"),
        filed_at=instant("2026-06-03T00:00:00Z"),
    )
    claims.settle_claim(
        fleet, ACTOR, second["id"], rejected=True, at=instant("2026-07-01T00:00:00Z")
    )
    everything = claims.list_claims(fleet)
    assert everything["count"] == 2
    assert everything["unreadable_records"] == 0
    assert [c["id"] for c in everything["claims"]] == [first["id"], second["id"]]

    only_gen2 = claims.list_claims(fleet, "GEN-2")
    assert [c["status"] for c in only_gen2["claims"]] == ["rejected"]
    open_only = claims.list_claims(fleet, status="open")
    assert [c["asset_code"] for c in open_only["claims"]] == ["GEN-1"]

    with raises_code(NotFoundError, "asset_not_found"):
        claims.list_claims(fleet, "NOPE-1")
    with raises_code(ValidationError, "bad_choice"):
        claims.list_claims(fleet, status="pending")


def test_summary_exact_totals_and_by_policy(fleet: Store) -> None:
    settled_claim = file_gen1(fleet)
    claims.settle_claim(
        fleet, ACTOR, settled_claim["id"], 180000, at=instant("2027-02-01T00:00:00Z")
    )
    file_gen1(
        fleet,
        description="Cracked housing",
        claimed_cents=60000,
        incident_at=instant("2026-11-01T00:00:00Z"),
        filed_at=instant("2026-11-03T00:00:00Z"),
    )
    rejected_claim = claims.file_claim(
        fleet,
        ACTOR,
        "GEN-2",
        "Crushed by a falling pallet",
        100000,
        instant("2026-06-01T00:00:00Z"),
        filed_at=instant("2026-06-03T00:00:00Z"),
    )
    claims.settle_claim(
        fleet, ACTOR, rejected_claim["id"], rejected=True, at=instant("2026-07-01T00:00:00Z")
    )

    before = audit_count(fleet)
    summary = claims.claim_summary(fleet)
    assert audit_count(fleet) == before  # read-only
    assert summary["asset_code"] is None
    assert summary["claim_count"] == 3
    assert summary["claimed_cents"] == 360000
    assert summary["approved_cents"] == 180000
    assert summary["excess_applied_cents"] == 50000
    assert summary["payout_cents"] == 130000
    # Resolved shortfall only: 70000 settled + 100000 rejected.
    assert summary["unrecovered_cents"] == 170000
    assert summary["open_claimed_cents"] == 60000
    assert summary["unreadable_records"] == 0
    assert summary["by_status"] == {
        "open": {"count": 1, "claimed_cents": 60000, "approved_cents": 0, "payout_cents": 0},
        "settled": {
            "count": 1,
            "claimed_cents": 200000,
            "approved_cents": 180000,
            "payout_cents": 130000,
        },
        "rejected": {
            "count": 1,
            "claimed_cents": 100000,
            "approved_cents": 0,
            "payout_cents": 0,
        },
    }
    assert summary["by_policy"] == [
        {
            "insurer": "Acme Mutual",
            "policy_number": "POL-100",
            "claim_count": 2,
            "open_count": 1,
            "claimed_cents": 260000,
            "approved_cents": 180000,
            "payout_cents": 130000,
            "open_claimed_cents": 60000,
        },
        {
            "insurer": "Acme Mutual",
            "policy_number": "POL-200",
            "claim_count": 1,
            "open_count": 0,
            "claimed_cents": 100000,
            "approved_cents": 0,
            "payout_cents": 0,
            "open_claimed_cents": 0,
        },
    ]

    only_gen1 = claims.claim_summary(fleet, "GEN-1")
    assert only_gen1["asset_code"] == "GEN-1"
    assert only_gen1["claim_count"] == 2
    assert only_gen1["claimed_cents"] == 260000
    assert [row["policy_number"] for row in only_gen1["by_policy"]] == ["POL-100"]

    empty = claims.claim_summary(fleet, "SAW-1")
    assert empty["claim_count"] == 0
    assert empty["claimed_cents"] == 0
    assert empty["by_policy"] == []


def test_bad_filing_inputs_write_nothing(fleet: Store) -> None:
    before = audit_count(fleet)
    cases: list[tuple[dict[str, Any], str]] = [
        ({"description": "  "}, "blank"),
        ({"claimed_cents": 0}, "bad_money"),
        ({"claimed_cents": -100}, "bad_money"),
        ({"claimed_cents": 10**30}, "bad_money"),
        ({"claimed_cents": True}, "bad_money"),
        ({"incident_at": datetime(2026, 12, 20)}, "bad_time"),  # naive
        ({"incident_at": "2026-12-20"}, "bad_time"),  # no offset
        (
            {"incident_at": instant("2026-12-20T10:00:00Z").replace(microsecond=1)},
            "bad_time",
        ),
        # Filed the second before the incident happened.
        ({"filed_at": instant("2026-12-20T09:59:59Z")}, "bad_time"),
        ({"reference": "x" * 101}, "too_long"),
    ]
    for overrides, code in cases:
        with raises_code(ValidationError, code):
            file_gen1(fleet, **overrides)
    with raises_code(ValidationError, "blank"):
        claims.file_claim(
            fleet,
            " ",
            "GEN-1",
            "Knock",
            100,
            instant("2026-06-01T00:00:00Z"),
            filed_at=instant("2026-06-02T00:00:00Z"),
        )
    with raises_code(NotFoundError, "asset_not_found"):
        claims.file_claim(
            fleet,
            ACTOR,
            "NOPE-1",
            "Knock",
            100,
            instant("2026-06-01T00:00:00Z"),
            filed_at=instant("2026-06-02T00:00:00Z"),
        )
    assert audit_count(fleet) == before


def corrupt_marker(store: Store, asset_id: int, action: str, detail: str) -> int:
    with store.transaction():
        store.audit(ACTOR, action, "asset", asset_id, detail)
    row = store.fetch_one("SELECT MAX(id) AS id FROM audit_log")
    assert row is not None
    return int(row["id"])


def test_unreadable_markers_counted_and_refuse_guesses(fleet: Store) -> None:
    claim = file_gen1(fleet)
    corrupt_id = corrupt_marker(fleet, 2, claims.FILED_ACTION, "not json at all")

    listed = claims.list_claims(fleet)
    assert listed["unreadable_records"] == 1
    assert [c["id"] for c in listed["claims"]] == [claim["id"]]
    summary = claims.claim_summary(fleet)
    assert summary["unreadable_records"] == 1
    assert summary["claimed_cents"] == 200000

    # The corrupt claim itself cannot be settled, and GEN-2 cannot
    # file past its corrupt record; GEN-1 is unaffected.
    with raises_code(StateError, "insurance_claim_corrupt"):
        claims.settle_claim(fleet, ACTOR, corrupt_id, 100)
    with raises_code(StateError, "insurance_claim_corrupt"):
        claims.file_claim(
            fleet,
            ACTOR,
            "GEN-2",
            "Another knock",
            5000,
            instant("2026-06-01T00:00:00Z"),
            filed_at=instant("2026-06-02T00:00:00Z"),
        )
    settled = claims.settle_claim(
        fleet, ACTOR, claim["id"], 200000, at=instant("2027-02-01T00:00:00Z")
    )
    assert settled["payout_cents"] == 150000


def test_unreadable_settlement_blocks_second_settlement(fleet: Store) -> None:
    claim = file_gen1(fleet)
    corrupt_marker(fleet, 1, claims.SETTLED_ACTION, '{"claim_id": "oops"}')
    listed = claims.list_claims(fleet, "GEN-1")
    assert listed["unreadable_records"] == 1
    assert listed["claims"][0]["status"] == "open"
    # The unreadable settlement might already have settled this
    # claim, so settling again refuses rather than paying twice.
    before = audit_count(fleet)
    with raises_code(StateError, "insurance_claim_corrupt"):
        claims.settle_claim(fleet, ACTOR, claim["id"], 200000, at=instant("2027-02-01T00:00:00Z"))
    assert audit_count(fleet) == before
