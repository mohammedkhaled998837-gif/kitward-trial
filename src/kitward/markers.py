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
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, overload

from kitward import ledger
from kitward.errors import ValidationError
from kitward.money import require_cents
from kitward.store import Store, coded_row, utc_now
from kitward.timeparse import _FRACTIONAL as _FRACTIONAL
from kitward.timeparse import Instant as Instant
from kitward.timeparse import parse_instant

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


def _bounded_stored_moment(value: datetime | str, *, field: str, long_message: str) -> datetime:
    if isinstance(value, str) and len(value.strip()) > 64:
        # No ISO instant is this long; refuse before the parser can
        # embed the whole refused text in its message.
        raise ValidationError(long_message, code="bad_time")
    return stored_moment(value, field=field)


def optional_stored_moment(
    value: datetime | str | None, *, field: str, long_message: str
) -> datetime | None:
    """An optional bounded stored instant; None stays None."""
    if value is None:
        return None
    return _bounded_stored_moment(value, field=field, long_message=long_message)


def required_stored_moment(
    value: datetime | str | None, *, field: str, none_message: str, long_message: str
) -> datetime:
    """A required bounded stored instant; missing is a named refusal."""
    if value is None:
        raise ValidationError(none_message, code="bad_time")
    return _bounded_stored_moment(value, field=field, long_message=long_message)


def checked_stored_moment(
    value: datetime | str, *, field: str, fractional_message: str, refuse_naive: bool = False
) -> datetime:
    """A stored instant refusing fractional text and broken tzinfo."""
    if isinstance(value, str) and "." in value:
        raise ValidationError(fractional_message, code="bad_time")
    if (
        isinstance(value, datetime)
        and value.utcoffset() is None
        and (refuse_naive or value.tzinfo is not None)
    ):
        # A tzinfo that yields no offset is naive in effect; letting
        # it through would silently read it as local time.
        raise ValidationError(f"{field} must carry a UTC offset", code="bad_time")
    return stored_moment(value, field=field)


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


@overload
def checked_moment(
    value: object,
    *,
    field: str,
    optional: Literal[True],
    **spec: Any,
) -> datetime | None: ...


@overload
def checked_moment(
    value: object,
    *,
    field: str,
    optional: Literal[False] = False,
    **spec: Any,
) -> datetime: ...


def checked_moment(
    value: object,
    *,
    field: str,
    fractional_message: str | None = None,
    fractional_regex: bool = False,
    naive_message: str | None = None,
    naive_mode: str = "offset",
    type_message: str | None = None,
    allow_text: bool = True,
    none_message: str | None = None,
    optional: bool = False,
    now_if_none: bool = False,
    long_text_message: str | None = None,
    micro_message: str | None = None,
    none: str | None = None,
    long_text: str | None = None,
    dot: str | None = None,
    fractional: str | None = None,
    text: str = "stored",
    aware: str | None = None,
    naive: str | None = None,
    offsetless: str | None = None,
    offset_range: bool = False,
    broken: str = "raise",
    micro: str | None = None,
    micro_first: bool = False,
    convert: str = "stored",
    overflow: str | None = None,
    stored_overflow: str | None = None,
    **spec: Any,
) -> datetime | None:
    """One whole-second instant, in the caller's historical refusal words.

    Two spec vocabularies name the same checks: full messages
    (``fractional_message`` and friends) and suffixes after the field
    name (``dot``, ``naive`` and friends). Fractional text is refused
    before the parser can truncate it; a naive or offset-less tzinfo
    is refused in the caller's words, a broken one raw unless
    ``broken`` refuses it typed. ``convert`` stores, converts to UTC,
    or returns the datetime as given; everything else is
    :func:`stored_moment`'s law, stated once there.
    """

    def refuse(message: str) -> ValidationError:
        return ValidationError(message, code="bad_time")

    def suffix(text_: str) -> str:
        return f"{field} {text_}"

    if naive_message is not None:
        if naive_mode == "naive":
            naive = naive_message.removeprefix(f"{field} ")
        elif naive_mode == "tzinfo":
            offsetless = naive_message.removeprefix(f"{field} ")
        else:
            naive = offsetless = naive_message.removeprefix(f"{field} ")
    if value is None:
        if optional:
            return None
        if now_if_none or none == "now":
            return utc_now()
        if none_message is not None:
            raise refuse(none_message)
        if none is not None:
            raise refuse(suffix(none))
    if isinstance(value, str):
        if not allow_text and type_message is not None:
            raise refuse(type_message)
        long_message = long_text_message or (suffix(long_text) if long_text else None)
        if long_message is not None and len(value.strip()) > 64:
            # No ISO instant is this long; refuse before the parser
            # can embed the whole refused text in its message.
            raise refuse(long_message)
        if dot is not None and "." in value:
            raise refuse(suffix(dot))
        if fractional is not None and _FRACTIONAL.search(value):
            raise refuse(suffix(fractional))
        if fractional_message is not None or fractional_regex:
            hit = _FRACTIONAL.search(value) if fractional_regex else "." in value
            if hit:
                raise refuse(fractional_message or f"{field} must not carry fractional seconds")
        if text == "parse":
            return parse_instant(value, field=field)
        if text == "refuse":
            raise refuse(suffix(aware or "must be an aware datetime"))
        return stored_moment(value, field=field)
    if not isinstance(value, datetime):
        if type_message is not None:
            raise refuse(type_message)
        if aware is not None:
            raise refuse(suffix(aware))
        return stored_moment(value, field=field)  # type: ignore[arg-type]
    if naive is not None and value.tzinfo is None:
        raise refuse(suffix(naive))
    micro_text = micro_message or (suffix(micro) if micro else None)
    if micro_first and micro_text is not None and value.microsecond:
        raise refuse(micro_text)
    if (offsetless is not None or offset_range) and value.tzinfo is not None:
        try:
            offset = value.utcoffset()
        except Exception as exc:
            if broken == "refuse":
                raise refuse(suffix(offsetless or "must carry a UTC offset")) from exc
            if broken == "refuse_none":
                raise refuse(suffix(offsetless or "must carry a UTC offset")) from None
            raise
        if offset is None and offsetless is not None:
            raise refuse(suffix(offsetless))
        if offset_range and (not isinstance(offset, timedelta) or not -_DAY < offset < _DAY):
            raise refuse(suffix(offsetless or "must carry a UTC offset"))
    if not micro_first and micro_text is not None and value.microsecond:
        raise refuse(micro_text)
    if convert == "asis":
        return value
    if convert == "utc":
        try:
            return value.astimezone(timezone.utc)
        except OverflowError as exc:
            if overflow is None:
                raise
            raise refuse(suffix(overflow)) from exc
    try:
        return stored_moment(value, field=field)
    except OverflowError:
        if stored_overflow is None:
            raise
        raise refuse(suffix(stored_overflow)) from None


def checked_moment_optional(value: object, *, field: str, **spec: Any) -> datetime | None:
    """checked_moment for an optional instant; ``None`` stays ``None``."""
    if value is None:
        return None
    result: datetime = checked_moment(value, field=field, **spec)
    return result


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
    return coded_row(
        store,
        f"SELECT {columns} FROM assets a JOIN depots d ON d.id = a.depot_id WHERE a.code = ?",  # noqa: S608
        asset_code,
        field="asset_code",
        noun="asset",
    )


def asset_marker_rows(
    store: Store, actions: tuple[str, ...], asset_id: int | None
) -> list[dict[str, Any]]:
    """Marker rows of the given actions joined to their asset, oldest first."""
    marks = ", ".join("?" for _ in actions)
    return store.fetch_all(
        "SELECT al.id, al.actor, al.action, al.detail, al.created_at, "
        "al.entity_id AS asset_id, a.code AS asset_code, a.name AS asset_name, "
        "a.status AS asset_status, c.code AS category_code, d.code AS depot_code "
        "FROM audit_log al JOIN assets a ON a.id = al.entity_id "
        "JOIN categories c ON c.id = a.category_id "
        "JOIN depots d ON d.id = a.depot_id "
        "WHERE al.entity = 'asset' AND al.action IN (" + marks + ") "
        "AND (? IS NULL OR al.entity_id = ?) ORDER BY al.id",
        (*actions, asset_id, asset_id),
    )


def marker_register_entries(
    store: Store,
    action: str,
    asset_id: int | None,
    parse: Callable[[dict[str, Any]], dict[str, Any] | None],
    fields: tuple[str, ...],
) -> list[dict[str, Any]]:
    """One register read: every marker of ``action``, oldest first.

    Each entry states the asset identity first, then the register's
    own ``fields`` in order (``None`` when the marker cannot be read),
    then who registered it and whether it was readable, so every
    listing and report agrees on the shape.
    """
    entries: list[dict[str, Any]] = []
    for row in asset_marker_rows(store, (action,), asset_id):
        parsed = parse(row)
        entry: dict[str, Any] = {
            "id": int(row["id"]),
            "asset_code": row["asset_code"],
            "asset_name": row["asset_name"],
            "asset_status": row["asset_status"],
            "category_code": row["category_code"],
            "depot_code": row["depot_code"],
        }
        for field in fields:
            entry[field] = parsed[field] if parsed else None
        entry["registered_by"] = row["actor"]
        entry["registered_at"] = row["created_at"]
        entry["readable"] = parsed is not None
        entries.append(entry)
    return entries


def detail_text(
    detail: dict[str, Any],
    field: str,
    marker_id: Any,
    refuse: Callable[[str], Exception],
    *,
    word: str = "usable",
) -> str:
    """One required text field of a marker detail, refused by name."""
    value = detail.get(field)
    if not isinstance(value, str) or not value.strip():
        raise refuse(f"marker {marker_id} has no {word} {field}")
    return value


def detail_int(
    detail: dict[str, Any],
    field: str,
    marker_id: Any,
    refuse: Callable[[str], Exception],
    *,
    minimum: int = 0,
    word: str = "usable",
) -> int:
    """One required whole-number field of a marker detail."""
    value = detail.get(field)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise refuse(f"marker {marker_id} has no {word} {field}")
    return value


def detail_instant(
    detail: dict[str, Any],
    field: str,
    marker_id: Any,
    refuse: Callable[[str], Exception],
    *,
    word: str = "readable",
) -> datetime:
    """One required instant field of a marker detail."""
    value = detail.get(field)
    if not isinstance(value, str):
        raise refuse(f"marker {marker_id} has no {word} {field}")
    try:
        return parse_instant(value, field=field)
    except ValidationError as exc:
        raise refuse(f"marker {marker_id} has an unreadable {field}") from exc


def asset_marker_head(row: dict[str, Any]) -> dict[str, Any]:
    """The asset identity fields a claim row states first, in order."""
    return {
        "id": int(row["id"]),
        "asset_id": int(row["asset_id"]),
        "asset_code": row["asset_code"],
        "asset_name": row["asset_name"],
        "asset_status": row["asset_status"],
        "category_code": row["category_code"],
        "depot_code": row["depot_code"],
    }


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
