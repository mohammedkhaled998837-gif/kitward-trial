"""Shared helpers for features recorded as audit-log markers.

Several registers keep their state as audit rows whose ``detail`` is a
JSON object, rather than in a dedicated table. They all need the same
small pieces: an evaluation instant normalised to UTC, a whole-second
instant for stored windows, exact storable cents, the asset row a
marker hangs off, and reading/writing the JSON detail. Keeping those
here means the marker conventions — second precision, sorted JSON
keys, unreadable detail never guessed at — are stated once.

The two instant helpers differ on purpose. :func:`evaluation_moment`
judges "as of now" style inputs and truncates fractional seconds,
because the caller is naming a moment to evaluate at, not recording
one. :func:`stored_moment` validates instants that will be written
into a marker (or read back from one): text goes through
:func:`kitward.timeparse.parse_instant` and a fractional second is
refused, because truncating a stored window could make two actually
overlapping windows look merely touching.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from kitward import ledger
from kitward.errors import NotFoundError, ValidationError
from kitward.money import require_cents
from kitward.store import Store, utc_now
from kitward.timeparse import parse_instant
from kitward.validation import require_code

Instant = datetime | str

_FRACTIONAL = re.compile(r"\.\d")
_DAY = timedelta(hours=24)


def _aware(value: object, *, field: str, expectation: str) -> datetime:
    """An aware datetime whose offset is real, or a typed refusal.

    A tzinfo whose ``utcoffset()`` returns ``None`` is naive in effect:
    converting it would silently read the wall time in the host's
    local zone. A broken tzinfo (raising, non-timedelta, or a full
    day's offset) is refused the same way rather than crashing raw.
    The offending value is never rendered into the message.
    """
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValidationError(f"{field} must be {expectation}", code="bad_time")
    try:
        offset = value.utcoffset()
    except Exception as exc:  # a broken tzinfo must not crash raw
        raise ValidationError(f"{field} needs an explicit offset", code="bad_time") from exc
    if not isinstance(offset, timedelta) or not -_DAY < offset < _DAY:
        raise ValidationError(f"{field} needs an explicit offset", code="bad_time")
    return value


def _to_utc(value: datetime, *, field: str) -> datetime:
    """The instant in UTC; an unrepresentable equivalent is refused."""
    try:
        return value.astimezone(timezone.utc)
    except (OverflowError, ValueError) as exc:
        raise ValidationError(
            f"{field} is outside the representable range", code="bad_time"
        ) from exc


def evaluation_moment(value: datetime | None, *, field: str) -> datetime:
    """The evaluation instant, normalised to UTC second precision."""
    if value is None:
        return utc_now()
    aware = _aware(value, field=field, expectation="an aware datetime")
    return _to_utc(aware, field=field).replace(microsecond=0)


def stored_moment(value: Instant | None, *, field: str) -> datetime:
    """One instant as aware UTC, whole seconds only.

    Text goes through :func:`parse_instant`; a datetime must carry an
    offset and no fractional second, because stored instants have
    second precision and truncating could move a recorded window.
    Overlong text is refused before parsing, so the parser cannot
    embed the whole refused value in its message.
    """
    if value is None:
        return utc_now()
    if isinstance(value, str):
        if _FRACTIONAL.search(value):
            # parse_instant truncates fractional seconds; refuse first,
            # exactly as a fractional datetime is refused below.
            raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
        if len(value.strip()) > 64:
            # No ISO-8601 instant is this long; refuse before the
            # parser can embed the whole refused text in its message.
            raise ValidationError(f"{field} is not an ISO-8601 instant", code="bad_time")
        try:
            return parse_instant(value, field=field)
        except OverflowError as exc:
            raise ValidationError(
                f"{field} is outside the representable range", code="bad_time"
            ) from exc
    aware = _aware(value, field=field, expectation="an aware datetime or ISO-8601 text")
    if aware.microsecond:
        raise ValidationError(f"{field} must be a whole second", code="bad_time")
    return _to_utc(aware, field=field)


def evaluation_instant(as_of: Instant | None, *, naive_message: str | None = None) -> datetime:
    """The as-of instant; fractional text refused, never truncated.

    parse_instant truncates fractional seconds in text, so any dot in
    the text is refused first and truncation can never move a charge,
    checkout or recency across a boundary. ``naive_message`` keeps a
    caller's historical wording for an offset-less datetime; without
    it, :func:`stored_moment` refuses that case in its own words.
    """
    if isinstance(as_of, str) and "." in as_of:
        raise ValidationError("as_of must not carry fractional seconds", code="bad_time")
    if naive_message is not None and isinstance(as_of, datetime):
        # Same rule as _aware: a broken tzinfo is a typed refusal,
        # never a raw crash from the naive check itself.
        try:
            offset = as_of.utcoffset()
        except Exception as exc:  # a broken tzinfo must not crash raw
            raise ValidationError("as_of needs an explicit offset", code="bad_time") from exc
        if offset is None:
            raise ValidationError(naive_message, code="bad_time")
    return stored_moment(as_of, field="as_of")


def evaluation_instant_fn(naive_message: str) -> Callable[[Instant | None], datetime]:
    """An evaluation instant reader with its historical naive wording."""

    def reader(as_of: Instant | None) -> datetime:
        return evaluation_instant(as_of, naive_message=naive_message)

    return reader


def checked_cents(value: int, *, field: str) -> int:
    """Non-negative exact cents that fit the stored integer range."""
    cents = require_cents(value, field=field, minimum=0)
    return ledger.require_storable_cents(cents, field=field)


def asset_row(store: Store, asset_code: str, *, columns: str) -> dict[str, Any]:
    """The asset a marker hangs off, or ``asset_not_found``.

    ``columns`` is a fixed select list chosen by the calling module
    (never caller input); every value still travels as a bound
    parameter.
    """
    code = require_code(asset_code, field="asset_code")
    row = store.fetch_one(
        f"SELECT {columns} FROM assets a JOIN depots d ON d.id = a.depot_id WHERE a.code = ?",  # noqa: S608
        (code,),
    )
    if row is None:
        raise NotFoundError(f"no asset with code {code!r}", code="asset_not_found")
    return row


def parse_detail(row: dict[str, Any]) -> dict[str, Any] | None:
    """A marker's JSON detail as a mapping, or ``None`` when unreadable.

    Non-JSON detail and JSON that is not an object both count as
    unreadable: callers surface that state rather than guessing.
    """
    try:
        detail = json.loads(str(row["detail"]))
    except json.JSONDecodeError:
        return None
    return detail if isinstance(detail, dict) else None


def write_marker(
    store: Store,
    actor: str,
    action: str,
    entity: str,
    entity_id: int,
    detail: dict[str, Any],
) -> None:
    """Record one marker: an audit row with sorted-key JSON detail."""
    store.audit(actor, action, entity, entity_id, json.dumps(detail, sort_keys=True))
