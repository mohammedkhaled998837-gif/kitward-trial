from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest

from conftest import audit_actions, charges_for
from kitward.claims import (
    approve_claim,
    assess_claim,
    claim_summary,
    get_claim,
    list_claims,
    open_claim,
    reject_claim,
    settle_claim,
)
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

UTC = timezone.utc
NOW = "2026-01-01T00:00:00Z"


def seed_rental(store: Store, suffix: str, asset_codes: tuple[str, ...]) -> int:
    """Depot, category, assets, customer, reservation with lines, rental."""
    with store.transaction():
        depot = store.connection.execute(
            "INSERT INTO depots(code, name, created_at) VALUES (?, ?, ?)",
            (f"DEP-{suffix}", "Depot", NOW),
        )
        category = store.connection.execute(
            "INSERT INTO categories(code, name, created_at) VALUES (?, ?, ?)",
            (f"CAT-{suffix}", "Category", NOW),
        )
        asset_ids = []
        for code in asset_codes:
            asset = store.connection.execute(
                "INSERT INTO assets(code, name, category_id, depot_id, "
                "daily_rate_cents, deposit_cents, replacement_cents, created_at) "
                "VALUES (?, ?, ?, ?, 10000, 50000, 200000, ?)",
                (code, code, category.lastrowid, depot.lastrowid, NOW),
            )
            asset_ids.append(int(asset.lastrowid or 0))
        customer = store.connection.execute(
            "INSERT INTO customers(code, name, created_at) VALUES (?, ?, ?)",
            (f"CUST-{suffix}", "Customer", NOW),
        )
        reservation = store.connection.execute(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, "
            "created_at) VALUES (?, '2026-01-05T09:00:00Z', '2026-01-08T09:00:00Z', "
            "'fulfilled', ?)",
            (customer.lastrowid, NOW),
        )
        for asset_id in asset_ids:
            store.connection.execute(
                "INSERT INTO reservation_lines(reservation_id, asset_id, "
                "daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 50000)",
                (reservation.lastrowid, asset_id),
            )
        rental = store.connection.execute(
            "INSERT INTO rentals(reservation_id, checked_out_at, due_at, status, "
            "created_at) VALUES (?, '2026-01-05T09:00:00Z', '2026-01-08T09:00:00Z', "
            "'returned', ?)",
            (reservation.lastrowid, NOW),
        )
    return int(rental.lastrowid or 0)


@pytest.fixture()
def rental_id(store: Store) -> int:
    return seed_rental(store, "A", ("GEN-1", "DRILL-1"))


def approved_claim(store: Store, actor: str, rental: int, assessed: int) -> int:
    claim = open_claim(store, actor, rental, "GEN-1", 80_000, insurer="Acme Mutual")
    assess_claim(store, actor, int(claim["id"]), assessed)
    approve_claim(store, actor, int(claim["id"]))
    return int(claim["id"])


def test_migration_four_creates_claims_with_constraints(store: Store) -> None:
    versions = {
        int(row["version"]) for row in store.fetch_all("SELECT version FROM schema_migrations")
    }
    assert 4 in versions
    with pytest.raises(sqlite3.IntegrityError), store.transaction():
        store.connection.execute(
            "INSERT INTO claims(rental_id, asset_id, status, claimed_cents, "
            "created_at) VALUES (1, 1, 'pending', 100, ?)",
            (NOW,),
        )


def test_open_claim_records_fields_and_audit(store: Store, actor: str, rental_id: int) -> None:
    claim = open_claim(
        store,
        actor,
        rental_id,
        "GEN-1",
        80_000,
        insurer="Acme Mutual",
        policy_ref="POL-9",
        note="cracked housing",
    )
    assert claim["status"] == "open"
    assert claim["rental_id"] == rental_id
    assert claim["asset_code"] == "GEN-1"
    assert claim["customer_code"] == "CUST-A"
    assert claim["claimed_cents"] == 80_000
    assert claim["assessed_cents"] is None
    assert claim["insurer"] == "Acme Mutual"
    assert claim["policy_ref"] == "POL-9"
    assert claim["note"] == "cracked housing"
    assert claim["settled_at"] is None
    assert audit_actions(store, "claim", int(claim["id"])) == ["claim.open"]


def test_open_claim_refuses_asset_not_on_rental(store: Store, actor: str, rental_id: int) -> None:
    seed_rental(store, "B", ("SAW-1",))
    with pytest.raises(ConflictError) as caught:
        open_claim(store, actor, rental_id, "SAW-1", 10_000)
    assert caught.value.code == "asset_not_on_rental"
    assert list_claims(store) == []


def test_open_claim_refuses_unknown_rental_and_asset(
    store: Store, actor: str, rental_id: int
) -> None:
    with pytest.raises(NotFoundError):
        open_claim(store, actor, 999, "GEN-1", 10_000)
    with pytest.raises(NotFoundError):
        open_claim(store, actor, rental_id, "NOPE-1", 10_000)


def test_open_claim_refuses_non_positive_or_fractional_amount(
    store: Store, actor: str, rental_id: int
) -> None:
    for bad in (0, -500):
        with pytest.raises(ValidationError) as caught:
            open_claim(store, actor, rental_id, "GEN-1", bad)
        assert caught.value.code == "bad_money"
    with pytest.raises(ValidationError):
        open_claim(store, actor, rental_id, "GEN-1", True)  # type: ignore[arg-type]


def test_duplicate_active_claim_refused_until_finished(
    store: Store, actor: str, rental_id: int
) -> None:
    first = open_claim(store, actor, rental_id, "GEN-1", 80_000)
    with pytest.raises(ConflictError) as caught:
        open_claim(store, actor, rental_id, "GEN-1", 5_000)
    assert caught.value.code == "duplicate_claim"
    assess_claim(store, actor, int(first["id"]), 60_000)
    with pytest.raises(ConflictError):
        open_claim(store, actor, rental_id, "GEN-1", 5_000)
    # A different asset on the same rental is a different claim.
    other = open_claim(store, actor, rental_id, "DRILL-1", 5_000)
    assert other["status"] == "open"
    # Once rejected, a fresh claim for the same asset may open.
    reject_claim(store, actor, int(first["id"]), reason="wear and tear")
    fresh = open_claim(store, actor, rental_id, "GEN-1", 7_500)
    assert fresh["status"] == "open"
    assert fresh["claimed_cents"] == 7_500


def test_full_lifecycle_settles_exact_credit(store: Store, actor: str, rental_id: int) -> None:
    claim_id = approved_claim(store, actor, rental_id, 62_500)
    settled = settle_claim(
        store, actor, claim_id, settled_at=datetime(2026, 2, 1, 12, 0, tzinfo=UTC)
    )
    assert settled["status"] == "settled"
    assert settled["settled_at"] == "2026-02-01T12:00:00Z"
    charge = settled["settlement_charge"]
    assert charge["kind"] == "damage"
    assert charge["amount_cents"] == -62_500
    assert charge["note"] == f"claim {claim_id} insurer settlement"
    assert charges_for(store, rental_id) == [
        {
            "kind": "damage",
            "amount_cents": -62_500,
            "note": f"claim {claim_id} insurer settlement",
        }
    ]
    assert audit_actions(store, "claim", claim_id) == [
        "claim.open",
        "claim.assess",
        "claim.approve",
        "claim.settle",
    ]


def test_zero_assessment_settles_without_charge(store: Store, actor: str, rental_id: int) -> None:
    claim_id = approved_claim(store, actor, rental_id, 0)
    settled = settle_claim(store, actor, claim_id)
    assert settled["status"] == "settled"
    assert settled["settlement_charge"] is None
    assert settled["settled_at"] is not None
    assert charges_for(store, rental_id) == []


def test_assessment_may_exceed_claimed_amount(store: Store, actor: str, rental_id: int) -> None:
    claim = open_claim(store, actor, rental_id, "GEN-1", 10_000)
    assessed = assess_claim(store, actor, int(claim["id"]), 12_345)
    assert assessed["assessed_cents"] == 12_345


def test_reject_appends_reason_and_posts_nothing(store: Store, actor: str, rental_id: int) -> None:
    claim = open_claim(store, actor, rental_id, "GEN-1", 80_000, note="bent frame")
    rejected = reject_claim(store, actor, int(claim["id"]), reason="pre-existing")
    assert rejected["status"] == "rejected"
    assert rejected["note"] == "bent frame (rejected: pre-existing)"
    assert charges_for(store, rental_id) == []
    assert audit_actions(store, "claim", int(claim["id"])) == ["claim.open", "claim.reject"]


@pytest.mark.parametrize(
    "setup,action",
    [
        ("open", "approve"),
        ("open", "settle"),
        ("assessed", "assess"),
        ("assessed", "settle"),
        ("approved", "assess"),
        ("approved", "approve"),
        ("approved", "reject"),
        ("settled", "assess"),
        ("settled", "reject"),
        ("settled", "settle"),
        ("rejected", "assess"),
        ("rejected", "approve"),
        ("rejected", "settle"),
    ],
)
def test_illegal_transitions_refused(
    store: Store, actor: str, rental_id: int, setup: str, action: str
) -> None:
    claim = open_claim(store, actor, rental_id, "GEN-1", 80_000)
    claim_id = int(claim["id"])
    if setup in ("assessed", "approved", "settled"):
        assess_claim(store, actor, claim_id, 50_000)
    if setup in ("approved", "settled"):
        approve_claim(store, actor, claim_id)
    if setup == "settled":
        settle_claim(store, actor, claim_id)
    if setup == "rejected":
        reject_claim(store, actor, claim_id)
    moves = {
        "assess": lambda: assess_claim(store, actor, claim_id, 1_000),
        "approve": lambda: approve_claim(store, actor, claim_id),
        "reject": lambda: reject_claim(store, actor, claim_id),
        "settle": lambda: settle_claim(store, actor, claim_id),
    }
    with pytest.raises(StateError) as caught:
        moves[action]()
    assert caught.value.code == "bad_transition"
    assert get_claim(store, claim_id)["status"] == setup
    # A refused second settle never posts a second credit.
    expected = 1 if setup == "settled" else 0
    assert len(charges_for(store, rental_id)) == expected


def test_unknown_claim_refused_everywhere(store: Store, actor: str) -> None:
    for move in (
        lambda: get_claim(store, 999),
        lambda: assess_claim(store, actor, 999, 1_000),
        lambda: approve_claim(store, actor, 999),
        lambda: reject_claim(store, actor, 999),
        lambda: settle_claim(store, actor, 999),
    ):
        with pytest.raises(NotFoundError):
            move()


def test_blank_actor_and_naive_settled_at_refused(store: Store, actor: str, rental_id: int) -> None:
    with pytest.raises(ValidationError):
        open_claim(store, "  ", rental_id, "GEN-1", 10_000)
    claim_id = approved_claim(store, actor, rental_id, 50_000)
    with pytest.raises(ValidationError) as caught:
        settle_claim(store, actor, claim_id, settled_at=datetime(2026, 2, 1, 12, 0))
    assert caught.value.code == "bad_time"
    assert get_claim(store, claim_id)["status"] == "approved"
    assert charges_for(store, rental_id) == []


def test_list_claims_filters(store: Store, actor: str, rental_id: int) -> None:
    other_rental = seed_rental(store, "B", ("SAW-1",))
    first = open_claim(store, actor, rental_id, "GEN-1", 80_000)
    open_claim(store, actor, rental_id, "DRILL-1", 5_000)
    open_claim(store, actor, other_rental, "SAW-1", 9_000)
    assess_claim(store, actor, int(first["id"]), 60_000)
    assert len(list_claims(store)) == 3
    assert [c["asset_code"] for c in list_claims(store, rental_id=rental_id)] == [
        "GEN-1",
        "DRILL-1",
    ]
    assessed = list_claims(store, status="assessed")
    assert [c["id"] for c in assessed] == [first["id"]]
    assert list_claims(store, rental_id=999) == []
    with pytest.raises(ValidationError):
        list_claims(store, status="pending")


def test_claim_summary_counts_and_amounts(store: Store, actor: str, rental_id: int) -> None:
    empty = claim_summary(store)
    assert empty["total_count"] == 0
    assert empty["by_status"]["open"] == {
        "count": 0,
        "claimed_cents": 0,
        "assessed_cents": 0,
    }
    settled_id = approved_claim(store, actor, rental_id, 62_500)
    settle_claim(store, actor, settled_id)
    open_claim(store, actor, rental_id, "DRILL-1", 5_000)
    rejected = open_claim(store, actor, rental_id, "GEN-1", 20_000)
    reject_claim(store, actor, int(rejected["id"]))
    summary = claim_summary(store)
    assert summary["total_count"] == 3
    assert summary["total_claimed_cents"] == 80_000 + 5_000 + 20_000
    assert summary["total_assessed_cents"] == 62_500
    assert summary["settled_cents"] == 62_500
    assert summary["by_status"]["settled"] == {
        "count": 1,
        "claimed_cents": 80_000,
        "assessed_cents": 62_500,
    }
    assert summary["by_status"]["open"]["count"] == 1
    assert summary["by_status"]["rejected"]["count"] == 1
    assert summary["by_status"]["approved"]["count"] == 0


def test_huge_amounts_and_ids_are_typed_refusals(store: Store, actor: str, rental_id: int) -> None:
    with pytest.raises(ValidationError) as caught:
        open_claim(store, actor, rental_id, "GEN-1", 10**30)
    assert caught.value.code == "bad_money"
    claim = open_claim(store, actor, rental_id, "GEN-1", 80_000)
    with pytest.raises(ValidationError) as caught:
        assess_claim(store, actor, int(claim["id"]), 10**30)
    assert caught.value.code == "bad_money"
    assert get_claim(store, int(claim["id"]))["status"] == "open"
    huge = 10**30
    for call in (
        lambda: open_claim(store, actor, huge, "GEN-1", 100),
        lambda: assess_claim(store, actor, huge, 100),
        lambda: approve_claim(store, actor, huge),
        lambda: reject_claim(store, actor, huge),
        lambda: settle_claim(store, actor, huge),
        lambda: get_claim(store, huge),
        lambda: list_claims(store, rental_id=huge),
    ):
        with pytest.raises(ValidationError) as caught:
            call()
        assert caught.value.code == "bad_int"


def test_assessed_amount_above_storage_cap_refused_at_assessment(
    store: Store, actor: str, rental_id: int
) -> None:
    claim = open_claim(store, actor, rental_id, "GEN-1", 80_000)
    with pytest.raises(ValidationError) as caught:
        assess_claim(store, actor, int(claim["id"]), 10**14 + 1)
    assert caught.value.code == "bad_money"
    assert get_claim(store, int(claim["id"]))["status"] == "open"


def test_fractional_settled_at_is_refused_not_truncated(
    store: Store, actor: str, rental_id: int
) -> None:
    claim_id = approved_claim(store, actor, rental_id, 10_000)
    fractional = datetime(2026, 2, 1, 12, 0, 0, 500000, tzinfo=UTC)
    with pytest.raises(ValidationError) as caught:
        settle_claim(store, actor, claim_id, settled_at=fractional)
    assert caught.value.code == "bad_time"
    assert get_claim(store, claim_id)["status"] == "approved"
    assert charges_for(store, rental_id) == []


def test_absurd_digit_counts_are_typed_not_raw(store: Store, actor: str, rental_id: int) -> None:
    absurd = 10**5000
    for call in (
        lambda: open_claim(store, actor, absurd, "GEN-1", 1000),
        lambda: open_claim(store, actor, rental_id, "GEN-1", -absurd),
        lambda: open_claim(store, actor, rental_id, "GEN-1", absurd),
        lambda: get_claim(store, absurd),
    ):
        with pytest.raises(ValidationError):
            call()
    claim = open_claim(store, actor, rental_id, "GEN-1", 1000)
    with pytest.raises(ValidationError):
        assess_claim(store, actor, int(claim["id"]), -absurd)
    assert get_claim(store, int(claim["id"]))["status"] == "open"
