"""Asset document marker reading: parsing and the register query.

Documents are audit markers (see :mod:`kitward.asset_documents`); this
module owns reading them back -- validating each marker's detail,
joining asset context in one set-based query, resolving which
document of each kind is current, and judging expiry at a moment.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from kitward.errors import ValidationError
from kitward.markers import marker_register_entries, stored_moment
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

# Documents are audit rows under this action; see the register docstring.
REGISTERED_ACTION = "asset_document.registered"

# The paperwork vocabulary. A fixed set, so a typo cannot invent a kind
# that no requirement will ever ask for; "other" is the honest escape.
DOCUMENT_KINDS = (
    "certificate",
    "manual",
    "warranty",
    "insurance",
    "registration",
    "service_record",
    "other",
)


def parse_marker(row: dict[str, Any]) -> dict[str, Any] | None:
    """The marker detail as a document, or None when it cannot be read.

    A marker counts only when every field this module writes is present
    with the right shape; anything else is unreadable rather than
    half-trusted, so it can never satisfy a requirement by accident.
    """
    try:
        detail = json.loads(str(row["detail"]))
    except json.JSONDecodeError:
        return None
    if not isinstance(detail, dict):
        return None
    kind = detail.get("kind")
    title = detail.get("title")
    reference = detail.get("reference")
    expires_at = detail.get("expires_at")
    if kind not in DOCUMENT_KINDS:
        return None
    if not isinstance(title, str) or not title.strip():
        return None
    if not isinstance(reference, str) or not reference.strip():
        return None
    if expires_at is not None:
        if not isinstance(expires_at, str):
            return None
        try:
            # A fractional expiry is unreadable, not truncated: the
            # register only ever writes whole seconds.
            expires_at = format_instant(stored_moment(expires_at, field="expires_at"))
        except ValidationError:
            return None
    return {
        "kind": kind,
        "title": title,
        "reference": reference,
        "expires_at": expires_at,
    }


def documents(store: Store, *, asset_id: int | None = None) -> list[dict[str, Any]]:
    """Every document marker, oldest first, with asset context joined in.

    One set-based query for the whole register; ``current`` is resolved
    here (latest marker per asset and kind) so every reader agrees.
    """
    found = marker_register_entries(
        store,
        REGISTERED_ACTION,
        asset_id,
        parse_marker,
        ("kind", "title", "reference", "expires_at"),
    )
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for document in found:
        document["current"] = False
        if document["readable"]:
            latest[(document["asset_code"], document["kind"])] = document
    for document in latest.values():
        document["current"] = True
    return found


def with_expiry(document: dict[str, Any], as_of: datetime) -> dict[str, Any]:
    """Copy a document with its expiry judged at ``as_of``.

    ``expired`` is true only when an expiry exists and has been reached
    (expiring exactly at ``as_of`` is expired: the paper no longer
    covers that instant). ``days_to_expiry`` is whole days, negative
    once expired, ``None`` for documents that never expire.
    """
    result = dict(document)
    expires_at = document["expires_at"]
    if expires_at is None:
        result["expired"] = False
        result["days_to_expiry"] = None
        return result
    expiry = parse_instant(expires_at, field="expires_at")
    result["expired"] = expiry <= as_of
    result["days_to_expiry"] = (expiry - as_of).days
    return result
