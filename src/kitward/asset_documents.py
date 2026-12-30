"""Asset documents register: certificates, manuals and their expiry.

Paperwork follows the asset, not the rental: a generator's safety
certificate, an operator manual, an insurance schedule. Each document
is one audit marker on the asset (action
:data:`REGISTERED_ACTION`, JSON detail carrying kind, title, reference
and expiry), so there is no documents table and the register survives
exactly as long as the audit trail does. The reference is whatever
locates the paper -- a file path, a URL, a binder number; Kitward
records it, it does not fetch or verify the document behind it.

The latest registration of a kind is that kind's *current* document;
registering a renewal supersedes the previous one, which stays in the
history flagged ``current: False``. Re-registering the exact same
reference for the same asset and kind is refused as a duplicate, so a
renewal must name its new paper. A document may be registered already
expired (the register describes reality, it does not tidy it); expiry
is judged against ``as_of`` at read time, never stored as a flag that
would go stale.

Limits: the marker convention is not proof -- the database file is
the security boundary, and a hand-written marker with unparseable
detail surfaces as an unreadable record that satisfies no requirement.
Nothing here blocks a checkout; :func:`missing_required` is a report
for whoever decides that, not a gate.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from kitward.asset_documents_compliance import as_of_moment as _as_of
from kitward.asset_documents_compliance import expiring_documents, missing_required
from kitward.asset_documents_compliance import moment as _moment
from kitward.asset_documents_markers import DOCUMENT_KINDS, REGISTERED_ACTION
from kitward.asset_documents_markers import documents as _documents
from kitward.asset_documents_markers import with_expiry as _with_expiry
from kitward.asset_report_support import asset_row
from kitward.errors import ConflictError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_actor, require_choice, require_text

__all__ = [
    "DOCUMENT_KINDS",
    "REGISTERED_ACTION",
    "expiring_documents",
    "list_documents",
    "missing_required",
    "register_document",
]


def _asset_row(store: Store, asset_code: str) -> dict[str, Any]:
    return asset_row(
        store,
        asset_code,
        "SELECT a.id, a.code, a.name, a.status, c.code AS category_code, "
        "d.code AS depot_code FROM assets a "
        "JOIN categories c ON c.id = a.category_id "
        "JOIN depots d ON d.id = a.depot_id WHERE a.code = ?",
    )


def register_document(
    store: Store,
    actor: str,
    asset_code: str,
    kind: str,
    title: str,
    reference: str,
    expires_at: datetime | str | None = None,
    *,
    as_of: datetime | str | None = None,
) -> dict[str, Any]:
    """Register one document against an asset; it becomes current.

    Any asset may carry paperwork, retired and lost included (the
    disposal file is still paperwork). The same reference twice for
    one asset and kind is a duplicate, refused with nothing written;
    a renewal names its new reference and supersedes the old document.
    """
    actor = require_actor(actor)
    kind = require_choice(kind, DOCUMENT_KINDS, field="kind")
    title = require_text(title, field="title")
    reference = require_text(reference, field="reference", max_length=500)
    expiry = _moment(expires_at, field="expires_at")
    moment = _as_of(as_of)
    with store.transaction():
        asset = _asset_row(store, asset_code)
        for existing in _documents(store, asset_id=int(asset["id"])):
            if existing["kind"] == kind and existing["reference"] == reference:
                raise ConflictError(
                    f"asset {asset['code']} already has a {kind} document "
                    f"with reference {reference!r}",
                    code="duplicate_document",
                )
        detail = json.dumps(
            {
                "kind": kind,
                "title": title,
                "reference": reference,
                "expires_at": format_instant(expiry) if expiry is not None else None,
            },
            sort_keys=True,
        )
        store.audit(actor, REGISTERED_ACTION, "asset", int(asset["id"]), detail)
        registered = _documents(store, asset_id=int(asset["id"]))[-1]
    return _with_expiry(registered, moment)


def list_documents(
    store: Store,
    asset_code: str | None = None,
    *,
    kind: str | None = None,
    current_only: bool = False,
    as_of: datetime | str | None = None,
) -> list[dict[str, Any]]:
    """Documents oldest first, optionally for one asset or kind.

    An unknown asset is an error, not an empty list. Unreadable
    markers are included flagged ``readable: False`` unless a kind
    filter excludes them (they have no kind to match).
    """
    if kind is not None:
        kind = require_choice(kind, DOCUMENT_KINDS, field="kind")
    if not isinstance(current_only, bool):
        raise ValidationError("current_only must be true or false", code="bad_bool")
    moment = _as_of(as_of)
    asset_id: int | None = None
    if asset_code is not None:
        asset_id = int(_asset_row(store, asset_code)["id"])
    documents = _documents(store, asset_id=asset_id)
    if kind is not None:
        documents = [document for document in documents if document["kind"] == kind]
    if current_only:
        documents = [document for document in documents if document["current"]]
    return [_with_expiry(document, moment) for document in documents]
