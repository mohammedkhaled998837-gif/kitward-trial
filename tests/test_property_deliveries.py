"""Property tests for delivery and collection invariants.

Distinct from the example-based delivery suite, these pin the laws of
the logistics diary exactly: timing admitted second by second on
[checkout, due] for deliveries and [checkout, infinity) for
collections; a duplicate refused exactly for an active job of the
same kind on the same rental; each verb admitting exactly its source
statuses with snapshot-identical refusals and fee reversal exactly on
fail/cancel; fee conservation under a seeded random walk with every
refusal predicted by the model; and manifest/listing figures matching
a seeded diary model, reading writing nothing.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets

from __future__ import annotations

import random
from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest

from conftest import OffsetlessTz, audit_actions, audit_count, charges_for, raises_code
from kitward.deliveries import (
    cancel_delivery,
    complete_delivery,
    delivery_manifest,
    dispatch_delivery,
    fail_delivery,
    list_deliveries,
    schedule_delivery,
)
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.ledger import MAX_AMOUNT_CENTS
from kitward.store import Store

UTC = timezone.utc
CHECKED_OUT = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)
DUE = datetime(2026, 1, 8, 9, 0, tzinfo=UTC)
SECOND = timedelta(seconds=1)
_counter = 0


def seed_rental(store: Store, *, status: str = "out") -> int:
    """One fresh customer, reservation and rental, straight to the tables."""
    global _counter
    _counter += 1
    suffix = _counter
    returned_at = "2026-01-07T09:00:00Z" if status == "returned" else None
    with store.transaction():
        customer = store.connection.execute(
            "INSERT INTO customers(code, name, created_at) VALUES (?, ?, ?)",
            (f"CUST-{suffix}", f"Customer {suffix}", "2026-01-01T00:00:00Z"),
        )
        reservation = store.connection.execute(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (?, ?, ?, 'fulfilled', ?)",
            (
                customer.lastrowid,
                "2026-01-05T09:00:00Z",
                "2026-01-08T09:00:00Z",
                "2026-01-01T00:00:00Z",
            ),
        )
        rental = store.connection.execute(
            "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
            "status, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                reservation.lastrowid,
                "2026-01-05T09:00:00Z",
                "2026-01-08T09:00:00Z",
                returned_at,
                status,
                "2026-01-01T00:00:00Z",
            ),
        )
    return int(rental.lastrowid or 0)


def snapshot(store: Store) -> tuple[Any, ...]:
    """Everything a delivery mutation could touch, for refusal proofs."""
    deliveries = store.fetch_all(
        "SELECT id, rental_id, kind, address, scheduled_at, status, fee_cents, "
        "note, completed_at FROM deliveries ORDER BY id"
    )
    charges = store.fetch_all(
        "SELECT id, rental_id, kind, amount_cents, note FROM charges ORDER BY id"
    )
    rentals = store.fetch_all("SELECT id, status, returned_at FROM rentals ORDER BY id")
    return (deliveries, charges, rentals, audit_count(store))


def drive_to(store: Store, actor: str, job_id: int, status: str) -> None:
    """Walk a fresh scheduled job to ``status`` through the public verbs."""
    if status == "scheduled":
        return
    if status == "cancelled":
        cancel_delivery(store, actor, job_id)
        return
    if status == "failed":
        fail_delivery(store, actor, job_id)
        return
    dispatch_delivery(store, actor, job_id)
    if status == "done":
        complete_delivery(store, actor, job_id, completed_at=datetime(2026, 1, 6, 12, tzinfo=UTC))


def test_timing_law_is_exact_to_the_second(store: Store, actor: str) -> None:
    # (instant, delivery admitted?, collection admitted?)
    cases = [
        (CHECKED_OUT - 2 * SECOND, False, False),
        (CHECKED_OUT - SECOND, False, False),
        (CHECKED_OUT, True, True),
        (CHECKED_OUT + SECOND, True, True),
        (DUE - SECOND, True, True),
        (DUE, True, True),
        (DUE + SECOND, False, True),
        (DUE + timedelta(days=30), False, True),
        (DUE + timedelta(days=365), False, True),
    ]
    for instant, delivery_ok, collection_ok in cases:
        for kind, admitted in (("delivery", delivery_ok), ("collection", collection_ok)):
            rental_id = seed_rental(store)
            before = snapshot(store)
            if admitted:
                job = schedule_delivery(store, actor, rental_id, kind, "Site", instant)
                assert job["status"] == "scheduled"
                assert job["scheduled_at"] == instant.strftime("%Y-%m-%dT%H:%M:%SZ")
            else:
                code = "before_checkout" if instant < CHECKED_OUT else "delivery_after_due"
                with raises_code(ValidationError, code):
                    schedule_delivery(store, actor, rental_id, kind, "Site", instant)
                assert snapshot(store) == before


def test_duplicate_law_for_every_status_kind_and_rental(store: Store, actor: str) -> None:
    for existing_status in ("scheduled", "en_route", "done", "failed", "cancelled"):
        for same_kind in (True, False):
            for same_rental in (True, False):
                rental_id = seed_rental(store)
                job = schedule_delivery(
                    store,
                    actor,
                    rental_id,
                    "delivery",
                    "Site",
                    datetime(2026, 1, 6, 10, tzinfo=UTC),
                    fee_cents=700,
                )
                drive_to(store, actor, int(job["id"]), existing_status)
                target_rental = rental_id if same_rental else seed_rental(store)
                kind = "delivery" if same_kind else "collection"
                when = datetime(2026, 1, 7, 10, tzinfo=UTC)
                refused = (
                    same_rental
                    and same_kind
                    and existing_status
                    in (
                        "scheduled",
                        "en_route",
                    )
                )
                before = snapshot(store)
                if refused:
                    with raises_code(ConflictError, "duplicate_delivery"):
                        schedule_delivery(store, actor, target_rental, kind, "Elsewhere", when)
                    assert snapshot(store) == before
                else:
                    retry = schedule_delivery(store, actor, target_rental, kind, "Elsewhere", when)
                    assert retry["status"] == "scheduled"
                    assert retry["rental_id"] == target_rental


def test_retry_chain_charges_each_attempt_and_nets_exactly(store: Store, actor: str) -> None:
    rental_id = seed_rental(store)
    when = datetime(2026, 1, 6, 10, tzinfo=UTC)
    first = schedule_delivery(store, actor, rental_id, "delivery", "Site", when, fee_cents=1000)
    fail_delivery(store, actor, int(first["id"]), reason="road closed")
    second = schedule_delivery(store, actor, rental_id, "delivery", "Site", when, fee_cents=2000)
    cancel_delivery(store, actor, int(second["id"]))
    third = schedule_delivery(store, actor, rental_id, "delivery", "Site", when, fee_cents=3000)
    dispatch_delivery(store, actor, int(third["id"]))
    complete_delivery(store, actor, int(third["id"]), completed_at=when + timedelta(hours=2))
    fourth = schedule_delivery(store, actor, rental_id, "delivery", "Site", when, fee_cents=4000)
    amounts = [int(c["amount_cents"]) for c in charges_for(store, rental_id)]
    assert amounts == [1000, -1000, 2000, -2000, 3000, 4000]
    assert sum(amounts) == 7000  # only the done and the live job still earn
    statuses = [job["status"] for job in list_deliveries(store, rental_id=rental_id)]
    assert statuses == ["failed", "cancelled", "done", "scheduled"]
    assert int(fourth["id"]) > int(third["id"]) > int(second["id"]) > int(first["id"])


VERBS = {
    "dispatch": (dispatch_delivery, {"scheduled"}, "en_route", "delivery.dispatch"),
    "complete": (complete_delivery, {"en_route"}, "done", "delivery.complete"),
    "fail": (fail_delivery, {"scheduled", "en_route"}, "failed", "delivery.failed"),
    "cancel": (cancel_delivery, {"scheduled"}, "cancelled", "delivery.cancelled"),
}


def test_state_machine_matrix_is_exact(store: Store, actor: str) -> None:
    for status in ("scheduled", "en_route", "done", "failed", "cancelled"):
        for verb, (move, admitted_from, target, action) in VERBS.items():
            rental_id = seed_rental(store)
            job = schedule_delivery(
                store,
                actor,
                rental_id,
                "delivery",
                "Site",
                datetime(2026, 1, 6, 10, tzinfo=UTC),
                fee_cents=900,
            )
            job_id = int(job["id"])
            drive_to(store, actor, job_id, status)
            actions_before = audit_actions(store, "delivery", job_id)
            before = snapshot(store)
            kwargs: dict[str, Any] = {}
            if verb == "complete":
                kwargs["completed_at"] = datetime(2026, 1, 6, 13, tzinfo=UTC)
            if status in admitted_from:
                result = move(store, actor, job_id, **kwargs)
                assert result["status"] == target
                assert audit_actions(store, "delivery", job_id) == [*actions_before, action]
                amounts = [int(c["amount_cents"]) for c in charges_for(store, rental_id)]
                if verb in ("fail", "cancel"):
                    assert amounts == [900, -900]
                    assert result["reversal_charge"]["amount_cents"] == -900
                else:
                    assert amounts == [900]
                if verb == "complete":
                    assert result["completed_at"] == "2026-01-06T13:00:00Z"
                else:
                    assert result["completed_at"] is None
            else:
                with raises_code(StateError, "bad_transition"):
                    move(store, actor, job_id, **kwargs)
                assert snapshot(store) == before


def test_fee_conservation_under_a_seeded_random_walk(store: Store, actor: str) -> None:
    rng = random.Random(20261226)
    rentals = [seed_rental(store) for _ in range(3)]
    out = dict.fromkeys(rentals, True)
    jobs: dict[int, dict[str, Any]] = {}
    successes = 0
    paths = "schedule_ok duplicate schedule_not_out dispatch_ok complete_ok"
    paths += " fail_ok cancel_ok bad_transition run_not_out toggle"
    counters = dict.fromkeys(paths.split(), 0)
    when = {
        "delivery": datetime(2026, 1, 6, 10, tzinfo=UTC),
        "collection": datetime(2026, 1, 7, 10, tzinfo=UTC),
    }

    def check_model() -> None:
        rows = list_deliveries(store)
        assert [
            (r["id"], r["rental_id"], r["kind"], r["status"], r["fee_cents"]) for r in rows
        ] == [
            (job_id, j["rental"], j["kind"], j["status"], j["fee"])
            for job_id, j in sorted(jobs.items(), key=lambda item: (when[item[1]["kind"]], item[0]))
        ]
        active = [
            (j["rental"], j["kind"]) for j in jobs.values() if j["status"] in VERBS["fail"][1]
        ]
        assert len(active) == len(set(active))  # one active job per rental and kind
        for rental_id in rentals:
            charges = charges_for(store, rental_id)
            earning = sum(
                j["fee"]
                for j in jobs.values()
                if j["rental"] == rental_id and j["status"] not in ("failed", "cancelled")
            )
            assert sum(int(c["amount_cents"]) for c in charges) == earning
            expected_rows = sum(
                (1 if j["fee"] > 0 else 0)
                + (1 if j["fee"] > 0 and j["status"] in ("failed", "cancelled") else 0)
                for j in jobs.values()
                if j["rental"] == rental_id
            )
            assert len(charges) == expected_rows
            assert all(c["kind"] == "delivery" for c in charges)
        assert audit_count(store) == successes

    for _ in range(420):
        roll = rng.random()
        if roll < 0.34 or not jobs:
            rental_id = rng.choice(rentals)
            kind = rng.choice(("delivery", "collection"))
            fee = rng.choice((0, 1, 500, 2750))
            duplicate = any(
                j["rental"] == rental_id and j["kind"] == kind and j["status"] in VERBS["fail"][1]
                for j in jobs.values()
            )
            before = snapshot(store)
            if not out[rental_id]:
                with raises_code(StateError, "rental_not_out"):
                    schedule_delivery(
                        store, actor, rental_id, kind, "Site", when[kind], fee_cents=fee
                    )
                counters["schedule_not_out"] += 1
                assert snapshot(store) == before
            elif duplicate:
                with raises_code(ConflictError, "duplicate_delivery"):
                    schedule_delivery(
                        store, actor, rental_id, kind, "Site", when[kind], fee_cents=fee
                    )
                counters["duplicate"] += 1
                assert snapshot(store) == before
            else:
                job = schedule_delivery(
                    store, actor, rental_id, kind, "Site", when[kind], fee_cents=fee
                )
                jobs[int(job["id"])] = {
                    "rental": rental_id,
                    "kind": kind,
                    "status": "scheduled",
                    "fee": fee,
                }
                successes += 1
                counters["schedule_ok"] += 1
        elif roll < 0.44:
            rental_id = rng.choice(rentals)
            out[rental_id] = not out[rental_id]
            store.connection.execute(
                "UPDATE rentals SET status = ?, returned_at = ? WHERE id = ?",
                (
                    "out" if out[rental_id] else "returned",
                    None if out[rental_id] else "2026-01-07T09:00:00Z",
                    rental_id,
                ),
            )
            counters["toggle"] += 1
        else:
            job_id = rng.choice(sorted(jobs))
            job = jobs[job_id]
            verb = rng.choice(tuple(VERBS))
            move, admitted_from, target, _action = VERBS[verb]
            kwargs: dict[str, Any] = {}
            if verb == "complete":
                kwargs["completed_at"] = when[job["kind"]] + timedelta(hours=2)
            before = snapshot(store)
            if job["status"] not in admitted_from:
                with raises_code(StateError, "bad_transition"):
                    move(store, actor, job_id, **kwargs)
                counters["bad_transition"] += 1
                assert snapshot(store) == before
            elif verb in ("dispatch", "complete") and not out[job["rental"]]:
                with raises_code(StateError, "rental_not_out"):
                    move(store, actor, job_id, **kwargs)
                counters["run_not_out"] += 1
                assert snapshot(store) == before
            else:
                result = move(store, actor, job_id, **kwargs)
                assert result["status"] == target
                job["status"] = target
                successes += 1
                counters[f"{verb}_ok"] += 1
        check_model()
    assert all(count > 0 for count in counters.values()), counters


def test_manifest_and_listing_match_a_seeded_diary_model(store: Store, actor: str) -> None:
    rng = random.Random(715)
    model: list[dict[str, Any]] = []
    for _ in range(36):
        rental_id = seed_rental(store)
        kind = rng.choice(("delivery", "collection"))
        day = rng.choice((6, 6, 7, 8))
        hour = rng.choice((8, 10, 10, 23))
        minute = 59 if hour == 23 else 0
        scheduled = datetime(2026, 1, day, hour, minute, tzinfo=UTC)
        if kind == "delivery" and scheduled > DUE:
            scheduled = DUE  # day 8 at 08:00, still a tie-heavy instant
        fee = rng.choice((0, 300, 1500, 2750))
        job = schedule_delivery(store, actor, rental_id, kind, "Site", scheduled, fee_cents=fee)
        status = rng.choice(("scheduled", "en_route", "done", "failed", "cancelled"))
        if status == "done":
            dispatch_delivery(store, actor, int(job["id"]))
            complete_delivery(
                store, actor, int(job["id"]), completed_at=scheduled + timedelta(hours=1)
            )
        else:
            drive_to(store, actor, int(job["id"]), status)
        model.append(
            {
                "id": int(job["id"]),
                "rental": rental_id,
                "kind": kind,
                "status": status,
                "fee": fee,
                "scheduled": scheduled,
            }
        )
    audits = audit_count(store)
    ordered = sorted(model, key=lambda j: (j["scheduled"], j["id"]))
    assert [r["id"] for r in list_deliveries(store)] == [j["id"] for j in ordered]
    for status in ("scheduled", "en_route", "done", "failed", "cancelled"):
        expected = [j["id"] for j in ordered if j["status"] == status]
        assert [r["id"] for r in list_deliveries(store, status=status)] == expected
    for day in (5, 6, 7, 8, 9):
        expected = [j["id"] for j in ordered if j["scheduled"].date() == date(2026, 1, day)]
        assert [r["id"] for r in list_deliveries(store, on_date=date(2026, 1, day))] == expected
        assert [r["id"] for r in list_deliveries(store, on_date=f"2026-01-{day:02d}")] == expected
    for entry in model[::7]:
        expected = [j["id"] for j in ordered if j["rental"] == entry["rental"]]
        assert [r["id"] for r in list_deliveries(store, rental_id=entry["rental"])] == expected
        combined = [
            j["id"]
            for j in ordered
            if j["status"] == entry["status"] and j["scheduled"].date() == entry["scheduled"].date()
        ]
        rows = list_deliveries(store, status=entry["status"], on_date=entry["scheduled"].date())
        assert [r["id"] for r in rows] == combined
    assert list_deliveries(store, rental_id=999_999) == []
    for day in (6, 7, 8):
        manifest = delivery_manifest(store, date(2026, 1, day))
        todays = [j for j in ordered if j["scheduled"].date() == date(2026, 1, day)]
        assert manifest["date"] == f"2026-01-{day:02d}"
        assert [r["id"] for r in manifest["deliveries"]] == [j["id"] for j in todays]
        for status, entry in manifest["by_status"].items():
            subset = [j for j in todays if j["status"] == status]
            assert entry == {"count": len(subset), "fee_cents": sum(j["fee"] for j in subset)}
        assert manifest["total_count"] == len(todays)
        assert manifest["total_fee_cents"] == sum(j["fee"] for j in todays)
        assert manifest["net_fee_cents"] == sum(
            j["fee"] for j in todays if j["status"] not in ("failed", "cancelled")
        )
    assert audit_count(store) == audits  # reading writes nothing


def test_fee_boundaries_are_exact(store: Store, actor: str) -> None:
    when = datetime(2026, 1, 6, 10, tzinfo=UTC)
    free_rental = seed_rental(store)
    free = schedule_delivery(store, actor, free_rental, "delivery", "Site", when, fee_cents=0)
    assert free["charge"] is None
    assert charges_for(store, free_rental) == []
    cent_rental = seed_rental(store)
    schedule_delivery(store, actor, cent_rental, "delivery", "Site", when, fee_cents=1)
    assert [c["amount_cents"] for c in charges_for(store, cent_rental)] == [1]
    max_rental = seed_rental(store)
    biggest = schedule_delivery(
        store, actor, max_rental, "delivery", "Site", when, fee_cents=MAX_AMOUNT_CENTS
    )
    assert biggest["charge"]["amount_cents"] == MAX_AMOUNT_CENTS
    cancelled = cancel_delivery(store, actor, int(biggest["id"]))
    assert cancelled["reversal_charge"]["amount_cents"] == -MAX_AMOUNT_CENTS
    assert sum(int(c["amount_cents"]) for c in charges_for(store, max_rental)) == 0
    rental_id = seed_rental(store)
    for fee in (MAX_AMOUNT_CENTS + 1, -1, True, 1.5, "500", None, 10**5000, -(10**5000)):
        before = snapshot(store)
        with raises_code(ValidationError, "bad_money"):
            schedule_delivery(store, actor, rental_id, "delivery", "Site", when, fee_cents=fee)  # type: ignore[arg-type]
        assert snapshot(store) == before


def test_offsets_normalise_and_completion_boundary_is_exact(store: Store, actor: str) -> None:
    instant_utc = datetime(2026, 1, 6, 10, 0, tzinfo=UTC)
    stored = set()
    for offset in (timedelta(hours=14), timedelta(hours=5, minutes=30), timedelta(hours=-12)):
        rental_id = seed_rental(store)
        local = instant_utc.astimezone(timezone(offset))
        job = schedule_delivery(store, actor, rental_id, "delivery", "Site", local)
        stored.add(job["scheduled_at"])
        dispatch_delivery(store, actor, int(job["id"]))
        before = snapshot(store)
        with raises_code(ValidationError, "bad_time"):
            complete_delivery(store, actor, int(job["id"]), completed_at=instant_utc - SECOND)
        assert snapshot(store) == before
        # Completing exactly at the scheduled instant is admitted, and
        # the same instant in another offset stores identically.
        done = complete_delivery(
            store, actor, int(job["id"]), completed_at=instant_utc.astimezone(timezone(offset))
        )
        assert done["completed_at"] == "2026-01-06T10:00:00Z"
    assert stored == {"2026-01-06T10:00:00Z"}


def test_note_and_reason_composition_is_exact(store: Store, actor: str) -> None:
    when = datetime(2026, 1, 6, 10, tzinfo=UTC)
    cases = [
        ("", "", "", "fee reversal (failed)"),
        ("gate code 4", "", "gate code 4", "fee reversal (failed)"),
        ("", "road closed", "failed: road closed", "fee reversal (failed): road closed"),
        (
            "gate code 4",
            "road closed",
            "gate code 4 (failed: road closed)",
            "fee reversal (failed): road closed",
        ),
    ]
    for note, reason, expected_note, reversal_suffix in cases:
        rental_id = seed_rental(store)
        job = schedule_delivery(
            store, actor, rental_id, "delivery", "Site", when, fee_cents=800, note=note
        )
        failed = fail_delivery(store, actor, int(job["id"]), reason=reason)
        assert failed["note"] == expected_note
        assert (
            failed["reversal_charge"]["note"] == f"delivery {job['id']} delivery {reversal_suffix}"
        )
    rental_id = seed_rental(store)
    job = schedule_delivery(
        store, actor, rental_id, "collection", "  Site  ", when, fee_cents=800, note="  ring bell  "
    )
    assert job["address"] == "Site"
    assert job["note"] == "ring bell"
    cancelled = cancel_delivery(store, actor, int(job["id"]), reason="  changed mind  ")
    assert cancelled["note"] == "ring bell (cancelled: changed mind)"
    assert cancelled["reversal_charge"]["note"] == (
        f"delivery {job['id']} collection fee reversal (cancelled): changed mind"
    )


def test_validation_and_precedence_leave_no_trace(store: Store, actor: str) -> None:
    rental_id = seed_rental(store)
    when = datetime(2026, 1, 6, 10, tzinfo=UTC)
    absurd = 10**5000
    schedule_cases: list[tuple[dict[str, Any], type[Exception], str]] = [
        ({"actor": " "}, ValidationError, "blank"),
        ({"actor": 123}, ValidationError, "blank"),
        ({"actor": "a" * 121}, ValidationError, "too_long"),
        ({"rental_id": True}, ValidationError, "bad_int"),
        ({"rental_id": 1.5}, ValidationError, "bad_int"),
        ({"rental_id": "1"}, ValidationError, "bad_int"),
        ({"rental_id": 0}, ValidationError, "bad_int"),
        ({"rental_id": absurd}, ValidationError, "bad_int"),
        ({"kind": "pickup"}, ValidationError, "bad_choice"),
        ({"kind": ["delivery"]}, ValidationError, "bad_choice"),
        ({"address": "   "}, ValidationError, "blank"),
        ({"address": 123}, ValidationError, "blank"),
        ({"address": "a" * 301}, ValidationError, "too_long"),
        ({"scheduled_at": "2026-01-06T10:00:00Z"}, ValidationError, "bad_time"),
        ({"scheduled_at": date(2026, 1, 6)}, ValidationError, "bad_time"),
        ({"scheduled_at": datetime(2026, 1, 6, 10)}, ValidationError, "bad_time"),
        (
            {"scheduled_at": datetime(2026, 1, 6, 10, tzinfo=OffsetlessTz())},
            ValidationError,
            "bad_time",
        ),
        (
            {"scheduled_at": datetime(2026, 1, 6, 10, 0, 0, 1, tzinfo=UTC)},
            ValidationError,
            "bad_time",
        ),
        ({"fee_cents": -1}, ValidationError, "bad_money"),
        ({"note": 123}, ValidationError, "bad_text"),
        ({"note": "n" * 501}, ValidationError, "too_long"),
        ({"rental_id": 999_999}, NotFoundError, "not_found"),
    ]
    base: dict[str, Any] = {
        "actor": actor,
        "rental_id": rental_id,
        "kind": "delivery",
        "address": "Site",
        "scheduled_at": when,
    }
    for overrides, error, code in schedule_cases:
        before = snapshot(store)
        with raises_code(error, code):
            schedule_delivery(store, **{**base, **overrides})
        assert snapshot(store) == before
    # Precedence: actor, then ids and fields, then existence, then the
    # rental's state, then timing, then the duplicate slot.
    returned = seed_rental(store, status="returned")
    live = schedule_delivery(store, actor, rental_id, "delivery", "Site", when)
    precedence = [
        ({**base, "actor": " ", "rental_id": absurd, "kind": "pickup"}, "blank"),
        ({**base, "rental_id": absurd, "kind": "pickup"}, "bad_int"),
        ({**base, "rental_id": 999_999, "kind": "pickup"}, "bad_choice"),
        ({**base, "rental_id": returned, "scheduled_at": CHECKED_OUT - SECOND}, "rental_not_out"),
        ({**base, "scheduled_at": DUE + SECOND}, "delivery_after_due"),
    ]
    for kwargs, code in precedence:
        before = snapshot(store)
        with pytest.raises(Exception) as caught:
            schedule_delivery(store, **kwargs)
        assert getattr(caught.value, "code", None) == code
        assert snapshot(store) == before
    assert int(live["id"]) > 0
    # Verb validation precedes existence; existence precedes transition.
    verb_cases = [
        (lambda: dispatch_delivery(store, " ", absurd), ValidationError, "blank"),
        (lambda: dispatch_delivery(store, actor, absurd), ValidationError, "bad_int"),
        (lambda: dispatch_delivery(store, actor, 999_999), NotFoundError, "not_found"),
        (
            lambda: complete_delivery(store, actor, 999_999, completed_at=datetime(2026, 1, 6, 10)),
            ValidationError,
            "bad_time",
        ),
        (lambda: fail_delivery(store, actor, 999_999, reason=123), ValidationError, "bad_text"),  # type: ignore[arg-type]
        (lambda: cancel_delivery(store, actor, True), ValidationError, "bad_int"),  # type: ignore[arg-type]
    ]
    for call, error, code in verb_cases:
        before = snapshot(store)
        with raises_code(error, code):
            call()
        assert snapshot(store) == before
    # Listing and manifest validation is typed and read-only.
    audits = audit_count(store)
    for call, code in (
        (lambda: list_deliveries(store, status="lost"), "bad_choice"),
        (lambda: list_deliveries(store, rental_id=absurd), "bad_int"),
        (lambda: list_deliveries(store, on_date=datetime(2026, 1, 6, tzinfo=UTC)), "bad_date"),
        (lambda: list_deliveries(store, on_date=20260106), "bad_date"),
        (lambda: list_deliveries(store, on_date="2026-02-30"), "bad_date"),
        (lambda: delivery_manifest(store, datetime(2026, 1, 6, tzinfo=UTC)), "bad_date"),
        (lambda: delivery_manifest(store, "06/01/2026"), "bad_date"),
    ):
        with raises_code(ValidationError, code):
            call()
    assert audit_count(store) == audits
    # Exact length limits are admitted, not trimmed away.
    edge = seed_rental(store)
    job = schedule_delivery(store, "a" * 120, edge, "delivery", "a" * 300, when, note="n" * 500)
    assert job["address"] == "a" * 300
    assert job["note"] == "n" * 500


def test_jobs_are_isolated_between_rentals_and_customers(store: Store, actor: str) -> None:
    when = datetime(2026, 1, 6, 10, tzinfo=UTC)
    first = seed_rental(store)
    second = seed_rental(store)
    job_a = schedule_delivery(store, actor, first, "delivery", "A", when, fee_cents=1111)
    job_b = schedule_delivery(store, actor, second, "delivery", "B", when, fee_cents=2222)
    assert job_a["customer_code"] != job_b["customer_code"]
    fail_delivery(store, actor, int(job_a["id"]), reason="no access")
    assert [c["amount_cents"] for c in charges_for(store, first)] == [1111, -1111]
    assert [c["amount_cents"] for c in charges_for(store, second)] == [2222]
    assert audit_actions(store, "delivery", int(job_a["id"])) == [
        "delivery.schedule",
        "delivery.failed",
    ]
    assert audit_actions(store, "delivery", int(job_b["id"])) == ["delivery.schedule"]
    rows = {row["id"]: row for row in list_deliveries(store)}
    assert rows[job_a["id"]]["status"] == "failed"
    assert rows[job_b["id"]]["status"] == "scheduled"
    # Completing a collection never returns the rental.
    collection = schedule_delivery(store, actor, second, "collection", "B", when, fee_cents=333)
    dispatch_delivery(store, actor, int(collection["id"]))
    complete_delivery(store, actor, int(collection["id"]), completed_at=when + timedelta(hours=1))
    rental = store.fetch_one("SELECT status, returned_at FROM rentals WHERE id = ?", (second,))
    assert rental == {"status": "out", "returned_at": None}
