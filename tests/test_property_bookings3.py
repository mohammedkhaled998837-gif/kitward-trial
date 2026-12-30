"""Listing, expiry, instant and blocked-customer booking laws.

Companion to test_property_bookings2, which pins the selection,
pricing-rule, blocker and atomicity laws and defines the shared
fleet figures and snapshot helper used here:

- the listing and expiry laws: filters return exactly the modelled
  rows in window order, and expiring at increasing instants partitions
  the stale drafts/confirmed bookings with no double counting;
- the instant law: the same instant written in any offset is the same
  booking window, and hostile inputs refuse typed with no trace;
- the blocked-customer law: a blocked customer may draft at exact
  figures but never confirms.
"""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

from conftest import (
    START,
    OffsetlessTz,
    audit_actions,
    audit_count,
    insert_reservation,
    raises_code,
    seed_fleet,
    stamp,
)
from kitward import bookings
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.store import Store
from test_property_bookings2 import FLEET_DEPOSITS, FLEET_RATES, snapshot

# ---------------------------------------------------------------------------
# The listing and expiry laws
# ---------------------------------------------------------------------------


def test_listing_filters_return_the_modelled_rows(store: Store, actor: str) -> None:
    seed_fleet(store)
    rng = random.Random(60606)
    statuses = ["draft", "confirmed", "cancelled", "fulfilled", "expired"]
    model: list[dict[str, object]] = []
    for _ in range(60):
        starts = START + timedelta(hours=rng.randint(-240, 240))
        ends = starts + timedelta(hours=rng.randint(1, 96))
        customer_id = rng.choice([1, 2])
        status = rng.choice(statuses)
        reservation_id = insert_reservation(
            store,
            customer_id,
            [(1, 10000)],
            starts_at=stamp(starts),
            ends_at=stamp(ends),
            status=status,
            quoted_cents=10000,
        )
        model.append(
            {
                "id": reservation_id,
                "status": status,
                "customer_code": "CUST-1" if customer_id == 1 else "CUST-2",
                "starts_at": stamp(starts),
            }
        )
    model.sort(key=lambda row: (str(row["starts_at"]), int(row["id"])))  # type: ignore[arg-type]

    def ids(rows: list[dict[str, object]]) -> list[int]:
        return [int(row["id"]) for row in rows]

    assert ids(bookings.list_reservations(store)) == ids(model)
    for status in statuses:
        expected = [row for row in model if row["status"] == status]
        assert ids(bookings.list_reservations(store, status=status)) == ids(expected), status
    for customer in ("CUST-1", "CUST-2"):
        expected = [row for row in model if row["customer_code"] == customer]
        assert ids(bookings.list_reservations(store, customer_code=customer)) == ids(expected), (
            customer
        )
        for status in statuses:
            both = [row for row in expected if row["status"] == status]
            assert ids(
                bookings.list_reservations(store, status=status, customer_code=customer)
            ) == ids(both), (customer, status)
    # An unknown customer simply has no bookings; a bad status is a
    # typed refusal that never echoes an absurd value back.
    assert bookings.list_reservations(store, customer_code="CUST-NOPE") == []
    with raises_code(ValidationError, "bad_choice") as caught:
        bookings.list_reservations(store, status="pending")  # type: ignore[arg-type]
    assert "pending" not in str(caught.value) or "must be one of" in str(caught.value)
    with raises_code(ValidationError, "bad_choice") as caught:
        bookings.list_reservations(store, status=10**5000)  # type: ignore[arg-type]
    assert len(str(caught.value)) < 200


def test_expiry_partitions_the_stale_bookings(store: Store, actor: str) -> None:
    seed_fleet(store)
    rng = random.Random(112233)
    statuses = ["draft", "confirmed", "cancelled", "fulfilled", "expired"]
    model: dict[int, dict[str, object]] = {}
    for _ in range(80):
        ends = START + timedelta(hours=rng.randint(-96, 240))
        starts = ends - timedelta(hours=rng.randint(1, 72))
        status = rng.choice(statuses)
        reservation_id = insert_reservation(
            store,
            1,
            [(1, 10000)],
            starts_at=stamp(starts),
            ends_at=stamp(ends),
            status=status,
            quoted_cents=10000,
        )
        model[reservation_id] = {"status": status, "ends": ends}
    thresholds = [START + timedelta(hours=hours) for hours in (-120, -48, 0, 48, 120, 336)]
    total_expired = 0
    for now in thresholds:
        stale = [
            reservation_id
            for reservation_id, record in model.items()
            if record["status"] in ("draft", "confirmed") and record["ends"] <= now  # type: ignore[operator]
        ]
        assert bookings.expire_reservations(store, actor, now) == len(stale), now
        # Expiring again at the same instant expires nothing twice.
        assert bookings.expire_reservations(store, actor, now) == 0, now
        for reservation_id in stale:
            model[reservation_id]["status"] = "expired"
        total_expired += len(stale)
        listed = {int(row["id"]): str(row["status"]) for row in bookings.list_reservations(store)}
        assert listed == {
            reservation_id: str(record["status"]) for reservation_id, record in model.items()
        }, now
        assert audit_count(store) == total_expired, now
    # Every draft/confirmed booking has expired by the last threshold;
    # cancelled and fulfilled were never touched.
    assert all(record["status"] not in ("draft", "confirmed") for record in model.values())


# ---------------------------------------------------------------------------
# The instant and blocked-customer laws
# ---------------------------------------------------------------------------


def test_same_instant_in_any_offset_is_the_same_window(store: Store, actor: str) -> None:
    seed_fleet(store)
    offsets = [
        timezone.utc,
        timezone(timedelta(hours=5, minutes=30)),
        timezone(timedelta(hours=-8)),
        timezone(timedelta(hours=14)),
        timezone(timedelta(hours=-12)),
    ]
    starts_utc = START
    ends_utc = START + timedelta(days=3)
    drafts = []
    for offset in offsets:
        drafts.append(
            bookings.create_reservation(
                store,
                actor,
                "CUST-1",
                starts_utc.astimezone(offset),
                ends_utc.astimezone(offset),
                asset_codes=["GEN-1"],
            )
        )
    for draft in drafts:
        assert draft["starts_at"] == stamp(starts_utc)
        assert draft["ends_at"] == stamp(ends_utc)
        assert draft["quoted_cents"] == 3 * FLEET_RATES["GEN-1"]
        assert draft["deposit_cents"] == FLEET_DEPOSITS["GEN-1"]
    # Touching windows written in different offsets still only touch:
    # both confirm, and availability sees the seam exactly.
    first = bookings.create_reservation(
        store,
        actor,
        "CUST-1",
        starts_utc.astimezone(offsets[1]),
        ends_utc.astimezone(offsets[2]),
        asset_codes=["SAW-1"],
    )
    second = bookings.create_reservation(
        store,
        actor,
        "CUST-2",
        ends_utc.astimezone(offsets[3]),
        (ends_utc + timedelta(days=1)).astimezone(offsets[4]),
        asset_codes=["SAW-1"],
    )
    bookings.confirm_reservation(store, actor, int(first["id"]))
    bookings.confirm_reservation(store, actor, int(second["id"]))
    inside_first = {
        str(asset["code"])
        for asset in bookings.find_available_assets(store, starts_utc + timedelta(days=1), ends_utc)
    }
    assert "SAW-1" not in inside_first
    after_second = {
        str(asset["code"])
        for asset in bookings.find_available_assets(
            store, ends_utc + timedelta(days=1), ends_utc + timedelta(days=2)
        )
    }
    assert "SAW-1" in after_second


def test_hostile_inputs_refuse_typed_without_a_trace(store: Store, actor: str) -> None:
    seed_fleet(store)
    ends = START + timedelta(days=1)
    draft = bookings.create_reservation(store, actor, "CUST-1", START, ends, asset_codes=["GEN-1"])
    draft_id = int(draft["id"])
    bad_creates = [
        (
            lambda: bookings.create_reservation(
                store, actor, "CUST-1", datetime(2026, 2, 2, 9, 0), ends, asset_codes=["GEN-1"]
            ),
            "bad_time",
        ),
        (
            lambda: bookings.create_reservation(
                store,
                actor,
                "CUST-1",
                START.replace(microsecond=500000),
                ends,
                asset_codes=["GEN-1"],
            ),
            "bad_time",
        ),
        (
            lambda: bookings.create_reservation(
                store,
                actor,
                "CUST-1",
                START.replace(tzinfo=OffsetlessTz()),
                ends,
                asset_codes=["GEN-1"],
            ),
            "bad_time",
        ),
        (
            lambda: bookings.create_reservation(
                store, actor, "CUST-1", ends, START, asset_codes=["GEN-1"]
            ),
            "bad_window",
        ),
        (
            lambda: bookings.create_reservation(
                store, actor, "CUST-1", START, START, asset_codes=["GEN-1"]
            ),
            "bad_window",
        ),
        (
            lambda: bookings.create_reservation(
                store, actor, "CUST-1", START, ends, asset_codes=["GEN-1"], note=None
            ),
            "bad_text",
        ),  # type: ignore[arg-type]
        (
            lambda: bookings.create_reservation(
                store, actor, "CUST-1", START, ends, asset_codes="GEN-1"
            ),
            "bad_code",
        ),  # type: ignore[arg-type]
        (
            lambda: bookings.create_reservation(
                store, "", "CUST-1", START, ends, asset_codes=["GEN-1"]
            ),
            "blank",
        ),
        (
            lambda: bookings.create_reservation(
                store,
                actor,
                "CUST-1",
                START,
                ends,
                asset_codes=[f"X-{index}" for index in range(1001)],
            ),
            "selection_too_large",
        ),
    ]
    for attempt, code in bad_creates:
        before = snapshot(store)
        with raises_code(ValidationError, code):
            attempt()
        assert snapshot(store) == before, code
    for bad_id in (0, -1, True, 1.5, "1", 10**5000):
        before = snapshot(store)
        with raises_code(ValidationError, "bad_int"):
            bookings.confirm_reservation(store, actor, bad_id)  # type: ignore[arg-type]
        with raises_code(ValidationError, "bad_int"):
            bookings.cancel_reservation(store, actor, bad_id)  # type: ignore[arg-type]
        with raises_code(ValidationError, "bad_int"):
            bookings.get_reservation(store, bad_id)  # type: ignore[arg-type]
        assert snapshot(store) == before, repr(bad_id)[:20]
    before = snapshot(store)
    with raises_code(NotFoundError, "not_found"):
        bookings.confirm_reservation(store, actor, draft_id + 1000)
    with raises_code(NotFoundError, "not_found"):
        bookings.get_reservation(store, draft_id + 1000)
    assert snapshot(store) == before
    # The untouched draft still confirms after every refusal.
    assert bookings.confirm_reservation(store, actor, draft_id)["status"] == "confirmed"


def test_blocked_customer_drafts_but_never_confirms(store: Store, actor: str) -> None:
    seed_fleet(store)
    ends = START + timedelta(days=2)
    # A blocked customer may be quoted a draft at the exact figures...
    draft = bookings.create_reservation(
        store, actor, "CUST-BAD", START, ends, asset_codes=["GEN-1"]
    )
    assert draft["quoted_cents"] == 2 * FLEET_RATES["GEN-1"]
    before = snapshot(store)
    with raises_code(StateError, "customer_blocked"):
        bookings.confirm_reservation(store, actor, int(draft["id"]))
    assert snapshot(store) == before
    # ...and the draft can still be cancelled, audited in order.
    bookings.cancel_reservation(store, actor, int(draft["id"]))
    assert audit_actions(store, "reservation", int(draft["id"])) == [
        "reservation.created",
        "reservation.cancelled",
    ]
    # A draft made before the block is refused too, then confirms
    # unchanged once the customer is unblocked.
    early = bookings.create_reservation(
        store, actor, "CUST-1", START, ends, asset_codes=["DRILL-1"]
    )
    with store.transaction() as conn:
        conn.execute("UPDATE customers SET blocked = 1 WHERE code = 'CUST-1'")
    before = snapshot(store)
    with raises_code(StateError, "customer_blocked"):
        bookings.confirm_reservation(store, actor, int(early["id"]))
    assert snapshot(store) == before
    with store.transaction() as conn:
        conn.execute("UPDATE customers SET blocked = 0 WHERE code = 'CUST-1'")
    assert bookings.confirm_reservation(store, actor, int(early["id"]))["status"] == "confirmed"
    assert audit_actions(store, "reservation", int(early["id"])) == [
        "reservation.created",
        "reservation.confirmed",
    ]
