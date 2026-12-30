"""Condition photo register: checkout, return and inspection evidence.

A photograph is how a depot proves an asset's condition when it left
and when it came back, which is what settles a damage dispute. Each
photo is one audit marker on the asset (action
:data:`REGISTERED_ACTION`, JSON detail carrying kind, reference,
taken-at instant and the rental it belongs to), so there is no photos
table and the evidence trail survives exactly as long as the audit
trail does. The reference is whatever locates the image -- a file
path, a URL, a camera-roll id; Kitward records it, it does not fetch
or verify the image behind it.

Checkout and return photos must name their rental, and the asset must
be on that rental: an unlinked condition photo cannot later be matched
to the hire it was meant to prove, so it is refused rather than filed
uselessly. Inspection photos may stand alone against the asset, or
name a rental when the inspection happened during one. Several photos
of one kind are normal (angles, close-ups); re-registering the exact
same reference for the same asset, kind and rental is a duplicate.

Timing is judged against the rental, not the registration instant:
a checkout photo may be taken while the asset is being prepared, so
it only has to predate the return; a return photo requires a returned
rental and a taken-at instant at or after the return stamp.

:func:`missing_pairs` is the exact gap report: for every rental line,
whether a checkout photo exists and, once the rental is returned,
whether a return photo exists. A rental still out is not missing its
return photo yet; that side is reported as pending, never as a gap.

Limits: the marker convention is not proof -- the database file is
the security boundary, and a hand-written marker with unparseable
detail surfaces as an unreadable record that satisfies no pair.
Nothing here blocks a checkout or a return; the gap report is for
whoever decides that, not a gate.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward import markers
from kitward.asset_photos_markers import MAX_ID as _MAX_ID
from kitward.asset_photos_markers import PHOTO_KINDS, REGISTERED_ACTION
from kitward.asset_photos_markers import RENTAL_KINDS as _RENTAL_KINDS
from kitward.asset_photos_markers import photos as _photos
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import (
    checked_optional_text,
    require_actor,
    require_choice,
    require_int,
    require_text,
)

__all__ = [
    "PHOTO_KINDS",
    "REGISTERED_ACTION",
    "list_photos",
    "missing_pairs",
    "register_photo",
]


def _checked_rental_id(value: int) -> int:
    return require_int(value, field="rental_id", minimum=1, maximum=_MAX_ID)


def _asset_row(store: Store, asset_code: str) -> dict[str, Any]:
    return markers.asset_row(
        store,
        asset_code,
        columns=(
            "a.id, a.code, a.name, a.status, "
            "(SELECT c.code FROM categories c WHERE c.id = a.category_id) "
            "AS category_code, d.code AS depot_code"
        ),
    )


def _rental_row(store: Store, rental_id: int) -> dict[str, Any]:
    row = store.fetch_one(
        "SELECT r.id, r.reservation_id, r.checked_out_at, r.due_at, "
        "r.returned_at, r.status, cu.code AS customer_code "
        "FROM rentals r JOIN reservations rv ON rv.id = r.reservation_id "
        "JOIN customers cu ON cu.id = rv.customer_id WHERE r.id = ?",
        (rental_id,),
    )
    if row is None:
        raise NotFoundError(f"no rental with id {rental_id}", code="rental_not_found")
    return row


def register_photo(
    store: Store,
    actor: str,
    asset_code: str,
    reference: str,
    kind: str,
    at: datetime | str | None = None,
    *,
    rental_id: int | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Register one condition photo against an asset.

    ``at`` is when the photo was taken (default: now), not when it is
    filed; registering late is normal and the taken-at instant is what
    the timing rules judge. Checkout and return photos must name a
    rental the asset is on; inspection photos may. The same reference
    twice for one asset, kind and rental is a duplicate, refused with
    nothing written. Any asset may be photographed, retired and lost
    included (the disposal file is still evidence).
    """
    actor = require_actor(actor)
    kind = require_choice(kind, PHOTO_KINDS, field="kind")
    reference = require_text(reference, field="reference", max_length=500)
    note = checked_optional_text(note, field="note")
    taken_at = markers.stored_moment(at, field="at")
    if kind in _RENTAL_KINDS and rental_id is None:
        raise ValidationError(f"a {kind} photo must name its rental", code="rental_required")
    checked_rental = _checked_rental_id(rental_id) if rental_id is not None else None
    with store.transaction():
        asset = _asset_row(store, asset_code)
        if checked_rental is not None:
            rental = _rental_row(store, checked_rental)
            on_rental = store.fetch_one(
                "SELECT 1 AS present FROM reservation_lines "
                "WHERE reservation_id = ? AND asset_id = ?",
                (int(rental["reservation_id"]), int(asset["id"])),
            )
            if on_rental is None:
                raise ValidationError(
                    f"asset {asset['code']} is not on rental {checked_rental}",
                    code="asset_not_on_rental",
                )
            returned_at = rental["returned_at"]
            if kind == "return":
                if rental["status"] != "returned" or returned_at is None:
                    raise StateError(
                        f"rental {checked_rental} has not been returned",
                        code="rental_not_returned",
                    )
                if taken_at < parse_instant(str(returned_at), field="returned_at"):
                    raise ValidationError(
                        "a return photo cannot predate the return",
                        code="bad_time",
                    )
            if (
                kind == "checkout"
                and returned_at is not None
                and taken_at > parse_instant(str(returned_at), field="returned_at")
            ):
                raise ValidationError(
                    "a checkout photo cannot postdate the return",
                    code="bad_time",
                )
        for existing in _photos(store, asset_id=int(asset["id"])):
            # A hand-written marker may carry a padded reference; it
            # still blocks registering the same reference stripped.
            if (
                existing["kind"] == kind
                and str(existing["reference"] or "").strip() == reference
                and existing["rental_id"] == checked_rental
            ):
                raise ConflictError(
                    f"asset {asset['code']} already has a {kind} photo "
                    f"with reference {reference!r}",
                    code="duplicate_photo",
                )
        markers.write_marker(
            store,
            actor,
            REGISTERED_ACTION,
            "asset",
            int(asset["id"]),
            {
                "kind": kind,
                "reference": reference,
                "taken_at": format_instant(taken_at),
                "rental_id": checked_rental,
                "note": note,
            },
        )
        registered = _photos(store, asset_id=int(asset["id"]))[-1]
    return registered


def list_photos(
    store: Store,
    asset_code: str | None = None,
    *,
    kind: str | None = None,
    rental_id: int | None = None,
) -> list[dict[str, Any]]:
    """Photos oldest first, optionally for one asset, kind or rental.

    An unknown asset or rental is an error, not an empty list.
    Unreadable markers are included flagged ``readable: False`` unless
    a kind or rental filter excludes them (they have neither to match).
    """
    if kind is not None:
        kind = require_choice(kind, PHOTO_KINDS, field="kind")
    asset_id: int | None = None
    if asset_code is not None:
        asset_id = int(_asset_row(store, asset_code)["id"])
    if rental_id is not None:
        _rental_row(store, _checked_rental_id(rental_id))
    photos = _photos(store, asset_id=asset_id)
    if kind is not None:
        photos = [photo for photo in photos if photo["kind"] == kind]
    if rental_id is not None:
        photos = [photo for photo in photos if photo["rental_id"] == rental_id]
    return photos


def missing_pairs(store: Store, rental_id: int | None = None) -> dict[str, Any]:
    """Checkout/return photo gaps, per rental line, exact counts.

    Every rental is checked (or the one named, unknown ids refused).
    A line is complete when a checkout photo exists and, for a
    returned rental, a return photo exists; several photos of a kind
    still count once toward completeness, with the counts reported.
    A rental still out has its return side ``pending``, not missing.
    Inspection photos never complete a pair. Unreadable markers are
    counted and satisfy nothing. Read-only.
    """
    if rental_id is not None:
        _rental_row(store, _checked_rental_id(rental_id))
    rentals = store.fetch_all(
        "SELECT r.id, r.checked_out_at, r.due_at, r.returned_at, r.status, "
        "cu.code AS customer_code, a.id AS asset_id, a.code AS asset_code, "
        "d.code AS depot_code "
        "FROM rentals r "
        "JOIN reservations rv ON rv.id = r.reservation_id "
        "JOIN customers cu ON cu.id = rv.customer_id "
        "JOIN reservation_lines rl ON rl.reservation_id = rv.id "
        "JOIN assets a ON a.id = rl.asset_id "
        "JOIN depots d ON d.id = a.depot_id "
        "WHERE (? IS NULL OR r.id = ?) ORDER BY r.id, a.code",
        (rental_id, rental_id),
    )
    counts: dict[tuple[int, str, str], int] = {}
    unreadable = 0
    for photo in _photos(store):
        if not photo["readable"]:
            unreadable += 1
        elif photo["rental_id"] is not None and photo["kind"] in _RENTAL_KINDS:
            key = (int(photo["rental_id"]), str(photo["asset_code"]), str(photo["kind"]))
            counts[key] = counts.get(key, 0) + 1
    rows: list[dict[str, Any]] = []
    by_rental: dict[int, dict[str, Any]] = {}
    for line in rentals:
        rid = int(line["id"])
        entry = by_rental.get(rid)
        if entry is None:
            entry = {
                "rental_id": rid,
                "customer_code": line["customer_code"],
                "status": line["status"],
                "checked_out_at": line["checked_out_at"],
                "due_at": line["due_at"],
                "returned_at": line["returned_at"],
                "lines": [],
                "complete": True,
            }
            by_rental[rid] = entry
            rows.append(entry)
        checkout = counts.get((rid, str(line["asset_code"]), "checkout"), 0)
        returned = counts.get((rid, str(line["asset_code"]), "return"), 0)
        missing: list[str] = []
        if checkout == 0:
            missing.append("checkout")
        if line["status"] == "returned" and returned == 0:
            missing.append("return")
        complete = not missing
        entry["lines"].append(
            {
                "asset_code": line["asset_code"],
                "depot_code": line["depot_code"],
                "checkout_photos": checkout,
                "return_photos": returned,
                "return_pending": line["status"] != "returned",
                "missing": missing,
                "complete": complete,
            }
        )
        entry["complete"] = bool(entry["complete"]) and complete
    lines = [line for entry in rows for line in entry["lines"]]
    return {
        "rentals": rows,
        "rentals_checked": len(rows),
        "complete_rentals": sum(1 for entry in rows if entry["complete"]),
        "incomplete_rentals": sum(1 for entry in rows if not entry["complete"]),
        "lines_checked": len(lines),
        "complete_lines": sum(1 for line in lines if line["complete"]),
        "missing_checkout": sum(1 for line in lines if "checkout" in line["missing"]),
        "missing_return": sum(1 for line in lines if "return" in line["missing"]),
        "unreadable_records": unreadable,
    }
