from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import START, at, raises_code
from kitward import bookings
from kitward.errors import ValidationError
from kitward.store import Store
from test_bookings import draft, seeded

__all__ = ["seeded"]


# -- hostile inputs ----------------------------------------------------------


def test_quote_beyond_storage_range_is_refused_typed(seeded: Store, actor: str) -> None:
    with seeded.transaction() as conn:
        conn.execute("UPDATE assets SET daily_rate_cents = ? WHERE code = 'GEN-1'", (10**18,))
    with raises_code(ValidationError, "bad_money"):
        draft(seeded, actor, assets=["GEN-1"], ends=at(days=30))
    assert seeded.fetch_all("SELECT * FROM reservations") == []


def test_oversized_selection_is_refused_before_lookup(seeded: Store, actor: str) -> None:
    with raises_code(ValidationError, "selection_too_large"):
        bookings.create_reservation(
            seeded,
            actor,
            "CUST-1",
            START,
            at(days=1),
            asset_codes=[f"ASSET-{index}" for index in range(1001)],
        )


def test_absurd_reservation_ids_are_refused_typed(seeded: Store, actor: str) -> None:
    absurd = 10**5000
    for bad_id in (absurd, -absurd):
        for call in (
            lambda bad_id=bad_id: bookings.get_reservation(seeded, bad_id),
            lambda bad_id=bad_id: bookings.confirm_reservation(seeded, actor, bad_id),
            lambda bad_id=bad_id: bookings.cancel_reservation(seeded, actor, bad_id),
        ):
            with raises_code(ValidationError, "bad_int"):
                call()


class _OffsetLess(tzinfo):
    """A tzinfo that reports no offset: naive in effect, not aware."""

    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None


def test_offset_less_tzinfo_is_refused_typed_at_every_entry_point(
    seeded: Store, actor: str
) -> None:
    # An offset-less tzinfo must not be read in the host's local zone:
    # the same wall time would expire (or free) different bookings
    # depending on where the process happens to run.
    result = draft(seeded, actor, ends=at(days=2), assets=["GEN-1"])
    offset_less_end = at(days=2).replace(tzinfo=_OffsetLess())
    with raises_code(ValidationError, "bad_time"):
        bookings.expire_reservations(seeded, actor, offset_less_end)
    assert bookings.get_reservation(seeded, result["id"])["status"] == "draft"
    with raises_code(ValidationError, "bad_time"):
        bookings.find_available_assets(seeded, START.replace(tzinfo=_OffsetLess()), offset_less_end)
    with raises_code(ValidationError, "bad_time"):
        bookings.create_reservation(
            seeded,
            actor,
            "CUST-1",
            START.replace(tzinfo=_OffsetLess()),
            offset_less_end,
            asset_codes=["GEN-2"],
        )


def test_list_reservations_absurd_status_is_refused_typed(seeded: Store) -> None:
    # Rendering an absurd status into the error message must not trip
    # the int-to-text limit or echo an unbounded string back.
    with raises_code(ValidationError, "bad_choice"):
        bookings.list_reservations(seeded, status=10**5000)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_choice") as raised:
        bookings.list_reservations(seeded, status="x" * 10000)
    assert len(raised.value.message) < 500


@pytest.mark.parametrize("field", ["asset_codes", "kit_codes"])
def test_oversized_selection_is_refused_before_code_validation(
    seeded: Store, actor: str, field: str
) -> None:
    # The size cap is checked before each code is validated, so an
    # oversized selection is refused as oversized even when its first
    # code is also malformed, without scanning the whole list first.
    codes = ["bad code!"] + ["GEN-1"] * 1000
    with raises_code(ValidationError, "selection_too_large"):
        bookings.create_reservation(seeded, actor, "CUST-1", START, at(days=1), **{field: codes})
    assert seeded.fetch_all("SELECT * FROM reservations") == []


def test_non_text_note_is_refused_not_defaulted(seeded: Store, actor: str) -> None:
    # A note that is not text must be refused, never silently stored
    # as an empty note the caller never wrote.
    for bad_note in (None, 123, b"note"):
        with raises_code(ValidationError, "bad_text"):
            bookings.create_reservation(
                seeded,
                actor,
                "CUST-1",
                START,
                at(days=1),
                asset_codes=["GEN-1"],
                note=bad_note,  # type: ignore[arg-type]
            )
    assert seeded.fetch_all("SELECT * FROM reservations") == []


class _BrokenOffset(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta:
        return "not-a-timedelta"  # type: ignore[return-value]

    def tzname(self, dt: datetime | None) -> str:
        return "BROKEN"

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(0)


class _RaisingOffset(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta:
        raise RuntimeError("offset unavailable")

    def tzname(self, dt: datetime | None) -> str:
        return "BROKEN"

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(0)


class _HugeOffset(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta:
        return timedelta(hours=25)

    def tzname(self, dt: datetime | None) -> str:
        return "HUGE"

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(0)


@pytest.mark.parametrize("broken", [_BrokenOffset(), _RaisingOffset(), _HugeOffset()])
def test_broken_tzinfo_is_refused_typed(seeded: Store, actor: str, broken: tzinfo) -> None:
    # A tzinfo whose offset cannot be trusted must be refused typed,
    # never crash raw inside the conversion.
    moment = START.replace(tzinfo=broken)
    with raises_code(ValidationError, "bad_time"):
        bookings.expire_reservations(seeded, actor, moment)
    with raises_code(ValidationError, "bad_time"):
        bookings.find_available_assets(seeded, moment, at(days=1))
    with raises_code(ValidationError, "bad_time"):
        bookings.create_reservation(
            seeded, actor, "CUST-1", moment, at(days=1), asset_codes=["GEN-1"]
        )
    assert seeded.fetch_all("SELECT * FROM reservations") == []


def test_unrepresentable_instant_is_refused_typed(seeded: Store, actor: str) -> None:
    # An instant whose UTC equivalent falls outside the representable
    # range must be refused typed, not overflow raw.
    too_early = datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=14)))
    too_late = datetime(9999, 12, 31, 23, 59, 59, tzinfo=timezone(timedelta(hours=-14)))
    with raises_code(ValidationError, "bad_time"):
        bookings.expire_reservations(seeded, actor, too_early)
    with raises_code(ValidationError, "bad_time"):
        bookings.find_available_assets(seeded, START, too_late)
    assert seeded.fetch_all("SELECT * FROM reservations") == []


def test_confirming_a_line_less_draft_is_refused(seeded: Store, actor: str) -> None:
    # An imported draft can carry no asset lines; confirming it would
    # promise equipment that does not exist.
    result = draft(seeded, actor, assets=["GEN-1"])
    with seeded.transaction() as conn:
        conn.execute("DELETE FROM reservation_lines WHERE reservation_id = ?", (result["id"],))
    with raises_code(ValidationError, "empty_selection"):
        bookings.confirm_reservation(seeded, actor, result["id"])
    assert bookings.get_reservation(seeded, result["id"])["status"] == "draft"
