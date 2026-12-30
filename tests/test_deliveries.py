from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone, tzinfo

import pytest

from conftest import audit_actions, charges_for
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
from kitward.store import Store

UTC = timezone.utc
CHECKED_OUT = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)
DUE = datetime(2026, 1, 8, 9, 0, tzinfo=UTC)


def at(day: int, hour: int = 10) -> datetime:
    return datetime(2026, 1, day, hour, 0, tzinfo=UTC)


def seed_rental(
    store: Store,
    suffix: str,
    *,
    status: str = "out",
    checked_out_at: str = "2026-01-05T09:00:00Z",
    due_at: str = "2026-01-08T09:00:00Z",
) -> int:
    """One customer, reservation and rental, written straight to the tables."""
    returned_at = "2026-01-07T09:00:00Z" if status == "returned" else None
    with store.transaction():
        customer = store.connection.execute(
            "INSERT INTO customers(code, name, created_at) VALUES (?, ?, ?)",
            (f"CUST-{suffix}", f"Customer {suffix}", "2026-01-01T00:00:00Z"),
        )
        reservation = store.connection.execute(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (?, ?, ?, 'fulfilled', ?)",
            (customer.lastrowid, checked_out_at, due_at, "2026-01-01T00:00:00Z"),
        )
        rental = store.connection.execute(
            "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
            "status, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                reservation.lastrowid,
                checked_out_at,
                due_at,
                returned_at,
                status,
                "2026-01-01T00:00:00Z",
            ),
        )
    return int(rental.lastrowid or 0)


def test_migration_three_creates_deliveries_with_constraints(store: Store) -> None:
    versions = [row["version"] for row in store.fetch_all("SELECT version FROM schema_migrations")]
    assert 3 in versions
    rental_id = seed_rental(store, "mig")
    with pytest.raises(sqlite3.IntegrityError):
        store.connection.execute(
            "INSERT INTO deliveries(rental_id, kind, address, scheduled_at, fee_cents, "
            "created_at) VALUES (?, 'teleport', '1 Yard Way', '2026-01-06T10:00:00Z', 0, ?)",
            (rental_id, "2026-01-05T09:00:00Z"),
        )
    with pytest.raises(sqlite3.IntegrityError):
        store.connection.execute(
            "INSERT INTO deliveries(rental_id, kind, address, scheduled_at, fee_cents, "
            "created_at) VALUES (?, 'delivery', '1 Yard Way', '2026-01-06T10:00:00Z', -5, ?)",
            (rental_id, "2026-01-05T09:00:00Z"),
        )


def test_schedule_delivery_charges_fee_exactly_once(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "fee")
    job = schedule_delivery(
        store, actor, rental_id, "delivery", "  14 Quarry Road  ", at(6), fee_cents=2750
    )
    assert job["status"] == "scheduled"
    assert job["address"] == "14 Quarry Road"
    assert job["scheduled_at"] == "2026-01-06T10:00:00Z"
    assert job["fee_cents"] == 2750
    assert job["completed_at"] is None
    assert job["customer_code"] == "CUST-fee"
    assert job["charge"]["kind"] == "delivery"
    assert job["charge"]["amount_cents"] == 2750
    assert job["charge"]["note"] == f"delivery {job['id']} delivery fee"
    assert charges_for(store, rental_id) == [
        {"kind": "delivery", "amount_cents": 2750, "note": f"delivery {job['id']} delivery fee"}
    ]
    assert audit_actions(store, "delivery", int(job["id"])) == ["delivery.schedule"]


def test_free_collection_writes_no_charge_and_may_run_late(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "free")
    # Two days after the due instant: a late collection is the normal case.
    job = schedule_delivery(store, actor, rental_id, "collection", "14 Quarry Road", at(10))
    assert job["fee_cents"] == 0
    assert job["charge"] is None
    assert charges_for(store, rental_id) == []


def test_collection_fee_is_a_delivery_charge_naming_the_kind(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "collfee")
    job = schedule_delivery(
        store, actor, rental_id, "collection", "14 Quarry Road", at(8), fee_cents=1200
    )
    assert charges_for(store, rental_id) == [
        {
            "kind": "delivery",
            "amount_cents": 1200,
            "note": f"delivery {job['id']} collection fee",
        }
    ]


def test_timing_rules_against_checkout_and_due(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "timing")
    # Exactly at checkout and exactly at the due instant are both allowed.
    schedule_delivery(store, actor, rental_id, "delivery", "Site", CHECKED_OUT)
    other = seed_rental(store, "timing2")
    schedule_delivery(store, actor, other, "delivery", "Site", DUE)

    late = seed_rental(store, "timing3")
    with pytest.raises(ValidationError) as excinfo:
        schedule_delivery(store, actor, late, "delivery", "Site", at(8, 10))
    assert excinfo.value.code == "delivery_after_due"

    early = seed_rental(store, "timing4")
    for kind in ("delivery", "collection"):
        with pytest.raises(ValidationError) as excinfo:
            schedule_delivery(store, actor, early, kind, "Site", at(5, 8))
        assert excinfo.value.code == "before_checkout"
    assert list_deliveries(store, rental_id=early) == []


def test_returned_or_missing_rental_cannot_be_scheduled(store: Store, actor: str) -> None:
    returned = seed_rental(store, "back", status="returned")
    for kind in ("delivery", "collection"):
        with pytest.raises(StateError) as excinfo:
            schedule_delivery(store, actor, returned, kind, "Site", at(6))
        assert excinfo.value.code == "rental_not_out"
    with pytest.raises(NotFoundError):
        schedule_delivery(store, actor, 9999, "delivery", "Site", at(6))


def test_duplicate_active_job_per_kind_is_a_conflict(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "dup")
    first = schedule_delivery(store, actor, rental_id, "delivery", "Site", at(6))
    # The other kind is a different trip and may be active at the same time.
    schedule_delivery(store, actor, rental_id, "collection", "Site", at(8))
    with pytest.raises(ConflictError) as excinfo:
        schedule_delivery(store, actor, rental_id, "delivery", "Elsewhere", at(7))
    assert excinfo.value.code == "duplicate_delivery"
    # Still a duplicate once the first job is on the road.
    dispatch_delivery(store, actor, int(first["id"]))
    with pytest.raises(ConflictError):
        schedule_delivery(store, actor, rental_id, "delivery", "Elsewhere", at(7))
    # After it completes, a further delivery may be scheduled.
    complete_delivery(store, actor, int(first["id"]), completed_at=at(6, 12))
    retry = schedule_delivery(store, actor, rental_id, "delivery", "Elsewhere", at(7))
    assert retry["status"] == "scheduled"


def test_schedule_validation(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "valid")
    with pytest.raises(ValidationError):
        schedule_delivery(store, actor, rental_id, "pickup", "Site", at(6))
    with pytest.raises(ValidationError):
        schedule_delivery(store, actor, rental_id, "delivery", "   ", at(6))
    with pytest.raises(ValidationError):
        schedule_delivery(store, actor, rental_id, "delivery", "Site", at(6), fee_cents=-1)
    with pytest.raises(ValidationError):
        schedule_delivery(store, actor, rental_id, "delivery", "Site", datetime(2026, 1, 6, 10, 0))
    with pytest.raises(ValidationError):
        schedule_delivery(store, " ", rental_id, "delivery", "Site", at(6))
    assert list_deliveries(store) == []
    assert charges_for(store, rental_id) == []


def test_dispatch_and_complete_state_machine(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "flow")
    job = schedule_delivery(store, actor, rental_id, "delivery", "Site", at(6), fee_cents=900)
    job_id = int(job["id"])
    with pytest.raises(StateError) as excinfo:
        complete_delivery(store, actor, job_id)
    assert excinfo.value.code == "bad_transition"

    dispatched = dispatch_delivery(store, actor, job_id)
    assert dispatched["status"] == "en_route"
    with pytest.raises(StateError):
        dispatch_delivery(store, actor, job_id)

    done = complete_delivery(store, actor, job_id, completed_at=at(6, 13))
    assert done["status"] == "done"
    assert done["completed_at"] == "2026-01-06T13:00:00Z"
    for move in (dispatch_delivery, complete_delivery, fail_delivery, cancel_delivery):
        with pytest.raises(StateError):
            move(store, actor, job_id)
    # The fee stands: the trip happened, so no reversal was written.
    assert [c["amount_cents"] for c in charges_for(store, rental_id)] == [900]
    assert audit_actions(store, "delivery", job_id) == [
        "delivery.schedule",
        "delivery.dispatch",
        "delivery.complete",
    ]


def test_complete_defaults_completed_at_to_now(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "now")
    job = schedule_delivery(store, actor, rental_id, "collection", "Site", at(8))
    dispatch_delivery(store, actor, int(job["id"]))
    done = complete_delivery(store, actor, int(job["id"]))
    assert done["completed_at"] is not None
    assert str(done["completed_at"]).endswith("Z")


def test_fail_en_route_reverses_fee_exactly_once(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "fail")
    job = schedule_delivery(
        store, actor, rental_id, "delivery", "Site", at(6), fee_cents=2750, note="gate code 4"
    )
    job_id = int(job["id"])
    dispatch_delivery(store, actor, job_id)
    failed = fail_delivery(store, actor, job_id, reason="no one on site")
    assert failed["status"] == "failed"
    assert failed["completed_at"] is None
    assert "no one on site" in str(failed["note"])
    assert failed["reversal_charge"]["amount_cents"] == -2750
    assert failed["reversal_charge"]["kind"] == "delivery"
    charges = charges_for(store, rental_id)
    assert [c["amount_cents"] for c in charges] == [2750, -2750]
    assert sum(int(c["amount_cents"]) for c in charges) == 0
    assert "reversal (failed): no one on site" in str(charges[1]["note"])

    with pytest.raises(StateError):
        fail_delivery(store, actor, job_id)
    assert len(charges_for(store, rental_id)) == 2
    assert audit_actions(store, "delivery", job_id) == [
        "delivery.schedule",
        "delivery.dispatch",
        "delivery.failed",
    ]
    # A retry may now be scheduled, and it charges its own fee.
    retry = schedule_delivery(store, actor, rental_id, "delivery", "Site", at(7), fee_cents=2750)
    assert retry["status"] == "scheduled"
    assert sum(int(c["amount_cents"]) for c in charges_for(store, rental_id)) == 2750


def test_fail_scheduled_free_job_writes_no_reversal(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "failfree")
    job = schedule_delivery(store, actor, rental_id, "collection", "Site", at(8))
    failed = fail_delivery(store, actor, int(job["id"]), reason="customer kept the kit")
    assert failed["status"] == "failed"
    assert failed["reversal_charge"] is None
    assert charges_for(store, rental_id) == []


def test_cancel_scheduled_reverses_fee_but_en_route_cannot_cancel(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "cancel")
    job = schedule_delivery(store, actor, rental_id, "collection", "Site", at(8), fee_cents=1500)
    cancelled = cancel_delivery(store, actor, int(job["id"]), reason="customer returning it")
    assert cancelled["status"] == "cancelled"
    assert cancelled["reversal_charge"]["amount_cents"] == -1500
    assert sum(int(c["amount_cents"]) for c in charges_for(store, rental_id)) == 0
    assert audit_actions(store, "delivery", int(job["id"])) == [
        "delivery.schedule",
        "delivery.cancelled",
    ]

    other = seed_rental(store, "cancel2")
    moving = schedule_delivery(store, actor, other, "delivery", "Site", at(6), fee_cents=800)
    dispatch_delivery(store, actor, int(moving["id"]))
    with pytest.raises(StateError) as excinfo:
        cancel_delivery(store, actor, int(moving["id"]))
    assert excinfo.value.code == "bad_transition"
    # The refused cancel left the job and its fee untouched.
    assert list_deliveries(store, rental_id=other)[0]["status"] == "en_route"
    assert [c["amount_cents"] for c in charges_for(store, other)] == [800]


def test_unknown_delivery_id_is_not_found(store: Store, actor: str) -> None:
    for move in (dispatch_delivery, complete_delivery, fail_delivery, cancel_delivery):
        with pytest.raises(NotFoundError):
            move(store, actor, 4242)


def test_list_deliveries_filters_and_orders(store: Store, actor: str) -> None:
    first_rental = seed_rental(store, "list1")
    second_rental = seed_rental(store, "list2")
    late = schedule_delivery(store, actor, first_rental, "collection", "Site", at(8, 12))
    early = schedule_delivery(store, actor, second_rental, "delivery", "Depot", at(6, 8))
    middle = schedule_delivery(store, actor, first_rental, "delivery", "Site", at(6, 15))
    dispatch_delivery(store, actor, int(early["id"]))

    everything = list_deliveries(store)
    assert [job["id"] for job in everything] == [early["id"], middle["id"], late["id"]]
    assert [job["id"] for job in list_deliveries(store, rental_id=first_rental)] == [
        middle["id"],
        late["id"],
    ]
    assert [job["id"] for job in list_deliveries(store, status="en_route")] == [early["id"]]
    assert [job["id"] for job in list_deliveries(store, on_date=date(2026, 1, 6))] == [
        early["id"],
        middle["id"],
    ]
    assert [job["id"] for job in list_deliveries(store, on_date="2026-01-08")] == [late["id"]]
    assert list_deliveries(store, on_date="2026-01-07") == []
    with pytest.raises(ValidationError):
        list_deliveries(store, status="lost")
    with pytest.raises(ValidationError):
        list_deliveries(store, on_date="06/01/2026")


def test_manifest_groups_counts_and_fees_by_status(store: Store, actor: str) -> None:
    done_rental = seed_rental(store, "man1")
    done = schedule_delivery(store, actor, done_rental, "delivery", "A", at(6, 10), fee_cents=1500)
    dispatch_delivery(store, actor, int(done["id"]))
    complete_delivery(store, actor, int(done["id"]), completed_at=at(6, 11))

    moving_rental = seed_rental(store, "man2")
    moving = schedule_delivery(
        store, actor, moving_rental, "delivery", "B", at(6, 8), fee_cents=2000
    )
    dispatch_delivery(store, actor, int(moving["id"]))

    waiting_rental = seed_rental(store, "man3")
    schedule_delivery(store, actor, waiting_rental, "collection", "C", at(6, 12), fee_cents=500)

    failed_rental = seed_rental(store, "man4")
    failed = schedule_delivery(
        store, actor, failed_rental, "delivery", "D", at(6, 9), fee_cents=700
    )
    fail_delivery(store, actor, int(failed["id"]), reason="road closed")

    cancelled_rental = seed_rental(store, "man5")
    cancelled = schedule_delivery(
        store, actor, cancelled_rental, "collection", "E", at(6, 13), fee_cents=300
    )
    cancel_delivery(store, actor, int(cancelled["id"]))

    # Another day's job must not leak into the manifest.
    other_rental = seed_rental(store, "man6")
    schedule_delivery(store, actor, other_rental, "delivery", "F", at(7, 10), fee_cents=999)

    manifest = delivery_manifest(store, date(2026, 1, 6))
    assert manifest["date"] == "2026-01-06"
    assert manifest["by_status"] == {
        "scheduled": {"count": 1, "fee_cents": 500},
        "en_route": {"count": 1, "fee_cents": 2000},
        "done": {"count": 1, "fee_cents": 1500},
        "failed": {"count": 1, "fee_cents": 700},
        "cancelled": {"count": 1, "fee_cents": 300},
    }
    assert manifest["total_count"] == 5
    assert manifest["total_fee_cents"] == 5000
    # Failed and cancelled fees were reversed, so they earn nothing.
    assert manifest["net_fee_cents"] == 4000
    assert [job["scheduled_at"] for job in manifest["deliveries"]] == [
        "2026-01-06T08:00:00Z",
        "2026-01-06T09:00:00Z",
        "2026-01-06T10:00:00Z",
        "2026-01-06T12:00:00Z",
        "2026-01-06T13:00:00Z",
    ]


def test_manifest_of_a_quiet_day_is_zero_filled(store: Store) -> None:
    manifest = delivery_manifest(store, "2026-02-01")
    assert manifest["date"] == "2026-02-01"
    assert manifest["deliveries"] == []
    assert manifest["total_count"] == 0
    assert manifest["total_fee_cents"] == 0
    assert manifest["net_fee_cents"] == 0
    assert set(manifest["by_status"]) == {
        "scheduled",
        "en_route",
        "done",
        "failed",
        "cancelled",
    }
    assert all(entry == {"count": 0, "fee_cents": 0} for entry in manifest["by_status"].values())
    with pytest.raises(ValidationError):
        delivery_manifest(store, "2026-13-01")


def test_huge_fee_and_ids_are_typed_refusals(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "HUGE")
    with pytest.raises(ValidationError) as caught:
        schedule_delivery(
            store, actor, rental_id, "delivery", "1 Yard Way", at(6), fee_cents=10**30
        )
    assert caught.value.code == "bad_money"
    assert list_deliveries(store) == []
    assert charges_for(store, rental_id) == []
    huge = 10**30
    for call in (
        lambda: schedule_delivery(store, actor, huge, "delivery", "1 Yard Way", at(6)),
        lambda: dispatch_delivery(store, actor, huge),
        lambda: complete_delivery(store, actor, huge),
        lambda: fail_delivery(store, actor, huge),
        lambda: cancel_delivery(store, actor, huge),
        lambda: list_deliveries(store, rental_id=huge),
    ):
        with pytest.raises(ValidationError) as caught:
            call()
        assert caught.value.code == "bad_int"


def test_fractional_instants_are_refused_not_truncated(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "FRAC")
    fractional = datetime(2026, 1, 6, 10, 0, 0, 500000, tzinfo=UTC)
    with pytest.raises(ValidationError) as caught:
        schedule_delivery(store, actor, rental_id, "delivery", "1 Yard Way", fractional)
    assert caught.value.code == "bad_time"
    job = schedule_delivery(store, actor, rental_id, "delivery", "1 Yard Way", at(6))
    dispatch_delivery(store, actor, int(job["id"]))
    with pytest.raises(ValidationError) as caught:
        complete_delivery(store, actor, int(job["id"]), completed_at=fractional)
    assert caught.value.code == "bad_time"


def test_manifest_on_last_representable_day(store: Store) -> None:
    manifest = delivery_manifest(store, date(9999, 12, 31))
    assert manifest["date"] == "9999-12-31"
    assert manifest["total_count"] == 0
    assert list_deliveries(store, on_date=date(9999, 12, 31)) == []


def test_absurd_digit_counts_are_typed_not_raw(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "ABSURD")
    absurd = 10**5000
    for call in (
        lambda: schedule_delivery(store, actor, absurd, "delivery", "1 Yard Way", at(6)),
        lambda: dispatch_delivery(store, actor, absurd),
        lambda: schedule_delivery(
            store, actor, rental_id, "delivery", "1 Yard Way", at(6), fee_cents=-absurd
        ),
        lambda: schedule_delivery(
            store, actor, rental_id, "delivery", "1 Yard Way", at(6), fee_cents=absurd
        ),
    ):
        with pytest.raises(ValidationError):
            call()
    assert list_deliveries(store) == []


def test_completion_before_schedule_is_refused(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "EARLY")
    job = schedule_delivery(store, actor, rental_id, "delivery", "1 Yard Way", at(6, 10))
    dispatch_delivery(store, actor, int(job["id"]))
    with pytest.raises(ValidationError) as caught:
        complete_delivery(store, actor, int(job["id"]), completed_at=at(6, 9))
    assert caught.value.code == "bad_time"
    assert list_deliveries(store)[0]["status"] == "en_route"


def test_dispatch_and_complete_after_rental_returned_are_refused(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "BACK")
    job = schedule_delivery(
        store, actor, rental_id, "collection", "1 Yard Way", at(7), fee_cents=1500
    )
    # The customer brings the equipment back themselves.
    store.connection.execute(
        "UPDATE rentals SET status = 'returned', returned_at = '2026-01-07T09:00:00Z' WHERE id = ?",
        (rental_id,),
    )
    with pytest.raises(StateError) as caught:
        dispatch_delivery(store, actor, int(job["id"]))
    assert caught.value.code == "rental_not_out"
    assert list_deliveries(store)[0]["status"] == "scheduled"
    # Failing the job still works, so the fee can be reversed.
    failed = fail_delivery(store, actor, int(job["id"]), reason="already back")
    assert failed["reversal_charge"]["amount_cents"] == -1500

    store.connection.execute(
        "UPDATE rentals SET status = 'out', returned_at = NULL WHERE id = ?",
        (rental_id,),
    )
    second = schedule_delivery(
        store, actor, rental_id, "delivery", "1 Yard Way", at(7), fee_cents=2000
    )
    dispatch_delivery(store, actor, int(second["id"]))
    store.connection.execute(
        "UPDATE rentals SET status = 'returned', returned_at = '2026-01-07T12:00:00Z' WHERE id = ?",
        (rental_id,),
    )
    with pytest.raises(StateError) as caught:
        complete_delivery(store, actor, int(second["id"]), completed_at=at(7, 13))
    assert caught.value.code == "rental_not_out"
    statuses = {row["id"]: row["status"] for row in list_deliveries(store)}
    assert statuses[second["id"]] == "en_route"
    # The fee is not kept for a trip that cannot have happened: failing
    # the job reverses it exactly.
    failed = fail_delivery(store, actor, int(second["id"]), reason="already back")
    assert failed["reversal_charge"]["amount_cents"] == -2000


class _NoOffset(tzinfo):
    """A tzinfo that reports no offset: the datetime is naive in effect."""

    def utcoffset(self, moment: datetime | None) -> timedelta | None:
        return None

    def dst(self, moment: datetime | None) -> timedelta | None:
        return None

    def tzname(self, moment: datetime | None) -> str | None:
        return None


def test_offsetless_tzinfo_is_typed_not_raw(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "TZ")
    scheduled = datetime(2026, 1, 6, 10, tzinfo=_NoOffset())
    with pytest.raises(ValidationError) as caught:
        schedule_delivery(store, actor, rental_id, "delivery", "1 Yard Way", scheduled)
    assert caught.value.code == "bad_time"
    assert list_deliveries(store) == []
    job = schedule_delivery(store, actor, rental_id, "delivery", "1 Yard Way", at(6))
    dispatch_delivery(store, actor, int(job["id"]))
    completed = datetime(2026, 1, 6, 11, tzinfo=_NoOffset())
    with pytest.raises(ValidationError) as caught:
        complete_delivery(store, actor, int(job["id"]), completed_at=completed)
    assert caught.value.code == "bad_time"
    assert list_deliveries(store)[0]["status"] == "en_route"


def test_absurd_kind_and_status_are_typed_not_raw(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "CHOICE")
    absurd = 10**5000
    for call in (
        lambda: schedule_delivery(store, actor, rental_id, absurd, "Site", at(6)),
        lambda: schedule_delivery(store, actor, rental_id, None, "Site", at(6)),
        lambda: list_deliveries(store, status=absurd),
        lambda: list_deliveries(store, status=["done"]),
    ):
        with pytest.raises(ValidationError) as caught:
            call()
        assert caught.value.code == "bad_choice"
        # The offending value is never rendered into the message.
        assert "must be one of" in str(caught.value)
    assert list_deliveries(store) == []


class _RaisingOffset(tzinfo):
    def utcoffset(self, moment: datetime | None) -> timedelta | None:
        raise RuntimeError("broken tzinfo")


class _TextOffset(tzinfo):
    def utcoffset(self, moment: datetime | None) -> timedelta | None:
        return "+01:00"  # type: ignore[return-value]


class _HugeOffset(tzinfo):
    def utcoffset(self, moment: datetime | None) -> timedelta | None:
        return timedelta(hours=24)


def test_broken_tzinfo_is_typed_not_raw(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "BROKEN")
    for broken in (_RaisingOffset(), _TextOffset(), _HugeOffset()):
        scheduled = datetime(2026, 1, 6, 10, tzinfo=broken)
        with pytest.raises(ValidationError) as caught:
            schedule_delivery(store, actor, rental_id, "delivery", "Site", scheduled)
        assert caught.value.code == "bad_time"
    assert list_deliveries(store) == []
    job = schedule_delivery(store, actor, rental_id, "delivery", "Site", at(6))
    dispatch_delivery(store, actor, int(job["id"]))
    for broken in (_RaisingOffset(), _TextOffset(), _HugeOffset()):
        completed = datetime(2026, 1, 6, 11, tzinfo=broken)
        with pytest.raises(ValidationError) as caught:
            complete_delivery(store, actor, int(job["id"]), completed_at=completed)
        assert caught.value.code == "bad_time"
    assert list_deliveries(store)[0]["status"] == "en_route"


def test_none_note_and_reason_are_refused_not_defaulted(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "NONETEXT")
    with pytest.raises(ValidationError) as caught:
        schedule_delivery(store, actor, rental_id, "delivery", "Site", at(6), note=None)
    assert caught.value.code == "bad_text"
    assert list_deliveries(store) == []
    job = schedule_delivery(store, actor, rental_id, "delivery", "Site", at(6), fee_cents=900)
    for close in (fail_delivery, cancel_delivery):
        with pytest.raises(ValidationError) as caught:
            close(store, actor, int(job["id"]), reason=None)
        assert caught.value.code == "bad_text"
    # Neither refusal closed the job or reversed its fee.
    assert list_deliveries(store)[0]["status"] == "scheduled"
    assert [c["amount_cents"] for c in charges_for(store, rental_id)] == [900]
