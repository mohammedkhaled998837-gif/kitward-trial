"""Reservation boundary checks and the stored-reservation reader.

Every reservation entry point validates its inputs the same way before
any write: instants must carry an explicit, representable offset,
selections are capped before any code in them is scanned, and ids are
hand-checked against the stored integer range so an absurd value is
refused typed instead of crashing while an error message formats it.
The reader shapes one stored reservation with its customer code and
snapshotted lines for every operation that returns one.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from kitward import damage_waiver, selection
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.validation import require_code

RESERVATION_STATUSES = ("draft", "confirmed", "cancelled", "fulfilled", "expired")

# SQLite integers are signed 64-bit; anything larger cannot be stored or
# even bound as a query parameter, so refuse it typed instead of crashing.
MAX_STORED_INT = 2**63 - 1
MAX_SELECTION = 1000


def reservation_dict(store: Store, reservation_id: int) -> dict[str, Any]:
    row = store.fetch_one(
        "SELECT r.id, r.customer_id, c.code AS customer_code, r.starts_at, "
        "r.ends_at, r.status, r.quoted_cents, r.deposit_cents, r.note, "
        "r.damage_waiver_percent, r.damage_waiver_cents, "
        "r.damage_waiver_cap_cents, "
        "r.created_at FROM reservations AS r "
        "JOIN customers AS c ON c.id = r.customer_id WHERE r.id = ?",
        (reservation_id,),
    )
    if row is None:
        raise NotFoundError(f"reservation {reservation_id} does not exist")
    waiver = damage_waiver.stored_waiver(row)
    row["quoted_total_cents"] = int(row["quoted_cents"]) + waiver["fee_cents"]
    row["damage_waiver_terms"] = (
        damage_waiver.terms(waiver["percent"], waiver["fee_cents"], waiver["cap_cents"])
        if waiver["percent"]
        else ""
    )
    lines = store.fetch_all(
        "SELECT a.code AS asset_code, rl.daily_rate_cents, rl.deposit_cents, "
        "rl.hourly_rate_cents, rl.half_day_rate_cents, rl.minimum_hours "
        "FROM reservation_lines AS rl JOIN assets AS a ON a.id = rl.asset_id "
        "WHERE rl.reservation_id = ? ORDER BY a.code",
        (reservation_id,),
    )
    # Unset bands stay absent, so a plain daily line reads exactly as it
    # did before bands existed; a banded line names its snapshot.
    row["lines"] = [
        {key: value for key, value in line.items() if value is not None} for line in lines
    ]
    return row


def checked_instant(moment: datetime, *, field: str) -> str:
    """Validate one instant, refusing an offset-less tzinfo typed.

    A tzinfo whose ``utcoffset()`` returns ``None`` is naive in effect:
    formatting it would silently read the wall time in the host's local
    zone, so the same input would mean different instants on different
    machines. It is refused here rather than converted.
    """
    if isinstance(moment, datetime) and moment.tzinfo is not None:
        try:
            offset = moment.utcoffset()
        except Exception as exc:  # a broken tzinfo must not crash raw
            raise ValidationError(f"{field} needs an explicit offset", code="bad_time") from exc
        if not isinstance(offset, timedelta) or not -timedelta(hours=24) < offset < timedelta(
            hours=24
        ):
            raise ValidationError(f"{field} needs an explicit offset", code="bad_time")
        try:
            moment.astimezone(timezone.utc)
        except OverflowError as exc:
            # The UTC equivalent leaves the representable range, so the
            # instant could never be stored or compared safely.
            raise ValidationError(
                f"{field} is outside the representable range", code="bad_time"
            ) from exc
    return selection.checked_instant(moment, field=field)


def checked_window(starts_at: datetime, ends_at: datetime) -> tuple[str, str]:
    """Validate a window, refusing offset-less tzinfo at either end."""
    checked_instant(starts_at, field="starts_at")
    checked_instant(ends_at, field="ends_at")
    return selection.checked_window(starts_at, ends_at)


def checked_codes(codes: Sequence[str] | None, *, field: str) -> list[str]:
    """Validate a code sequence; a bare string is one code, not many.

    The size cap is checked before any code is validated, so an
    oversized selection is refused without scanning all of it first.
    """
    if codes is None:
        return []
    if isinstance(codes, (str, bytes)) or not isinstance(codes, Sequence):
        raise ValidationError(f"{field} selection must be a list of codes", code="bad_code")
    if len(codes) > MAX_SELECTION:
        raise ValidationError(
            f"a reservation names at most {MAX_SELECTION} assets and kits",
            code="selection_too_large",
        )
    return [require_code(code, field=field) for code in codes]


def checked_reservation_id(reservation_id: int) -> int:
    # Hand-checked so an absurd digit count is refused typed instead of
    # crashing while the shared validator formats it into its message.
    if (
        isinstance(reservation_id, bool)
        or not isinstance(reservation_id, int)
        or not 1 <= reservation_id <= MAX_STORED_INT
    ):
        raise ValidationError(
            "reservation_id must be a whole number in the stored range", code="bad_int"
        )
    return reservation_id
