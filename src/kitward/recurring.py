"""Recurring reservation series, expanded into ordinary draft reservations.

A series is one booking intent repeated on a fixed cadence: the same
customer, the same assets and/or kits, the same hire length, starting
every ``interval_days`` days. There is no series table. Each occurrence
is a plain draft reservation created through
:func:`kitward.bookings.create_reservation`, so quoting, rate snapshots,
kit expansion and duplicate-asset refusal behave exactly as they do for
a one-off booking, and each occurrence is confirmed, cancelled or
expired individually afterwards. The only trace linking the occurrences
is the note: every draft carries a ``(series occurrence k of n)``
suffix, and the audit log gains one ``reservation.series_created`` row
alongside the per-reservation ``reservation.created`` rows.

Creation is all-or-nothing. The whole expansion runs inside one
``store.transaction()``; the nested transaction each
``create_reservation`` call opens joins the outer one instead of
committing early, so if any occurrence is refused -- an unknown asset,
a retired asset, a duplicate selection -- the exception propagates out
of the outer transaction and every occurrence drafted so far, its lines
and its audit rows roll back with it. A half-created series would be
worse than none: the customer asked for every occurrence or a clear
refusal, never a silent subset.

Cancellation is deliberately the opposite: partial. By the time a
series is cancelled its occurrences have independent lives -- one may
already be fulfilled, another expired, a third confirmed. Refusing to
cancel the rest because one occurrence is beyond cancelling would trap
the operator, so :func:`cancel_series` attempts each id in order, in
its own transaction, and reports a per-id outcome instead of failing
the batch. Malformed input is still refused up front, before anything
is cancelled: a non-integer or non-positive id is a caller bug, not a
per-reservation outcome.

Occurrences are drafts, so a series blocks nothing and confirms
nothing. A blocked customer can be drafted a series but cannot confirm
any occurrence until unblocked, and a hire longer than the interval
produces overlapping drafts of which at most one can ever confirm for a
given asset. Both follow from the draft rules in
:mod:`kitward.bookings` and are left to confirmation to police.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from kitward import bookings
from kitward.errors import KitwardError, NotFoundError, StateError, ValidationError
from kitward.store import Store
from kitward.timeparse import UTC, format_instant
from kitward.validation import optional_text, require_actor, require_code, require_int

MAX_OCCURRENCES = 52
MAX_INTERVAL_DAYS = 366
MAX_DURATION_HOURS = 24 * 366
MAX_CANCEL_IDS = 1000

# create_reservation stores notes through optional_text with its default
# limit; the series suffix has to fit inside the same budget.
_NOTE_LIMIT = 500


def _checked_series_shape(
    duration_hours: int, occurrences: int, interval_days: int
) -> tuple[int, int, int]:
    """Validate the numeric shape shared by preview and expansion."""
    checked_duration = require_int(
        duration_hours, field="duration_hours", minimum=1, maximum=MAX_DURATION_HOURS
    )
    checked_occurrences = require_int(
        occurrences, field="occurrences", minimum=1, maximum=MAX_OCCURRENCES
    )
    checked_interval = require_int(
        interval_days, field="interval_days", minimum=1, maximum=MAX_INTERVAL_DAYS
    )
    return checked_duration, checked_occurrences, checked_interval


def series_preview(
    first_start: datetime,
    duration_hours: int,
    occurrences: int,
    interval_days: int = 7,
) -> list[tuple[datetime, datetime]]:
    """The windows a series would occupy, without touching the database.

    Occurrence ``k`` (zero-based) starts at ``first_start`` shifted by
    ``k * interval_days`` days and ends ``duration_hours`` after it
    starts. Windows are half-open, ``[starts_at, ends_at)``, like every
    other Kitward window. The first start is normalised to UTC at
    second precision, matching how reservations are stored, so a preview
    window is exactly the window expansion would draft -- including
    across month, leap-day and year boundaries, which plain day
    arithmetic handles without a calendar table.

    The same validation as :func:`expand_series` applies: 1 to 52
    occurrences, an interval of 1 to 366 days, a duration of 1 to
    8,784 hours, and an aware ``first_start``. A series that
    would run past the last representable instant is refused as a bad
    window rather than overflowing.
    """
    checked_duration, checked_occurrences, checked_interval = _checked_series_shape(
        duration_hours, occurrences, interval_days
    )
    if not isinstance(first_start, datetime):
        raise ValidationError(
            f"first_start must be a datetime, got {first_start!r}", code="bad_time"
        )
    if first_start.tzinfo is None:
        raise ValidationError(
            "first_start needs an explicit offset, for example 2026-01-05T09:00:00Z",
            code="bad_time",
        )
    origin = first_start.astimezone(UTC).replace(microsecond=0)
    hire = timedelta(hours=checked_duration)
    step = timedelta(days=checked_interval)
    windows: list[tuple[datetime, datetime]] = []
    try:
        for index in range(checked_occurrences):
            starts_at = origin + index * step
            windows.append((starts_at, starts_at + hire))
    except OverflowError as exc:
        raise ValidationError(
            "series runs past the last representable instant", code="bad_window"
        ) from exc
    return windows


def _checked_codes(codes: Sequence[str] | None, *, field: str) -> list[str]:
    """Materialise a code sequence, refusing a bare string.

    A single code passed as a string would otherwise iterate into
    one-letter codes and fail later with a misleading not-found.
    """
    if codes is None:
        return []
    if isinstance(codes, str):
        raise ValidationError(f"{field} must be a list of codes, not one code", code="bad_code")
    return list(codes)


def _occurrence_note(note: str, index: int, occurrences: int) -> str:
    if note:
        return f"{note} (series occurrence {index + 1} of {occurrences})"
    return f"Series occurrence {index + 1} of {occurrences}"


def expand_series(
    store: Store,
    actor: str,
    customer_code: str,
    asset_codes: Sequence[str] | None,
    kit_codes: Sequence[str] | None,
    first_start: datetime,
    duration_hours: int,
    occurrences: int,
    interval_days: int = 7,
    note: str = "",
) -> list[dict[str, Any]]:
    """Draft every occurrence of a recurring series, or none of them.

    Each occurrence is created with
    :func:`kitward.bookings.create_reservation` for the same customer,
    assets and kits, shifted by ``interval_days`` from the previous
    start. The returned reservation dicts are in occurrence order and
    each carries an extra ``occurrence`` key: its zero-based index in
    the series, matching :func:`series_preview`. Quotes are per
    occurrence, so a 26-hour hire bills one day per occurrence under
    the standard grace, exactly as a one-off draft would.

    The expansion is atomic: it runs in one outer transaction that the
    per-occurrence creations join, and any refusal rolls the whole
    series back -- no reservations, lines or audit rows survive. The
    refusal is re-raised with its original type and code, prefixed with
    which occurrence failed and its window. Shape validation (counts,
    interval, duration, aware start, note length) happens before the
    transaction opens, so malformed input never touches the database.

    The note is stored on every occurrence with a
    ``(series occurrence k of n)`` suffix; a note too long to carry the
    suffix within the usual 500-character limit is refused up front
    rather than truncated.
    """
    windows = series_preview(first_start, duration_hours, occurrences, interval_days)
    checked_actor = require_actor(actor)
    checked_customer = require_code(customer_code, field="customer_code")
    checked_note = optional_text(note, field="note")
    wanted_assets = _checked_codes(asset_codes, field="asset_codes")
    wanted_kits = _checked_codes(kit_codes, field="kit_codes")
    longest = _occurrence_note(checked_note, len(windows) - 1, len(windows))
    if len(longest) > _NOTE_LIMIT:
        raise ValidationError(
            f"note is longer than {_NOTE_LIMIT} characters once the series "
            "occurrence suffix is added",
            code="too_long",
        )

    created: list[dict[str, Any]] = []
    with store.transaction():
        for index, (starts_at, ends_at) in enumerate(windows):
            try:
                reservation = bookings.create_reservation(
                    store,
                    checked_actor,
                    checked_customer,
                    starts_at,
                    ends_at,
                    asset_codes=wanted_assets,
                    kit_codes=wanted_kits,
                    note=_occurrence_note(checked_note, index, len(windows)),
                )
            except KitwardError as exc:
                # Re-raise, never swallow: leaving the outer transaction
                # with an exception is what rolls back the occurrences
                # already drafted. Type and code are preserved so
                # callers see the same refusal a one-off draft gives.
                raise type(exc)(
                    f"occurrence {index + 1} of {len(windows)} "
                    f"({format_instant(starts_at)} to {format_instant(ends_at)}): "
                    f"{exc.message}",
                    code=exc.code,
                ) from exc
            reservation["occurrence"] = index
            created.append(reservation)
        first = created[0]
        store.audit(
            checked_actor,
            "reservation.series_created",
            "reservation",
            int(first["id"]),
            f"customer {checked_customer}, {len(windows)} occurrence(s) every "
            f"{interval_days} day(s) from {format_instant(windows[0][0])}, "
            f"reservation ids {first['id']}..{created[-1]['id']}",
        )
    return created


def cancel_series(store: Store, actor: str, reservation_ids: Sequence[int]) -> list[dict[str, Any]]:
    """Cancel each listed reservation that still can be, reporting per id.

    Partial semantics, by design: ids are attempted in the order given,
    each in its own transaction through
    :func:`kitward.bookings.cancel_reservation`, and one id's outcome
    never blocks or undoes another's. A draft or confirmed reservation
    is cancelled; an already-cancelled, fulfilled or expired one, or an
    id that does not exist, is skipped with the reason. The result has
    one dict per input id, in input order::

        {"reservation_id": id, "outcome": "cancelled" | "skipped",
         "status": <status after the attempt, or None if not found>,
         "reason": "" when cancelled, otherwise why it was skipped}

    A duplicate id is reported per position: the first attempt cancels
    it and the second is skipped as already cancelled. An empty list is
    a no-op returning ``[]``. Malformed ids -- non-integers, booleans,
    values below 1, or a bare string instead of a sequence -- and a
    blank actor are refused before anything is cancelled, because they
    are caller bugs rather than reservation states. An unexpected
    database failure mid-batch propagates; cancellations already made
    stand, which the caller can reconcile by re-running the batch:
    already-cancelled ids simply report as skipped.
    """
    checked_actor = require_actor(actor)
    if isinstance(reservation_ids, str):
        raise ValidationError("reservation_ids must be a list of ids, not one id", code="bad_int")
    materialised = list(reservation_ids)
    if len(materialised) > MAX_CANCEL_IDS:
        raise ValidationError(
            f"at most {MAX_CANCEL_IDS} reservation ids per batch", code="too_many_ids"
        )
    checked_ids = [
        require_int(reservation_id, field="reservation_id", minimum=1, maximum=2**63 - 1)
        for reservation_id in materialised
    ]

    outcomes: list[dict[str, Any]] = []
    for reservation_id in checked_ids:
        try:
            cancelled = bookings.cancel_reservation(store, checked_actor, reservation_id)
        except (NotFoundError, StateError) as exc:
            row = store.fetch_one("SELECT status FROM reservations WHERE id = ?", (reservation_id,))
            outcomes.append(
                {
                    "reservation_id": reservation_id,
                    "outcome": "skipped",
                    "status": None if row is None else str(row["status"]),
                    "reason": exc.message,
                }
            )
        else:
            outcomes.append(
                {
                    "reservation_id": reservation_id,
                    "outcome": "cancelled",
                    "status": str(cancelled["status"]),
                    "reason": "",
                }
            )
    return outcomes
