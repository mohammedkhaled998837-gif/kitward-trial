"""Photo marker reading: the audit-marker convention and its parsing.

The register itself lives in :mod:`kitward.asset_photos`; this module
owns the marker shape -- the action name, the evidence vocabulary --
and the one set-based read every listing and report shares, so they
always agree on what evidence exists. A marker counts only when every
field the register writes is present with the right shape; anything
else is unreadable rather than half-trusted, so it can never complete
a pair by accident.
"""

from __future__ import annotations

from typing import Any

from kitward import markers
from kitward.errors import ValidationError
from kitward.markers import marker_register_entries
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

# Photos are audit rows under this action; see the register docstring.
REGISTERED_ACTION = "asset_photo.registered"

# The evidence vocabulary. A fixed set, so a typo cannot invent a kind
# that the pair report will never look for.
PHOTO_KINDS = ("checkout", "return", "inspection")

# Kinds that only mean anything against a specific hire.
RENTAL_KINDS = ("checkout", "return")

MAX_ID = 2**63 - 1


def parse_marker(row: dict[str, Any]) -> dict[str, Any] | None:
    """The marker detail as a photo, or None when it cannot be read.

    A marker counts only when every field this module writes is present
    with the right shape; anything else is unreadable rather than
    half-trusted, so it can never complete a pair by accident.
    """
    detail = markers.parse_detail(row)
    if detail is None:
        return None
    kind = detail.get("kind")
    reference = detail.get("reference")
    taken_at = detail.get("taken_at")
    rental_id = detail.get("rental_id")
    note = detail.get("note", "")
    if kind not in PHOTO_KINDS:
        return None
    if not isinstance(reference, str) or not reference.strip():
        return None
    if not isinstance(taken_at, str) or "." in taken_at:
        # A fractional second would be silently truncated by the
        # parser; registration refuses those, so the read path must
        # not half-trust them either.
        return None
    try:
        taken_at = format_instant(parse_instant(taken_at, field="taken_at"))
    except ValidationError:
        return None
    if rental_id is not None and (
        isinstance(rental_id, bool)
        or not isinstance(rental_id, int)
        or not 1 <= rental_id <= MAX_ID
    ):
        return None
    if kind in RENTAL_KINDS and rental_id is None:
        return None
    if not isinstance(note, str):
        return None
    return {
        "kind": kind,
        "reference": reference,
        "taken_at": taken_at,
        "rental_id": rental_id,
        "note": note,
    }


def photos(store: Store, *, asset_id: int | None = None) -> list[dict[str, Any]]:
    """Every photo marker, oldest first, with asset context joined in.

    One set-based query for the whole register, so listing and the
    pair report always agree on what evidence exists.
    """
    return marker_register_entries(
        store,
        REGISTERED_ACTION,
        asset_id,
        parse_marker,
        ("kind", "reference", "taken_at", "rental_id", "note"),
    )
