"""Property tests for damage-claim invariants under seeded and matrix cases.

Distinct from the example-based claim suite, these pin the claim laws
exactly: the state machine admits exactly its documented moves out of
all five statuses, one active claim per rental and asset and no more,
settlement credits exactly the assessed amount at most once, a seeded
random walk agrees with an in-test model after every operation,
rejection composes its note and moves no money, hostile inputs refuse
typed in a fixed precedence without rendering absurd values, and
listing plus summary are exact read-only projections. Every refusal
leaves claims, charges and audit byte-for-byte as they were.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets

from __future__ import annotations

import random
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from conftest import (
    OffsetlessTz,
    audit_count,
    balance_cents,
    charges_for,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_payment,
    insert_returned_rental,
    raises_code,
)
from kitward.claims import (
    CLAIM_STATUSES,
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
from kitward.ledger import MAX_AMOUNT_CENTS
from kitward.store import Store

UTC = timezone.utc
ACTOR = "tester"
SETTLED_AT = datetime(2026, 2, 1, 12, 0, tzinfo=UTC)
ADMITTED = {
    "assess": {"open"},
    "approve": {"assessed"},
    "reject": {"open", "assessed"},
    "settle": {"approved"},
}
RESULT_STATUS = {
    "assess": "assessed",
    "approve": "approved",
    "reject": "rejected",
    "settle": "settled",
}


def make_world(store: Store) -> dict[str, int]:
    """One depot, one category, two customers."""
    return {
        "depot": insert_depot(store, "MAIN"),
        "category": insert_category(store, "CAT-1"),
        "customer": insert_customer(store, "CUST-1"),
        "other_customer": insert_customer(store, "CUST-2"),
    }


def make_asset(store: Store, world: dict[str, int], code: str) -> int:
    return insert_asset(store, code, world["depot"], world["category"])


def make_rental(
    store: Store,
    world: dict[str, int],
    rental_id: int,
    asset_ids: list[int],
    customer: str = "customer",
) -> int:
    """A returned rental carrying exactly ``asset_ids`` on its lines."""
    insert_returned_rental(
        store,
        rental_id,
        world[customer],
        asset_ids,
        checked_out_at="2026-01-05T09:00:00Z",
        due_at="2026-01-08T09:00:00Z",
        deposit_held_cents=50000 * len(asset_ids),
    )
    return rental_id


def snapshot(store: Store) -> tuple[Any, ...]:
    """Claims, charges and audit exactly as they stand."""
    claims = store.fetch_all(
        "SELECT id, rental_id, asset_id, status, claimed_cents, assessed_cents, "
        "insurer, policy_ref, note, settled_at FROM claims ORDER BY id"
    )
    charges = store.fetch_all("SELECT rental_id, kind, amount_cents, note FROM charges ORDER BY id")
    audit = store.fetch_all(
        "SELECT actor, action, entity, entity_id, detail FROM audit_log ORDER BY id"
    )
    return (claims, charges, audit)


def expect_refusal(store: Store, error: type[Exception], code: str, call: Callable[[], Any]) -> Any:
    """A typed refusal with the given code that leaves no trace at all."""
    before = snapshot(store)
    with raises_code(error, code) as caught:
        call()
    assert snapshot(store) == before
    return caught


def drive_to(
    store: Store,
    rental_id: int,
    asset_code: str,
    status: str,
    *,
    claimed: int = 80_000,
    assessed: int = 62_500,
    reject_after_assess: bool = False,
) -> int:
    """One claim driven to ``status`` by the documented path."""
    claim = open_claim(store, ACTOR, rental_id, asset_code, claimed)
    claim_id = int(claim["id"])
    if status == "open":
        return claim_id
    if status == "rejected" and not reject_after_assess:
        reject_claim(store, ACTOR, claim_id)
        return claim_id
    assess_claim(store, ACTOR, claim_id, assessed)
    if status == "assessed":
        return claim_id
    if status == "rejected":
        reject_claim(store, ACTOR, claim_id)
        return claim_id
    approve_claim(store, ACTOR, claim_id)
    if status == "approved":
        return claim_id
    settle_claim(store, ACTOR, claim_id, settled_at=SETTLED_AT)
    return claim_id


def claim_moves(
    store: Store, claim_id: int, assessed: int = 1_000
) -> dict[str, Callable[[], dict[str, Any]]]:
    """The four lifecycle verbs against one claim, bound by value."""
    return {
        "assess": lambda: assess_claim(store, ACTOR, claim_id, assessed),
        "approve": lambda: approve_claim(store, ACTOR, claim_id),
        "reject": lambda: reject_claim(store, ACTOR, claim_id, reason="no"),
        "settle": lambda: settle_claim(store, ACTOR, claim_id, settled_at=SETTLED_AT),
    }


def open_attempt(store: Store, rental_id: int, code: str, claimed: int) -> Callable[[], Any]:
    """One claim opening, bound by value for refusal proofs."""
    return lambda: open_claim(store, ACTOR, rental_id, code, claimed)


def summary_model(model: list[dict[str, Any]]) -> dict[str, Any]:
    """The summary a population of model claims must produce."""
    by_status = {
        status: {"count": 0, "claimed_cents": 0, "assessed_cents": 0} for status in CLAIM_STATUSES
    }
    for entry in model:
        bucket = by_status[entry["status"]]
        bucket["count"] += 1
        bucket["claimed_cents"] += entry["claimed_cents"]
        bucket["assessed_cents"] += entry["assessed_cents"] or 0
    return {
        "by_status": by_status,
        "total_count": len(model),
        "total_claimed_cents": sum(entry["claimed_cents"] for entry in model),
        "total_assessed_cents": sum(entry["assessed_cents"] or 0 for entry in model),
        "settled_cents": by_status["settled"]["assessed_cents"],
    }


def test_state_machine_matrix_admits_exactly_the_documented_moves(store: Store) -> None:
    world = make_world(store)
    rental_id = 0
    for status in CLAIM_STATUSES:
        for verb, admitted in ADMITTED.items():
            rental_id += 1
            code = f"GEN-{rental_id}"
            asset = make_asset(store, world, code)
            make_rental(store, world, rental_id, [asset])
            claim_id = drive_to(store, rental_id, code, status)
            moves = claim_moves(store, claim_id)
            if status in admitted:
                audit_before = audit_count(store)
                result = moves[verb]()
                assert result["status"] == RESULT_STATUS[verb]
                assert get_claim(store, claim_id)["status"] == RESULT_STATUS[verb]
                assert audit_count(store) == audit_before + 1
                if verb == "assess":
                    assert result["assessed_cents"] == 1_000
                if verb == "settle":
                    assert result["settlement_charge"]["amount_cents"] == -62_500
            else:
                expect_refusal(store, StateError, "bad_transition", moves[verb])
                assert get_claim(store, claim_id)["status"] == status
            # However the pairing went, settlement money exists exactly
            # when the claim is settled, and then exactly once.
            settled = get_claim(store, claim_id)["status"] == "settled"
            credits = [
                charge
                for charge in charges_for(store, rental_id)
                if charge["note"] == f"claim {claim_id} insurer settlement"
            ]
            assert len(credits) == (1 if settled else 0)
            if settled:
                assert credits[0]["amount_cents"] == -62_500


def test_duplicate_law_is_exactly_the_active_statuses(store: Store) -> None:
    world = make_world(store)
    rental_id = 0
    for status in CLAIM_STATUSES:
        rental_id += 1
        code = f"GEN-{rental_id}"
        asset = make_asset(store, world, code)
        spare = make_asset(store, world, f"SAW-{rental_id}")
        make_rental(store, world, rental_id, [asset, spare])
        drive_to(store, rental_id, code, status)
        if status in ("open", "assessed"):
            expect_refusal(
                store, ConflictError, "duplicate_claim", open_attempt(store, rental_id, code, 5_000)
            )
            # Independence: another asset on the rental, and the same
            # asset on another rental, open freely beside the active one.
            other_asset = open_claim(store, ACTOR, rental_id, f"SAW-{rental_id}", 5_000)
            assert other_asset["status"] == "open"
            rental_id += 1
            make_rental(store, world, rental_id, [asset])
            other_rental = open_claim(store, ACTOR, rental_id, code, 5_000)
            assert other_rental["status"] == "open"
        else:
            fresh = open_claim(store, ACTOR, rental_id, code, 5_000)
            assert fresh["status"] == "open"
            assert fresh["claimed_cents"] == 5_000
            # The fresh claim is itself active, so the next one refuses.
            expect_refusal(
                store, ConflictError, "duplicate_claim", open_attempt(store, rental_id, code, 6_000)
            )


def test_settlement_money_law_to_the_cent(store: Store) -> None:
    world = make_world(store)
    rng = random.Random(20260201)
    expected_balance = 0
    for case in range(1, 41):
        code = f"GEN-{case}"
        asset = make_asset(store, world, code)
        make_rental(store, world, case, [asset])
        damage = rng.randrange(0, 200_001)
        payment = rng.randrange(0, 100_001)
        if damage:
            insert_charge(store, case, "damage", damage, "2026-01-08T10:00:00Z")
        if payment:
            insert_payment(
                store, world["customer"], case, "payment", payment, "2026-01-09T10:00:00Z"
            )
        expected_balance += damage - payment
        assert balance_cents(store) == expected_balance
        claimed = rng.randrange(1, 150_001)
        assessed = (0, 1, claimed // 2, claimed, claimed + rng.randrange(1, 50_001))[case % 5]
        claim_id = drive_to(store, case, code, "approved", claimed=claimed, assessed=assessed)
        other_before = balance_cents(store, "CUST-2")
        settled = settle_claim(store, ACTOR, claim_id, settled_at=SETTLED_AT)
        expected_balance -= assessed
        assert balance_cents(store) == expected_balance
        assert balance_cents(store, "CUST-2") == other_before == 0
        if assessed > 0:
            charge = settled["settlement_charge"]
            assert (charge["kind"], charge["amount_cents"]) == ("damage", -assessed)
            assert charge["note"] == f"claim {claim_id} insurer settlement"
        else:
            assert settled["settlement_charge"] is None
        # A second settle is refused and never posts a second credit.
        expect_refusal(store, StateError, "bad_transition", claim_moves(store, claim_id)["settle"])
        assert balance_cents(store) == expected_balance
    # The storage cap itself settles exactly; one cent past it refuses
    # at assessment, before any money can move.
    asset = make_asset(store, world, "GEN-MAX")
    make_rental(store, world, 100, [asset])
    claim_id = drive_to(store, 100, "GEN-MAX", "approved", claimed=1, assessed=MAX_AMOUNT_CENTS)
    settled = settle_claim(store, ACTOR, claim_id, settled_at=SETTLED_AT)
    assert settled["settlement_charge"]["amount_cents"] == -MAX_AMOUNT_CENTS
    assert balance_cents(store) == expected_balance - MAX_AMOUNT_CENTS


def test_lifecycle_random_walk_matches_the_model(store: Store) -> None:
    world = make_world(store)
    pairs: list[tuple[int, str]] = []
    for rental_id in range(1, 4):
        asset_ids = []
        for suffix in ("A", "B"):
            code = f"GEN-{rental_id}{suffix}"
            asset_ids.append(make_asset(store, world, code))
            pairs.append((rental_id, code))
        make_rental(store, world, rental_id, asset_ids)
    rng = random.Random(20260202)
    model: dict[int, dict[str, Any]] = {}
    credits: dict[int, list[int]] = {rental_id: [] for rental_id in range(1, 4)}
    audit_expected = audit_count(store)
    paths = "opened assessed approved rejected settled duplicate bad_transition wrong_asset unknown"
    counters = dict.fromkeys(paths.split(), 0)

    def check_world() -> None:
        rows = list_claims(store)
        assert [int(row["id"]) for row in rows] == sorted(model)
        for row in rows:
            entry = model[int(row["id"])]
            assert row["rental_id"] == entry["rental_id"]
            assert row["asset_code"] == entry["asset_code"]
            assert row["status"] == entry["status"]
            assert row["claimed_cents"] == entry["claimed_cents"]
            assert row["assessed_cents"] == entry["assessed_cents"]
        assert claim_summary(store) == summary_model(list(model.values()))
        for rental_id, amounts in credits.items():
            posted = [int(charge["amount_cents"]) for charge in charges_for(store, rental_id)]
            assert posted == amounts
        assert audit_count(store) == audit_expected
        active = [
            (entry["rental_id"], entry["asset_code"])
            for entry in model.values()
            if entry["status"] in ("open", "assessed")
        ]
        assert len(active) == len(set(active))

    for _ in range(500):
        roll = rng.random()
        if roll < 0.35 or not model:
            rental_id, code = pairs[rng.randrange(len(pairs))]
            claimed = rng.randrange(1, 100_001)
            blocked = any(
                entry["rental_id"] == rental_id
                and entry["asset_code"] == code
                and entry["status"] in ("open", "assessed")
                for entry in model.values()
            )
            if blocked:
                expect_refusal(
                    store,
                    ConflictError,
                    "duplicate_claim",
                    open_attempt(store, rental_id, code, claimed),
                )
                counters["duplicate"] += 1
            else:
                claim = open_claim(store, ACTOR, rental_id, code, claimed)
                model[int(claim["id"])] = {
                    "rental_id": rental_id,
                    "asset_code": code,
                    "status": "open",
                    "claimed_cents": claimed,
                    "assessed_cents": None,
                }
                audit_expected += 1
                counters["opened"] += 1
        elif roll < 0.50:
            rental_id, _ = pairs[rng.randrange(len(pairs))]
            foreign = [code for owner, code in pairs if owner != rental_id]
            code = foreign[rng.randrange(len(foreign))]
            expect_refusal(
                store,
                ConflictError,
                "asset_not_on_rental",
                open_attempt(store, rental_id, code, 1_000),
            )
            counters["wrong_asset"] += 1
        else:
            claim_id = rng.choice([*model, 9999])
            verb = rng.choice(tuple(ADMITTED))
            assessed = rng.randrange(0, 120_001)
            moves = claim_moves(store, claim_id, assessed)
            if claim_id not in model:
                expect_refusal(store, NotFoundError, "not_found", moves[verb])
                counters["unknown"] += 1
            elif model[claim_id]["status"] not in ADMITTED[verb]:
                expect_refusal(store, StateError, "bad_transition", moves[verb])
                counters["bad_transition"] += 1
            else:
                moves[verb]()
                entry = model[claim_id]
                entry["status"] = RESULT_STATUS[verb]
                if verb == "assess":
                    entry["assessed_cents"] = assessed
                if verb == "settle" and entry["assessed_cents"]:
                    credits[entry["rental_id"]].append(-int(entry["assessed_cents"]))
                audit_expected += 1
                counters[RESULT_STATUS[verb]] += 1
        check_world()
    minimums = dict(zip(paths.split(), (25, 10, 5, 10, 3, 5, 20, 30, 3), strict=True))
    for path, minimum in minimums.items():
        assert counters[path] >= minimum, counters


def test_rejection_composes_the_note_and_moves_no_money(store: Store) -> None:
    world = make_world(store)
    cases = [
        ("", "", ""),
        ("bent frame", "", "bent frame"),
        ("", "pre-existing", "rejected: pre-existing"),
        ("bent frame", "pre-existing", "bent frame (rejected: pre-existing)"),
        ("  bent frame  ", "  pre-existing  ", "bent frame (rejected: pre-existing)"),
        ("bent frame", "   ", "bent frame"),
    ]
    for index, (note, reason, expected) in enumerate(cases, start=1):
        code = f"GEN-{index}"
        asset = make_asset(store, world, code)
        make_rental(store, world, index, [asset])
        claim = open_claim(store, ACTOR, index, code, 80_000, note=note)
        claim_id = int(claim["id"])
        # Half the cases are assessed first: the figure survives.
        if index % 2 == 0:
            assess_claim(store, ACTOR, claim_id, 12_345)
        rejected = reject_claim(store, ACTOR, claim_id, reason=reason)
        assert rejected["status"] == "rejected"
        assert rejected["note"] == expected
        assert rejected["assessed_cents"] == (12_345 if index % 2 == 0 else None)
        assert rejected["settled_at"] is None
        assert charges_for(store, index) == []
    assert balance_cents(store) == 0
    assert claim_summary(store)["settled_cents"] == 0


def test_validation_and_precedence_law(store: Store) -> None:
    world = make_world(store)
    asset = make_asset(store, world, "GEN-1")
    foreign = make_asset(store, world, "SAW-1")
    make_rental(store, world, 1, [asset])
    make_rental(store, world, 2, [foreign])
    absurd = 10**5000
    # Open: actor, rental id, asset code, amount, then text fields,
    # each refused before the next is even looked at.
    for error, code, call in (
        (ValidationError, "blank", lambda: open_claim(store, "  ", absurd, "bad code!", 0)),
        (ValidationError, "too_long", lambda: open_claim(store, "x" * 121, 1, "GEN-1", 1)),
        (ValidationError, "bad_int", lambda: open_claim(store, ACTOR, absurd, "bad code!", 0)),
        (ValidationError, "bad_int", lambda: open_claim(store, ACTOR, True, "GEN-1", 1)),
        (ValidationError, "bad_code", lambda: open_claim(store, ACTOR, 1, "bad code!", 0)),
        (ValidationError, "blank", lambda: open_claim(store, ACTOR, 1, "  ", 1)),
        (
            ValidationError,
            "bad_money",
            lambda: open_claim(store, ACTOR, 1, "GEN-1", 0, insurer="x" * 121),
        ),
        (ValidationError, "bad_money", lambda: open_claim(store, ACTOR, 1, "GEN-1", -absurd)),
        (ValidationError, "bad_money", lambda: open_claim(store, ACTOR, 1, "GEN-1", absurd)),
        (
            ValidationError,
            "bad_money",
            lambda: open_claim(store, ACTOR, 1, "GEN-1", MAX_AMOUNT_CENTS + 1),
        ),
        (ValidationError, "bad_money", lambda: open_claim(store, ACTOR, 1, "GEN-1", 1.5)),  # type: ignore[arg-type]
        (
            ValidationError,
            "too_long",
            lambda: open_claim(store, ACTOR, 1, "GEN-1", 1, insurer="x" * 121, note="y" * 501),
        ),
        (
            ValidationError,
            "too_long",
            lambda: open_claim(store, ACTOR, 1, "GEN-1", 1, policy_ref="x" * 121),
        ),
        (
            ValidationError,
            "too_long",
            lambda: open_claim(store, ACTOR, 1, "GEN-1", 1, note="y" * 501),
        ),
        (ValidationError, "bad_text", lambda: open_claim(store, ACTOR, 1, "GEN-1", 1, insurer=7)),  # type: ignore[arg-type]
        (NotFoundError, "not_found", lambda: open_claim(store, ACTOR, 999, "NOPE-1", 1)),
        (NotFoundError, "not_found", lambda: open_claim(store, ACTOR, 1, "NOPE-1", 1)),
        (ConflictError, "asset_not_on_rental", lambda: open_claim(store, ACTOR, 1, "SAW-1", 1)),
    ):
        caught = expect_refusal(store, error, code, call)
        # The absurd value is never rendered into the message: every
        # refusal stays short enough to print.
        assert len(str(caught.value)) < 500
    # Boundary text and amounts are admitted, stripped exactly, and the
    # audit carries the stripped actor.
    claim = open_claim(
        store,
        "  tester  ",
        1,
        "GEN-1",
        MAX_AMOUNT_CENTS,
        insurer="  " + "i" * 120 + "  ",
        policy_ref="p" * 120,
        note="n" * 500,
    )
    claim_id = int(claim["id"])
    assert claim["insurer"] == "i" * 120
    assert claim["note"] == "n" * 500
    audit = store.fetch_all("SELECT actor FROM audit_log ORDER BY id")
    assert audit[-1]["actor"] == ACTOR
    # Membership is judged before duplication: a foreign asset refuses
    # as not-on-rental even while an active claim blocks its own pair.
    expect_refusal(
        store,
        ConflictError,
        "asset_not_on_rental",
        lambda: open_claim(store, ACTOR, 1, "SAW-1", 1),
    )
    # Assess: amount before existence and before the state machine.
    for error, code, call in (
        (ValidationError, "bad_money", lambda: assess_claim(store, ACTOR, 999, -1)),
        (ValidationError, "bad_money", lambda: assess_claim(store, ACTOR, claim_id, absurd)),
        (ValidationError, "bad_int", lambda: assess_claim(store, ACTOR, absurd, 1)),
        (NotFoundError, "not_found", lambda: assess_claim(store, ACTOR, 999, 1)),
        (ValidationError, "blank", lambda: approve_claim(store, "", 999)),
        (ValidationError, "bad_text", lambda: reject_claim(store, ACTOR, 999, reason=7)),  # type: ignore[arg-type]
        (
            ValidationError,
            "too_long",
            lambda: reject_claim(store, ACTOR, claim_id, reason="y" * 501),
        ),
    ):
        expect_refusal(store, error, code, call)
    assess_claim(store, ACTOR, claim_id, 10_000)
    approve_claim(store, ACTOR, claim_id)
    # Settle: the instant is judged before existence and transition;
    # naive, fractional, offset-less and non-datetime all refuse typed.
    for bad_time in (
        datetime(2026, 2, 1, 12, 0),
        datetime(2026, 2, 1, 12, 0, 0, 1, tzinfo=UTC),
        "2026-02-01T12:00:00Z",
        20260201,
    ):
        expect_refusal(
            store,
            ValidationError,
            "bad_time",
            lambda bad=bad_time: settle_claim(store, ACTOR, 999, settled_at=bad),  # type: ignore[arg-type]
        )
        expect_refusal(
            store,
            ValidationError,
            "bad_time",
            lambda bad=bad_time: settle_claim(store, ACTOR, claim_id, settled_at=bad),  # type: ignore[arg-type]
        )
    # An offset-less tzinfo is naive in effect: it slips the upfront
    # check, so an unknown claim reports not_found first, while the
    # approved claim refuses bad_time at formatting and the settlement
    # charge posted moments earlier rolls back with it.
    offsetless = datetime(2026, 2, 1, 12, 0, tzinfo=OffsetlessTz())
    expect_refusal(
        store,
        NotFoundError,
        "not_found",
        lambda: settle_claim(store, ACTOR, 999, settled_at=offsetless),
    )
    expect_refusal(
        store,
        ValidationError,
        "bad_time",
        lambda: settle_claim(store, ACTOR, claim_id, settled_at=offsetless),
    )
    assert get_claim(store, claim_id)["status"] == "approved"
    assert charges_for(store, 1) == []
    # An offset instant is stored as the same moment in UTC.
    offset = timezone(timedelta(hours=5, minutes=30))
    settled = settle_claim(
        store, ACTOR, claim_id, settled_at=datetime(2026, 2, 1, 17, 30, tzinfo=offset)
    )
    assert settled["settled_at"] == "2026-02-01T12:00:00Z"


def test_listing_and_summary_are_exact_projections(store: Store) -> None:
    world = make_world(store)
    assets = [make_asset(store, world, f"GEN-{index}") for index in range(1, 4)]
    model: list[dict[str, Any]] = []
    for index in range(1, 31):
        asset = assets[index % 3]
        code = f"GEN-{index % 3 + 1}"
        make_rental(store, world, index, [asset])
        status = CLAIM_STATUSES[index % len(CLAIM_STATUSES)]
        claimed = 1_000 * index
        assessed = 500 * index
        claim_id = drive_to(
            store,
            index,
            code,
            status,
            claimed=claimed,
            assessed=assessed,
            reject_after_assess=index % 2 == 0,
        )
        seen_assessed = (
            None if status in ("open",) or (status == "rejected" and index % 2 == 1) else assessed
        )
        model.append(
            {
                "id": claim_id,
                "rental_id": index,
                "asset_code": code,
                "status": status,
                "claimed_cents": claimed,
                "assessed_cents": seen_assessed,
            }
        )
    audit_before = audit_count(store)
    rows = list_claims(store)
    assert [int(row["id"]) for row in rows] == [entry["id"] for entry in model]
    for status in CLAIM_STATUSES:
        expected = [entry["id"] for entry in model if entry["status"] == status]
        assert [int(row["id"]) for row in list_claims(store, status=status)] == expected
        for rental_id in range(2, 31, 2):
            listed = list_claims(store, rental_id=rental_id, status=status)
            assert [int(row["id"]) for row in listed] == [
                entry["id"]
                for entry in model
                if entry["status"] == status and entry["rental_id"] == rental_id
            ]
    for entry in model:
        listed = list_claims(store, rental_id=entry["rental_id"])
        assert [int(row["id"]) for row in listed] == [entry["id"]]
        assert get_claim(store, entry["id"])["status"] == entry["status"]
    assert list_claims(store, rental_id=999) == []
    assert claim_summary(store) == summary_model(model)
    # Reading writes nothing, and hostile filters refuse typed.
    assert audit_count(store) == audit_before
    for error, code, call in (
        (ValidationError, "bad_choice", lambda: list_claims(store, status="pending")),
        (ValidationError, "bad_choice", lambda: list_claims(store, status="")),
        (ValidationError, "bad_choice", lambda: list_claims(store, status=7)),  # type: ignore[arg-type]
        (ValidationError, "bad_int", lambda: list_claims(store, rental_id=0)),
        (ValidationError, "bad_int", lambda: list_claims(store, rental_id=10**5000)),
        (ValidationError, "bad_int", lambda: get_claim(store, True)),
        (NotFoundError, "not_found", lambda: get_claim(store, 999)),
    ):
        expect_refusal(store, error, code, call)
    assert audit_count(store) == audit_before
