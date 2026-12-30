"""Quote follow-up log: which sent quotes converted, and which need chasing.

:mod:`kitward.quotes` writes nothing, so nobody can tell which quotes
were sent, which became bookings, and which sit unanswered while
validity runs out. Sending is recorded with :func:`record_quote_sent`;
quoting alone still writes nothing. No quotes table: a sent quote is
one audit marker on the customer (``quote.sent``, JSON detail), its id
is that audit row's id, and it snapshots customer, assets, window,
total and sent instant so later rate changes never rewrite what the
customer was told. Validity is the period the shop states when
sending, entered as ``validity_hours``; Kitward supplies no standard
validity, so a quote recorded without one reads as not set.

Conversion is derived, never recorded by hand: a quote converted when
a reservation for the same customer, over the identical window,
holding exactly the quoted assets, has a ``reservation.confirmed``
audit row -- even if later cancelled, expired or fulfilled. Matching
is greedy in sent order; one reservation converts at most one quote,
so sending twice and booking once is one conversion, one still open.
The booked total sits beside the sent total as an exact signed
difference, so renegotiation is visible.

Status precedence: ``converted``, ``lost`` (:func:`mark_quote_lost`; a
later confirmation still wins), ``expired`` (earlier of the entered validity end, when stated, and
window start reached), else ``open``. :func:`followup_list` chases
open quotes sent at least ``due_after_hours`` ago (24 by default),
most urgent first; :func:`conversion_summary` totals by status.

Limits: only recorded quotes are known, so an unrecorded quote
converts invisibly and skews the rate; the total is the caller's
figure, shape-checked not recomputed; kits are named by member asset
codes, as conversion matches reservation lines. Unreadable markers
(direct database writes only) are counted, never guessed at.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from kitward import markers, quotes, selection
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.quote_followup_checks import MAX_QUOTE_ASSETS
from kitward.quote_followup_checks import checked_assets as _checked_assets
from kitward.quote_followup_checks import checked_customer as _checked_customer
from kitward.quote_followup_checks import checked_text as _checked_text
from kitward.quote_followup_checks import checked_window as _checked_window
from kitward.quote_followup_checks import percent as _percent
from kitward.quote_matching import LOST_ACTION, SENT_ACTION
from kitward.quote_matching import expiry as _expiry
from kitward.quote_matching import load_log as _load_log
from kitward.quote_matching import quote_dict as _quote_dict
from kitward.quote_matching import status as _status
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import (
    _shown_value,
    require_actor,
    require_choice,
    require_code,
)

STATUSES = ("open", "converted", "lost", "expired")
MAX_DUE_AFTER_HOURS = 720  # past a month only expired quotes would list

_MAX_STORED_ID = 2**63 - 1

__all__ = [
    "MAX_DUE_AFTER_HOURS",
    "MAX_QUOTE_ASSETS",
    "STATUSES",
    "conversion_summary",
    "followup_list",
    "list_quotes",
    "mark_quote_lost",
    "record_quote_sent",
]


def record_quote_sent(
    store: Store,
    actor: str,
    customer_code: str,
    asset_codes: Sequence[str],
    window: Sequence[datetime | str],
    total_cents: int,
    *,
    sent_at: datetime | str | None = None,
    note: str = "",
    validity_hours: int | None = None,
) -> dict[str, Any]:
    """Record that a quote was sent; returns the logged quote.

    ``window`` is the ``(starts_at, ends_at)`` pair quoted (aware
    whole-second datetimes or ISO text with offset). The total is the
    figure the customer was told: not recomputed, but storable and
    non-negative. A blocked customer may be sent a quote; confirmation
    is where the block bites. Sending at or after the window start is
    refused, and nothing is written on any refusal.
    """
    checked_actor = require_actor(actor)
    checked_customer = require_code(customer_code, field="customer_code")
    starts_text, ends_text = _checked_window(window)
    total = markers.checked_cents(total_cents, field="total_cents")
    sent = markers.stored_moment(sent_at, field="sent_at")
    checked_note = _checked_text(note, field="note")
    checked_validity = quotes.checked_validity_hours(validity_hours)
    if format_instant(sent) >= starts_text:
        raise ValidationError(
            "a quote cannot be sent at or after its window starts", code="bad_time"
        )
    with store.transaction():
        customer = selection.customer_row(store, checked_customer)
        codes = _checked_assets(store, asset_codes)
        detail = {
            "customer_code": checked_customer,
            "asset_codes": codes,
            "starts_at": starts_text,
            "ends_at": ends_text,
            "total_cents": total,
            "sent_at": format_instant(sent),
            "note": checked_note,
            "validity_hours": checked_validity,
        }
        markers.write_marker(
            store, checked_actor, SENT_ACTION, "customer", int(customer["id"]), detail
        )
        row = store.fetch_one("SELECT last_insert_rowid() AS id")
        quote_id = int(row["id"]) if row is not None else 0
    return _quote_dict(quote_id, detail, actor=checked_actor)


def list_quotes(
    store: Store,
    customer_code: str | None = None,
    *,
    status: str | None = None,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """The sent-quote log, oldest first, with derived status.

    An unknown customer is ``not_found``, not an empty log. Read-only.
    """
    checked_customer = _checked_customer(store, customer_code)
    if status is not None:
        require_choice(status, STATUSES, field="status")
    moment = markers.evaluation_moment(as_of, field="as_of")
    log, unreadable = _load_log(store, checked_customer)
    entries = [{**quote, "status": _status(quote, moment)} for quote in log]
    if status is not None:
        entries = [entry for entry in entries if entry["status"] == status]
    return {"quotes": entries, "count": len(entries), "unreadable_records": unreadable}


def followup_list(
    store: Store,
    *,
    as_of: datetime | None = None,
    due_after_hours: int = 24,
    customer_code: str | None = None,
) -> dict[str, Any]:
    """Open quotes due a chase, most urgent first.

    Due once open for ``due_after_hours`` and still open. Each entry
    carries exact ``age_seconds`` and ``seconds_to_expiry``; ordering
    is by seconds to expiry, then sent order.
    """
    if (
        isinstance(due_after_hours, bool)
        or not isinstance(due_after_hours, int)
        or not 0 <= due_after_hours <= MAX_DUE_AFTER_HOURS
    ):
        raise ValidationError(
            f"due_after_hours must be between 0 and {MAX_DUE_AFTER_HOURS}, "
            f"got {_shown_value(due_after_hours)}",
            code="bad_int",
        )
    checked_customer = _checked_customer(store, customer_code)
    moment = markers.evaluation_moment(as_of, field="as_of")
    log, unreadable = _load_log(store, checked_customer)
    due: list[dict[str, Any]] = []
    for quote in log:
        if _status(quote, moment) != "open":
            continue
        sent = parse_instant(str(quote["sent_at"]), field="sent_at")
        age = moment - sent
        if age < timedelta(hours=due_after_hours):
            continue
        due.append(
            {
                **quote,
                "status": "open",
                "age_seconds": int(age.total_seconds()),
                "seconds_to_expiry": int((_expiry(quote) - moment).total_seconds()),
            }
        )
    due.sort(key=lambda entry: (entry["seconds_to_expiry"], entry["sent_at"], entry["id"]))
    return {
        "quotes": due,
        "count": len(due),
        "total_cents": sum(int(entry["total_cents"]) for entry in due),
        "due_after_hours": due_after_hours,
        "as_of": format_instant(moment),
        "unreadable_records": unreadable,
    }


def mark_quote_lost(
    store: Store,
    actor: str,
    quote_id: int,
    reason: str,
    *,
    at: datetime | str | None = None,
) -> dict[str, Any]:
    """Close a sent quote as lost, with the reason on record.

    Terminal: converted or already-lost quotes refuse; an expired one
    may still be closed out. Refusals write nothing.
    """
    checked_actor = require_actor(actor)
    if (
        isinstance(quote_id, bool)
        or not isinstance(quote_id, int)
        or not 1 <= quote_id <= _MAX_STORED_ID
    ):
        raise ValidationError(
            f"quote_id must be a positive id, got {_shown_value(quote_id)}", code="bad_int"
        )
    checked_reason = _checked_text(reason, field="reason")
    if not checked_reason:
        raise ValidationError("reason must not be blank", code="blank")
    lost_at = markers.stored_moment(at, field="at")
    with store.transaction():
        log, _unreadable = _load_log(store, None)
        quote = next((entry for entry in log if entry["id"] == quote_id), None)
        if quote is None:
            row = store.fetch_one(
                "SELECT id FROM audit_log WHERE id = ? AND action = ?",
                (quote_id, SENT_ACTION),
            )
            if row is not None:
                raise StateError(
                    f"quote {quote_id} has an unreadable record", code="quote_record_corrupt"
                )
            raise NotFoundError(f"quote {quote_id} does not exist", code="quote_not_found")
        if quote["conversion"] is not None:
            raise StateError(
                f"quote {quote_id} converted to reservation "
                f"{quote['conversion']['reservation_id']}; it cannot be lost",
                code="quote_converted",
            )
        if quote["lost_at"] is not None:
            raise StateError(f"quote {quote_id} is already lost", code="quote_already_lost")
        sent = parse_instant(str(quote["sent_at"]), field="sent_at")
        if lost_at < sent:
            raise ValidationError("a quote cannot be lost before it was sent", code="bad_time")
        customer = selection.customer_row(store, str(quote["customer_code"]))
        markers.write_marker(
            store,
            checked_actor,
            LOST_ACTION,
            "customer",
            int(customer["id"]),
            {
                "quote_id": quote_id,
                "reason": checked_reason,
                "lost_at": format_instant(lost_at),
            },
        )
        quote = {
            **quote,
            "lost_at": format_instant(lost_at),
            "lost_reason": checked_reason,
            "lost_by": checked_actor,
        }
    return {**quote, "status": _status(quote, lost_at)}


def conversion_summary(
    store: Store, *, customer_code: str | None = None, as_of: datetime | None = None
) -> dict[str, Any]:
    """The log totalled by status, exact cents throughout.

    ``conversion_rate_percent`` is converted over every readable quote
    sent, two decimals half-up, ``None`` when none sent.
    ``difference_cents`` is booked minus sent on converted quotes: the
    renegotiation drift, signed. Read-only.
    """
    checked_customer = _checked_customer(store, customer_code)
    moment = markers.evaluation_moment(as_of, field="as_of")
    log, unreadable = _load_log(store, checked_customer)
    by_status: dict[str, dict[str, int]] = {
        status: {"count": 0, "total_cents": 0} for status in STATUSES
    }
    booked = 0
    for quote in log:
        bucket = by_status[_status(quote, moment)]
        bucket["count"] += 1
        bucket["total_cents"] += int(quote["total_cents"])
        if quote["conversion"] is not None:
            booked += int(quote["conversion"]["booked_cents"])
    converted_total = by_status["converted"]["total_cents"]
    return {
        "customer_code": checked_customer,
        "as_of": format_instant(moment),
        "quote_count": len(log),
        "quoted_cents": sum(int(quote["total_cents"]) for quote in log),
        "by_status": by_status,
        "converted_count": by_status["converted"]["count"],
        "booked_cents": booked,
        "difference_cents": booked - converted_total,
        "conversion_rate_percent": _percent(by_status["converted"]["count"], len(log)),
        "unreadable_records": unreadable,
    }
