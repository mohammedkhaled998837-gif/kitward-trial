"""Condition photo register and exact checkout/return pair gaps."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from conftest import insert_reservation, raises_code, seed_fleet
from kitward import asset_photos
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

UTC = timezone.utc
CHECKOUT = datetime(2026, 2, 2, 9, 0, tzinfo=UTC)
RETURN = datetime(2026, 2, 4, 9, 0, tzinfo=UTC)


def make_rental(
    store: Store,
    customer_id: int,
    asset_ids: list[int],
    *,
    status: str = "returned",
    returned_at: str | None = "2026-02-04T09:00:00Z",
) -> int:
    reservation_id = insert_reservation(
        store,
        customer_id,
        [(asset_id, 10_000) for asset_id in asset_ids],
        starts_at="2026-02-02T09:00:00Z",
        ends_at="2026-02-04T09:00:00Z",
        quoted_cents=20_000,
    )
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, created_at) VALUES (?, '2026-02-02T09:00:00Z', "
        "'2026-02-04T09:00:00Z', ?, ?, '2026-02-02T09:00:00Z')",
        (reservation_id, returned_at, status),
    )
    return int(cursor.lastrowid or 0)


def audit_count(store: Store) -> int:
    row = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert row is not None
    return int(row["n"])


@pytest.fixture()
def world(store: Store) -> dict[str, Any]:
    """Three hires: complete pair, checkout only, still out with nothing.

    Rental 1 (GEN-1 + DRILL-1, returned): GEN-1 has two checkout photos
    and one return photo, DRILL-1 has checkout only. Rental 2 (GEN-2,
    returned): no photos at all. Rental 3 (SAW-1, still out): checkout
    photo present, return side pending.
    """
    seed_fleet(store)
    complete = make_rental(store, 1, [1, 3])
    bare = make_rental(store, 2, [2])
    out = make_rental(store, 1, [4], status="out", returned_at=None)
    asset_photos.register_photo(
        store,
        "sam",
        "GEN-1",
        "photos/gen1-out-front.jpg",
        "checkout",
        CHECKOUT,
        rental_id=complete,
        note="front panel",
    )
    asset_photos.register_photo(
        store,
        "sam",
        "GEN-1",
        "photos/gen1-out-side.jpg",
        "checkout",
        CHECKOUT,
        rental_id=complete,
    )
    asset_photos.register_photo(
        store,
        "jo",
        "GEN-1",
        "photos/gen1-back.jpg",
        "return",
        RETURN,
        rental_id=complete,
    )
    asset_photos.register_photo(
        store,
        "sam",
        "DRILL-1",
        "photos/drill-out.jpg",
        "checkout",
        CHECKOUT,
        rental_id=complete,
    )
    asset_photos.register_photo(
        store,
        "sam",
        "SAW-1",
        "photos/saw-out.jpg",
        "checkout",
        CHECKOUT,
        rental_id=out,
    )
    asset_photos.register_photo(
        store,
        "jo",
        "GEN-2",
        "photos/gen2-inspection.jpg",
        "inspection",
        datetime(2026, 2, 3, 10, 0, tzinfo=UTC),
    )
    return {"complete": complete, "bare": bare, "out": out}


def test_register_shape_and_marker(store: Store, world: dict[str, Any]) -> None:
    photo = asset_photos.register_photo(
        store,
        "sam",
        "GEN-2",
        "photos/gen2-back.jpg",
        "return",
        "2026-02-04T11:30:00+02:00",
        rental_id=world["bare"],
        note="  scuffed guard  ",
    )
    assert photo["asset_code"] == "GEN-2"
    assert photo["asset_name"] == "Generator 9kW"
    assert photo["depot_code"] == "NORTH"
    assert photo["category_code"] == "POWER"
    assert photo["kind"] == "return"
    assert photo["reference"] == "photos/gen2-back.jpg"
    # Offset normalised to UTC; note stripped.
    assert photo["taken_at"] == "2026-02-04T09:30:00Z"
    assert photo["rental_id"] == world["bare"]
    assert photo["note"] == "scuffed guard"
    assert photo["registered_by"] == "sam"
    assert photo["readable"] is True
    row = store.fetch_one(
        "SELECT action, entity, entity_id FROM audit_log WHERE id = ?", (photo["id"],)
    )
    assert row == {"action": "asset_photo.registered", "entity": "asset", "entity_id": 2}


def test_missing_pairs_exact(store: Store, world: dict[str, Any]) -> None:
    report = asset_photos.missing_pairs(store)
    assert report["rentals_checked"] == 3
    assert report["complete_rentals"] == 1
    assert report["incomplete_rentals"] == 2
    assert report["lines_checked"] == 4
    assert report["complete_lines"] == 2
    assert report["missing_checkout"] == 1
    assert report["missing_return"] == 2
    assert report["unreadable_records"] == 0
    by_id = {entry["rental_id"]: entry for entry in report["rentals"]}
    first = by_id[world["complete"]]
    assert first["customer_code"] == "CUST-1"
    assert first["status"] == "returned"
    assert first["complete"] is False
    lines = {line["asset_code"]: line for line in first["lines"]}
    # Two checkout angles still complete the side once.
    assert lines["GEN-1"] == {
        "asset_code": "GEN-1",
        "depot_code": "NORTH",
        "checkout_photos": 2,
        "return_photos": 1,
        "return_pending": False,
        "missing": [],
        "complete": True,
    }
    assert lines["DRILL-1"]["missing"] == ["return"]
    assert lines["DRILL-1"]["complete"] is False
    bare = by_id[world["bare"]]
    # The inspection photo on GEN-2 completes neither side.
    assert bare["lines"][0]["missing"] == ["checkout", "return"]
    out = by_id[world["out"]]
    assert out["complete"] is True
    assert out["lines"][0]["return_pending"] is True
    assert out["lines"][0]["missing"] == []


def test_missing_pairs_single_rental_and_unknown(store: Store, world: dict[str, Any]) -> None:
    report = asset_photos.missing_pairs(store, world["out"])
    assert report["rentals_checked"] == 1
    assert report["complete_rentals"] == 1
    assert report["missing_checkout"] == 0
    assert report["missing_return"] == 0
    with raises_code(NotFoundError, "rental_not_found"):
        asset_photos.missing_pairs(store, 999)
    with raises_code(ValidationError, "bad_int"):
        asset_photos.missing_pairs(store, 10**30)


def test_list_filters(store: Store, world: dict[str, Any]) -> None:
    assert len(asset_photos.list_photos(store)) == 6
    gen1 = asset_photos.list_photos(store, "GEN-1")
    assert [photo["reference"] for photo in gen1] == [
        "photos/gen1-out-front.jpg",
        "photos/gen1-out-side.jpg",
        "photos/gen1-back.jpg",
    ]
    checkouts = asset_photos.list_photos(store, kind="checkout")
    assert len(checkouts) == 4
    rental = asset_photos.list_photos(store, rental_id=world["complete"])
    assert len(rental) == 4
    assert asset_photos.list_photos(store, "GEN-2", kind="return") == []
    with raises_code(NotFoundError, "asset_not_found"):
        asset_photos.list_photos(store, "NOPE-1")
    with raises_code(NotFoundError, "rental_not_found"):
        asset_photos.list_photos(store, rental_id=999)
    with raises_code(ValidationError, "bad_choice"):
        asset_photos.list_photos(store, kind="delivery")


def test_duplicate_reference_refused_but_angles_allowed(
    store: Store, world: dict[str, Any]
) -> None:
    before = audit_count(store)
    with raises_code(ConflictError, "duplicate_photo"):
        asset_photos.register_photo(
            store,
            "sam",
            "GEN-1",
            "photos/gen1-out-front.jpg",
            "checkout",
            CHECKOUT,
            rental_id=world["complete"],
        )
    assert audit_count(store) == before
    # Same reference under another kind is a different record.
    photo = asset_photos.register_photo(
        store,
        "sam",
        "GEN-1",
        "photos/gen1-out-front.jpg",
        "inspection",
        CHECKOUT,
        rental_id=world["complete"],
    )
    assert photo["kind"] == "inspection"


def test_rental_link_rules(store: Store, world: dict[str, Any]) -> None:
    before = audit_count(store)
    with raises_code(ValidationError, "rental_required"):
        asset_photos.register_photo(store, "sam", "GEN-1", "photos/x.jpg", "checkout", CHECKOUT)
    with raises_code(ValidationError, "rental_required"):
        asset_photos.register_photo(store, "sam", "GEN-1", "photos/x.jpg", "return", RETURN)
    with raises_code(NotFoundError, "rental_not_found"):
        asset_photos.register_photo(
            store, "sam", "GEN-1", "photos/x.jpg", "checkout", CHECKOUT, rental_id=999
        )
    with raises_code(ValidationError, "asset_not_on_rental"):
        asset_photos.register_photo(
            store,
            "sam",
            "SAW-1",
            "photos/x.jpg",
            "checkout",
            CHECKOUT,
            rental_id=world["complete"],
        )
    with raises_code(ValidationError, "bad_int"):
        asset_photos.register_photo(
            store,
            "sam",
            "GEN-1",
            "photos/x.jpg",
            "checkout",
            CHECKOUT,
            rental_id=10**30,
        )
    assert audit_count(store) == before


def test_timing_rules(store: Store, world: dict[str, Any]) -> None:
    before = audit_count(store)
    # Return photo while the rental is still out.
    with raises_code(StateError, "rental_not_returned"):
        asset_photos.register_photo(
            store,
            "sam",
            "SAW-1",
            "photos/saw-back.jpg",
            "return",
            RETURN,
            rental_id=world["out"],
        )
    # Return photo taken before the return stamp.
    with raises_code(ValidationError, "bad_time"):
        asset_photos.register_photo(
            store,
            "sam",
            "GEN-2",
            "photos/gen2-early.jpg",
            "return",
            datetime(2026, 2, 4, 8, 59, 59, tzinfo=UTC),
            rental_id=world["bare"],
        )
    # Checkout photo taken after the asset came back.
    with raises_code(ValidationError, "bad_time"):
        asset_photos.register_photo(
            store,
            "sam",
            "GEN-2",
            "photos/gen2-late.jpg",
            "checkout",
            datetime(2026, 2, 4, 9, 0, 1, tzinfo=UTC),
            rental_id=world["bare"],
        )
    assert audit_count(store) == before
    # Boundaries: checkout at the return instant and return at the
    # return instant are both accepted; preparation photos may predate
    # the checkout stamp.
    asset_photos.register_photo(
        store,
        "sam",
        "GEN-2",
        "photos/gen2-prep.jpg",
        "checkout",
        datetime(2026, 2, 2, 8, 30, tzinfo=UTC),
        rental_id=world["bare"],
    )
    asset_photos.register_photo(
        store,
        "sam",
        "GEN-2",
        "photos/gen2-back.jpg",
        "return",
        RETURN,
        rental_id=world["bare"],
    )
    report = asset_photos.missing_pairs(store, world["bare"])
    assert report["complete_rentals"] == 1


def test_bad_input_matrix_writes_nothing(store: Store, world: dict[str, Any]) -> None:
    before = audit_count(store)
    cases: list[tuple[dict[str, Any], type[Exception], str]] = [
        ({"actor": " "}, ValidationError, "blank"),
        ({"asset_code": "NOPE-1"}, NotFoundError, "asset_not_found"),
        ({"asset_code": "bad code!"}, ValidationError, "bad_code"),
        ({"reference": " "}, ValidationError, "blank"),
        ({"reference": "x" * 501}, ValidationError, "too_long"),
        ({"kind": "delivery"}, ValidationError, "bad_choice"),
        ({"at": datetime(2026, 2, 2, 9, 0)}, ValidationError, "bad_time"),
        (
            {"at": datetime(2026, 2, 2, 9, 0, 0, 500000, tzinfo=UTC)},
            ValidationError,
            "bad_time",
        ),
        ({"at": "not a time"}, ValidationError, "bad_time"),
        ({"note": "x" * 501}, ValidationError, "too_long"),
    ]
    for overrides, error, code in cases:
        kwargs: dict[str, Any] = {
            "actor": "sam",
            "asset_code": "GEN-1",
            "reference": "photos/new.jpg",
            "kind": "inspection",
            "at": CHECKOUT,
        }
        kwargs.update(overrides)
        with raises_code(error, code):
            asset_photos.register_photo(store, **kwargs)
    assert audit_count(store) == before


def test_corrupt_marker_satisfies_nothing(store: Store, world: dict[str, Any]) -> None:
    with store.transaction():
        store.audit("sam", asset_photos.REGISTERED_ACTION, "asset", 3, "not json")
        store.audit(
            "sam",
            asset_photos.REGISTERED_ACTION,
            "asset",
            3,
            '{"kind": "return", "reference": "photos/fake.jpg", '
            '"taken_at": "2026-02-04T09:00:00Z", "rental_id": null, "note": ""}',
        )
    listed = asset_photos.list_photos(store, "DRILL-1")
    assert [photo["readable"] for photo in listed] == [True, False, False]
    report = asset_photos.missing_pairs(store, world["complete"])
    assert report["unreadable_records"] == 2
    lines = {line["asset_code"]: line for line in report["rentals"][0]["lines"]}
    assert lines["DRILL-1"]["missing"] == ["return"]


def test_reads_write_nothing(store: Store, world: dict[str, Any]) -> None:
    before = audit_count(store)
    asset_photos.list_photos(store)
    asset_photos.missing_pairs(store)
    assert audit_count(store) == before


def test_empty_store(store: Store) -> None:
    assert asset_photos.list_photos(store) == []
    report = asset_photos.missing_pairs(store)
    assert report["rentals"] == []
    assert report["rentals_checked"] == 0
    assert report["lines_checked"] == 0
    assert report["missing_checkout"] == 0
    assert report["missing_return"] == 0
