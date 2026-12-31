"""End-of-day cash drawer reconciliation.

The clerk counts the physical cash by denomination; this compares that
count with the cash movements recorded for one calendar day in the
clerk's own timezone: payments and deposits held coming in, ordinary
refunds and deposit refunds going out. Amounts are integer cents
throughout, so a count of ``75`` is 7500 cents and renders ``75.00``.

What counts as a drawer movement is decided from the payment row's
``method`` label, because that is the only record of how money moved:

- ``method`` is ``cash`` (any case): a confirmed drawer movement.
- ``method`` is blank: counted, but reported separately as
  method-unrecorded. Checkout records a held deposit with no method at
  all, so refusing blank rows would make deposits invisible to the
  drawer; counting them silently would hide that the record does not
  prove cash changed hands. The result names the amount either way.
- any other method (``card``, ...): not drawer cash, excluded and
  totalled as non-cash so the clerk can see what was left out.
- ``method`` is ``deposit``: the internal pair written when part of a
  held deposit is kept against the balance. No money crosses the
  counter that day, so every such row is excluded and totalled
  separately (the settlement leg also names the amount kept).
- writeoffs forgive a debt; no money moves, so they are excluded.
- a payment correction (an ordinary refund noted ``"payment
  correction"``) by deposit, or with no method named, undoes
  recorded payments deposit-first: the part that releases deposit
  kept against the balance makes that deposit refundable again and
  crosses no counter, so only the remainder is money out. The
  released part is excluded and named separately. A correction paid
  by a real method (cash, card) hands that money back instead and
  releases nothing, so its whole amount is money out by its method.

Movements are selected by the instant the row was recorded
(``payments.created_at``, stored in UTC), bucketed into the requested
local day. A row that cannot be read as a movement at all (unknown
kind, non-integer or non-positive amount, or a ``created_at`` that is
not a readable instant, so its day cannot be proved) is a read
failure, never an empty drawer: the reconciliation refuses instead
of reporting a reassuring zero. The command is read-only; it records
nothing.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable, Mapping
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kitward.cash_flow_support import cash_movements
from kitward.deposit_balance import correction_releases_custody
from kitward.errors import EnvironmentError_, ValidationError
from kitward.ledger_rows import DEPOSIT_REFUND_MARKER, is_deposit_method
from kitward.money import format_money, parse_money, require_cents
from kitward.store import Store
from kitward.timeparse import format_instant, parse_date, parse_instant

__all__ = ["parse_count_specs", "reconcile_cash_drawer"]

_KINDS = (
    "payment",
    "deposit",
    "refund",
    "writeoff",
    "consumable_cash",
    "consumable_account",
    "instalment",
)
_CORRECTION_NOTE = "payment correction"
_COUNT_SPEC = re.compile(r"^(.+?)[xX=]([0-9]+)$")


def parse_count_specs(specs: Iterable[str]) -> dict[int, int]:
    """Denomination counts from ``100.00x2`` / ``0.25=4`` style specs.

    Returns denomination cents mapped to quantity; naming one
    denomination twice adds the quantities, as recounting a pile does.
    """
    counts: dict[int, int] = {}
    for spec in specs:
        match = _COUNT_SPEC.match(spec.strip()) if isinstance(spec, str) else None
        if match is None:
            raise ValidationError(
                f"count {spec!r} must look like 100.00x2 (denomination x quantity)",
                code="bad_count",
            )
        denomination = parse_money(match.group(1).strip(), field="denomination")
        if denomination <= 0:
            raise ValidationError("denomination must be positive", code="bad_count")
        quantity = int(match.group(2))
        counts[denomination] = counts.get(denomination, 0) + quantity
    return counts


def _timezone(tz: str | tzinfo) -> tuple[tzinfo, str]:
    if isinstance(tz, tzinfo):
        return tz, str(tz)
    name = tz.strip() if isinstance(tz, str) else ""
    if not name or name.lower() == "local":
        local = datetime.now().astimezone().tzinfo
        assert local is not None  # astimezone() always attaches one
        return local, "local"
    try:
        return ZoneInfo(name), name
    except (ZoneInfoNotFoundError, ValueError):
        raise ValidationError(
            f"timezone {tz!r} is not an IANA timezone name such as Africa/Cairo",
            code="bad_timezone",
        ) from None


def _checked_counts(counts: Mapping[int, int] | None) -> dict[int, int]:
    checked: dict[int, int] = {}
    for denomination, quantity in (counts or {}).items():
        denomination = require_cents(denomination, field="denomination", minimum=1)
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 0:
            raise ValidationError(
                "count quantity must be a whole number, zero or more", code="bad_count"
            )
        checked[denomination] = checked.get(denomination, 0) + quantity
    return checked


def _read_failure(detail: str) -> EnvironmentError_:
    return EnvironmentError_(
        f"cannot read the day's cash movements: {detail}; "
        "the drawer was not reconciled, which is not the same as no movements",
        code="cash_drawer_read_failed",
    )


def _is_correction(kind: str, note: str) -> bool:
    return kind == "refund" and note.strip().lower().startswith(_CORRECTION_NOTE)


def _released_by_correction(store: Store, row: Mapping[str, Any]) -> int:
    """Held deposit this correction makes refundable again, in cents.

    Mirrors the ledger's deposit-first rule: the applied pool for the
    rental grows with each ``method="deposit"`` payment and a
    correction by deposit, or with no method named, releases from it
    only what is applied at that moment, so correcting an earlier
    cash payment releases nothing applied afterwards. A correction
    paid by a real method hands that money back and releases
    nothing. Rows are walked in id order, as the ledger walks them.
    """
    if not correction_releases_custody(row["method"]):
        return 0
    rental_id = row["rental_id"]
    if rental_id is None:
        return 0
    if isinstance(rental_id, bool) or not isinstance(rental_id, int):
        raise _read_failure(f"payment row {row['id']!r} is not a readable movement")
    try:
        prior = store.fetch_all(
            "SELECT id, kind, amount_cents, method, note FROM payments "
            "WHERE rental_id = ? AND id < ? ORDER BY id",
            (rental_id, row["id"]),
        )
    except sqlite3.Error as exc:
        raise _read_failure(str(exc)) from exc
    applied = 0
    for earlier in prior:
        kind, amount = earlier["kind"], earlier["amount_cents"]
        method, note = earlier["method"], earlier["note"]
        if (
            kind not in _KINDS
            or isinstance(amount, bool)
            or not isinstance(amount, int)
            or amount <= 0
            or not isinstance(method, str)
            or not isinstance(note, str)
        ):
            raise _read_failure(f"payment row {earlier['id']!r} is not a readable movement")
        if kind == "payment" and is_deposit_method(method):
            applied += amount
        elif _is_correction(kind, note) and correction_releases_custody(method):
            applied -= min(applied, amount)
    return min(applied, int(row["amount_cents"]))


def _window_rows(store: Store, start: datetime, end: datetime) -> list[dict[str, Any]]:
    """Payment rows recorded in [start, end), every stamp checked.

    Every row's ``created_at`` is parsed, not only the day's: a stamp
    that cannot be read cannot be proved to belong to another day, so
    it is a read failure instead of silently vanishing from the count.
    """
    try:
        rows = cash_movements(store)
    except sqlite3.Error as exc:
        raise _read_failure(str(exc)) from exc
    window: list[dict[str, Any]] = []
    for row in rows:
        try:
            instant = parse_instant(row["at"], field="created_at")
        except ValidationError:
            raise _read_failure(
                f"payment row {row['id']!r} has an unreadable created_at "
                f"{row['at']!r}, so its day cannot be proved"
            ) from None
        if start <= instant < end:
            window.append(row)
    return window


def reconcile_cash_drawer(
    store: Store,
    *,
    day: date | str | None = None,
    tz: str | tzinfo = "local",
    opening_cents: int = 0,
    counts: Mapping[int, int] | None = None,
) -> dict[str, Any]:
    """Compare counted cash against one local day's recorded movements.

    ``day`` defaults to today in ``tz``. ``counts`` maps denomination
    cents to the quantity counted. The variance is counted minus
    expected, so a shortage is negative.
    """
    zone, zone_name = _timezone(tz)
    if day is None:
        local_day = datetime.now(zone).date()
    elif isinstance(day, str):
        local_day = parse_date(day, field="date")
    elif isinstance(day, date) and not isinstance(day, datetime):
        local_day = day
    else:
        raise ValidationError("date must be a date like 2026-01-05", code="bad_date")
    opening_cents = require_cents(opening_cents, field="opening", minimum=0)
    checked = _checked_counts(counts)

    start = datetime.combine(local_day, time.min, tzinfo=zone)
    end = datetime.combine(local_day + timedelta(days=1), time.min, tzinfo=zone)
    start_utc, end_utc = format_instant(start), format_instant(end)
    rows = _window_rows(store, start, end)

    totals = dict.fromkeys(("payments_in", "deposits_in", "refunds_out", "deposit_refunds_out"), 0)
    movements = unrecorded_count = unrecorded_net = 0
    non_cash_count = non_cash_net = writeoff = internal = 0
    deposit_method_count = deposit_method_net = 0
    correction_count = correction_released = 0
    for row in rows:
        kind, amount = row["kind"], row["amount_cents"]
        method, note = row["method"], row["note"]
        if (
            kind not in _KINDS
            or isinstance(amount, bool)
            or not isinstance(amount, int)
            or amount <= 0
            or not isinstance(method, str)
            or not isinstance(note, str)
        ):
            raise _read_failure(f"payment row {row['id']!r} is not a readable movement")
        signed = -amount if kind == "refund" else amount
        label = method.strip().lower()
        if kind == "consumable_account":
            # Owed, not handed over: no drawer cash moves.
            non_cash_count += 1
            non_cash_net += amount
        elif kind == "writeoff":
            writeoff += amount
        elif label == "deposit":
            # Every deposit-method row is totalled as excluded, so none
            # vanishes; only the settlement leg names the kept amount,
            # because its custody twin would double it.
            deposit_method_count += 1
            deposit_method_net += signed
            if kind == "payment":
                internal += amount
        else:
            # A correction by deposit, or with no method named, first
            # releases deposit kept against the balance back to
            # refundable custody; that part crosses no counter and is
            # not cash out. Only the remainder moves. A correction
            # paid by a real method releases nothing.
            released = _released_by_correction(store, row) if _is_correction(kind, note) else 0
            if _is_correction(kind, note):
                correction_count += 1
                correction_released += released
            effective = amount - released
            if label not in ("", "cash"):
                if effective:
                    non_cash_count += 1
                    non_cash_net += -effective if kind == "refund" else effective
            elif effective:
                movements += 1
                if not label:
                    unrecorded_count += 1
                    unrecorded_net += -effective if kind == "refund" else effective
                if kind in ("payment", "consumable_cash"):
                    totals["payments_in"] += effective
                elif kind in ("deposit", "instalment"):
                    totals["deposits_in"] += effective
                elif note.lower().startswith(DEPOSIT_REFUND_MARKER):
                    totals["deposit_refunds_out"] += effective
                else:
                    totals["refunds_out"] += effective

    cash_in = totals["payments_in"] + totals["deposits_in"]
    cash_out = totals["refunds_out"] + totals["deposit_refunds_out"]
    expected = opening_cents + cash_in - cash_out
    counted = sum(denomination * quantity for denomination, quantity in checked.items())
    variance = counted - expected
    warnings: list[str] = []
    if unrecorded_count:
        warnings.append(
            f"{unrecorded_count} movement(s) have no method recorded and were "
            "counted as counter cash; record method cash/card to prove it"
        )
    if correction_released:
        warnings.append(
            f"payment corrections released {format_money(correction_released)} of "
            "held deposit back to refundable custody; that part was not "
            "counted as cash out"
        )
    if not checked:
        warnings.append("no denominations were counted; counted cash is 0.00")
    return {
        "date": local_day.isoformat(),
        "timezone": zone_name,
        "window_start_utc": start_utc,
        "window_end_utc": end_utc,
        "opening_cents": opening_cents,
        "payments_in_cents": totals["payments_in"],
        "deposits_in_cents": totals["deposits_in"],
        "refunds_out_cents": totals["refunds_out"],
        "deposit_refunds_out_cents": totals["deposit_refunds_out"],
        "cash_in_cents": cash_in,
        "cash_out_cents": cash_out,
        "net_cash_cents": cash_in - cash_out,
        "expected_cents": expected,
        "counted_cents": counted,
        "variance_cents": variance,
        "balanced": variance == 0,
        "movement_count": movements,
        "method_unrecorded_count": unrecorded_count,
        "method_unrecorded_net_cents": unrecorded_net,
        "non_cash_excluded_count": non_cash_count,
        "non_cash_excluded_net_cents": non_cash_net,
        "writeoff_excluded_cents": writeoff,
        "deposit_applied_internal_cents": internal,
        "deposit_method_excluded_count": deposit_method_count,
        "deposit_method_excluded_net_cents": deposit_method_net,
        "payment_correction_count": correction_count,
        "payment_correction_released_cents": correction_released,
        "counts": [
            {
                "denomination_cents": denomination,
                "quantity": checked[denomination],
                "subtotal_cents": denomination * checked[denomination],
            }
            for denomination in sorted(checked, reverse=True)
        ],
        "warnings": warnings,
    }
