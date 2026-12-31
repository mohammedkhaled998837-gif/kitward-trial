"""Partial return of some lines of a multi-asset rental.

A rental's reservation lines are the physical items that went out. Some
of them can come back while the rest stay out: each returned line is
recorded once in ``rental_line_returns``, late days are priced on the
returned lines' daily rates only, damage/cleaning given at the counter
become charges of those kinds, and the share of the held deposit that
belongs to the returned lines becomes releasable (handed back through
the ordinary deposit-refund path, which caps itself at that share while
the rental is still out). The rental itself stays ``out`` until its
last line comes back, when it closes exactly like a full return.

The deposit share follows the lines' snapshotted deposits; when no line
carries a deposit it follows daily rates, and when neither exists it is
split evenly. Shares are computed cumulatively and rounded half up, so
the shares of all lines together release exactly the deposit held --
never a cent more. Money is integer cents throughout.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from kitward.deposit_balance import _weights as _weights
from kitward.errors import StateError, ValidationError
from kitward.ledger import rental_row, reservation_lines
from kitward.money import format_money
from kitward.rentals_checks import LATE_GRACE, out_rental, return_charges
from kitward.rentals_checks import checked_id as _checked_id
from kitward.rentals_checks import checked_nonnegative_cents as _checked_nonnegative_cents
from kitward.rentals_checks import require_aware as _require_aware
from kitward.store import Store, coded_id, refuse_future_money_event, utc_now
from kitward.timeparse import format_instant, late_days, parse_instant, zone_or_refuse
from kitward.turnaround import queue_returned_assets
from kitward.validation import optional_text, require_actor, require_code

__all__ = ["list_partial_returns", "partial_return", "returned_asset_ids"]


def _zone(store: Store, display_timezone: str | None) -> ZoneInfo:
    """The zone returned instants are shown in, refusing unknown names.

    An explicit name wins; otherwise the shop's configured timezone;
    otherwise UTC. An unreadable setting is an error, never a silent
    fallback that would show the customer the wrong wall time.
    """
    name = display_timezone
    if name is None:
        row = store.fetch_one("SELECT timezone FROM shop_settings WHERE id = 1")
        name = str(row["timezone"]) if row is not None else "UTC"
    if not isinstance(name, str) or not name.strip():
        raise ValidationError(
            "timezone must be an IANA name such as Africa/Cairo", code="bad_timezone"
        )
    return zone_or_refuse(name.strip(), f"timezone {name!r} is not an IANA name")


def _local_text(instant_text: str, zone: ZoneInfo) -> str:
    moment = parse_instant(instant_text, field="returned_at")
    return moment.astimezone(zone).isoformat(timespec="seconds")


def returned_asset_ids(store: Store, rental_id: int) -> set[int]:
    """Asset ids of this rental already brought back line by line."""
    rows = store.fetch_all(
        "SELECT asset_id FROM rental_line_returns WHERE rental_id = ?", (rental_id,)
    )
    return {int(row["asset_id"]) for row in rows}


def _cumulative_releasable(held_cents: int, weight: int, total_weight: int) -> int:
    """Deposit share for ``weight`` of ``total_weight``, rounded half up."""
    if weight >= total_weight:
        return held_cents
    return (2 * held_cents * weight + total_weight) // (2 * total_weight)


def partial_return(
    store: Store,
    actor: str,
    rental_id: int,
    asset_codes: Sequence[str],
    returned_at: datetime,
    damage_cents: int = 0,
    cleaning_cents: int = 0,
    note: str = "",
    display_timezone: str | None = None,
) -> dict[str, Any]:
    """Bring back some lines of an out rental; the rest stay out.

    Late days past the due instant (two-hour grace, as a full return)
    are charged at the returned lines' daily rates only, so a line
    brought back late is never charged again when the remainder comes
    in. Returning the last outstanding line closes the rental.
    """
    actor = require_actor(actor)
    rental_id = _checked_id(rental_id, field="rental_id")
    returned_at = _require_aware(returned_at, field="returned_at")
    damage_cents = _checked_nonnegative_cents(damage_cents, field="damage_cents")
    cleaning_cents = _checked_nonnegative_cents(cleaning_cents, field="cleaning_cents")
    if not isinstance(note, str):
        raise ValidationError("note must be text", code="bad_text")
    note = optional_text(note, field="note")
    if isinstance(asset_codes, str) or not asset_codes:
        raise ValidationError("name at least one asset to return", code="empty_selection")
    codes = [require_code(code, field="asset_code") for code in asset_codes]
    if len(set(codes)) != len(codes):
        raise ValidationError("each asset may be named only once", code="duplicate_asset")
    refuse_future_money_event(store, returned_at, event="return")
    with store.transaction():
        zone = _zone(store, display_timezone)
        rental = out_rental(store, rental_id, returned_at, refusal="nothing on it can be returned")
        lines = reservation_lines(store, int(rental["reservation_id"]))
        by_code = {str(line["asset_code"]): line for line in lines}
        already = returned_asset_ids(store, rental_id)
        returning: list[dict[str, Any]] = []
        for code in codes:
            line = by_code.get(code)
            if line is None:
                coded_id(store, "assets", code, exists_message=True)
                raise ValidationError(
                    f"asset {code!r} is not on rental {rental_id}", code="asset_not_on_rental"
                )
            if int(line["asset_id"]) in already:
                raise StateError(
                    f"asset {code!r} was already returned on rental {rental_id}",
                    code="already_returned",
                )
            returning.append(line)
        weights = _weights(lines)
        total_weight = sum(weights.values())
        held = int(rental["deposit_held_cents"])
        returned_weight = sum(weights[asset_id] for asset_id in already)
        releasable_before = _cumulative_releasable(held, returned_weight, total_weight)
        due_at = parse_instant(str(rental["due_at"]), field="due_at")
        days_late = late_days(due_at, returned_at, grace=LATE_GRACE)
        daily_total = sum(int(line["daily_rate_cents"]) for line in returning)
        late_cents = days_late * daily_total
        charges_added, damage_charged, damage_waived = return_charges(
            store,
            rental,
            late_cents=late_cents if late_cents > 0 else None,
            late_note=(
                f"{days_late} late day(s) at {format_money(daily_total)} per day "
                f"for {', '.join(codes)}"
            ),
            damage_cents=damage_cents,
            cleaning_cents=cleaning_cents,
            note=note,
            returned_at=returned_at,
        )
        # Damage/cleaning belong to the event, not to one line; they are
        # recorded on the first line's row so the event total is stored
        # exactly once and the rows still sum to the charges.
        recorded: list[dict[str, Any]] = []
        weight_so_far = returned_weight
        for index, line in enumerate(returning):
            asset_id = int(line["asset_id"])
            before = _cumulative_releasable(held, weight_so_far, total_weight)
            weight_so_far += weights[asset_id]
            share = _cumulative_releasable(held, weight_so_far, total_weight) - before
            line_late = days_late * int(line["daily_rate_cents"])
            cursor = store.connection.execute(
                "INSERT INTO rental_line_returns(rental_id, asset_id, returned_at, "
                "late_days, late_cents, damage_cents, cleaning_cents, "
                "deposit_releasable_cents, note, recorded_by, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    rental_id,
                    asset_id,
                    format_instant(returned_at),
                    days_late,
                    line_late,
                    damage_cents if index == 0 else 0,
                    cleaning_cents if index == 0 else 0,
                    share,
                    note,
                    actor,
                    format_instant(utc_now()),
                ),
            )
            row = store.fetch_one(
                "SELECT lr.*, a.code AS asset_code FROM rental_line_returns lr "
                "JOIN assets a ON a.id = lr.asset_id WHERE lr.id = ?",
                (cursor.lastrowid,),
            )
            assert row is not None
            row["returned_at_local"] = _local_text(str(row["returned_at"]), zone)
            recorded.append(row)
        remaining = [
            str(line["asset_code"])
            for line in lines
            if int(line["asset_id"]) not in already
            and int(line["asset_id"]) not in {int(item["asset_id"]) for item in returning}
        ]
        closed = not remaining
        if closed:
            store.connection.execute(
                "UPDATE rentals SET status = 'returned', returned_at = ? WHERE id = ?",
                (format_instant(returned_at), rental_id),
            )
        # Every asset that comes back enters turnaround, exactly like a
        # full return, whether or not the rental itself closes.
        turnaround_codes = queue_returned_assets(
            store, actor, rental_id, [int(line["asset_id"]) for line in returning], at=returned_at
        )
        releasable_total = _cumulative_releasable(held, weight_so_far, total_weight)
        store.audit(
            actor,
            "rental.partial_return",
            "rental",
            rental_id,
            f"assets {','.join(codes)} late_days {days_late} damage {damage_cents} "
            f"cleaning {cleaning_cents} deposit_releasable "
            f"{releasable_total - releasable_before} remaining {len(remaining)}",
        )
        return {
            "rental_id": rental_id,
            "customer_code": rental["customer_code"],
            "status": "returned" if closed else "out",
            "returned_at": format_instant(returned_at),
            "returned_at_local": _local_text(format_instant(returned_at), zone),
            "timezone": str(zone),
            "returned_assets": codes,
            "remaining_assets": remaining,
            "late_days": days_late,
            "damage_assessed_cents": damage_cents,
            "damage_charged_cents": damage_charged,
            "damage_waived_cents": damage_waived,
            "charges_added": charges_added,
            "turnaround_asset_codes": turnaround_codes,
            "deposit_held_cents": held,
            "deposit_releasable_cents": releasable_total - releasable_before,
            "deposit_releasable_total_cents": releasable_total,
            "deposit_not_yet_releasable_cents": held - releasable_total,
            "line_returns": recorded,
        }


def list_partial_returns(
    store: Store, rental_id: int, display_timezone: str | None = None
) -> list[dict[str, Any]]:
    """Every line brought back on a rental, oldest first.

    An unknown rental is ``not_found``, never an empty list: a read
    failure must not look like "nothing was returned".
    """
    rental_id = _checked_id(rental_id, field="rental_id")
    rental_row(store, rental_id)
    zone = _zone(store, display_timezone)
    rows = store.fetch_all(
        "SELECT lr.*, a.code AS asset_code FROM rental_line_returns lr "
        "JOIN assets a ON a.id = lr.asset_id WHERE lr.rental_id = ? "
        "ORDER BY lr.returned_at, lr.id",
        (rental_id,),
    )
    for row in rows:
        row["returned_at_local"] = _local_text(str(row["returned_at"]), zone)
        row["timezone"] = str(zone)
    return rows
