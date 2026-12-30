"""Asset document expiry and requirement compliance reports.

The register itself lives in :mod:`kitward.asset_documents`; this
layer reads the same audit markers and judges them against a moment:
which current documents lapse within a window, and which live assets
lack a required kind of current, unexpired paper. Nothing here
blocks a checkout -- these are reports for whoever decides that, not
gates. A requirement is met only by a current document that has not
expired at ``as_of``; an expired current document is reported as
``expired`` (renew it) rather than ``absent`` (file one), because
the remedy differs. Retired and lost assets are excluded entirely:
assets that no longer work need no current paperwork.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any

from kitward.asset_documents_markers import DOCUMENT_KINDS
from kitward.asset_documents_markers import documents as _documents
from kitward.asset_documents_markers import with_expiry as _with_expiry
from kitward.errors import NotFoundError, ValidationError
from kitward.markers import stored_moment
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_choice, require_code, require_int

# Assets that no longer work need no current paperwork.
LIVE_STATUSES = ("available", "maintenance")

MAX_WITHIN_DAYS = 3650


def moment(value: datetime | str | None, *, field: str) -> datetime | None:
    """An optional whole-second instant, aware datetime or ISO text, in UTC.

    Fractional seconds are refused rather than truncated, and an
    offset-less or broken tzinfo is refused rather than read in the
    host's local zone; the offending value is never rendered, so an
    absurd non-datetime cannot crash the refusal itself.
    """
    if value is None:
        return None
    if isinstance(value, str) and len(value.strip()) > 64:
        # No ISO instant is this long; refuse before the parser can
        # embed the whole refused text in its message.
        raise ValidationError(f"{field} must be an ISO-8601 instant", code="bad_time")
    return stored_moment(value, field=field)


def as_of_moment(value: datetime | str | None) -> datetime:
    found = moment(value, field="as_of")
    return found if found is not None else utc_now()


def expiring_documents(
    store: Store,
    *,
    within_days: int = 30,
    as_of: datetime | str | None = None,
) -> dict[str, Any]:
    """Current documents expiring within the window, soonest first.

    Already-expired documents are included (they are the most urgent
    renewals) and counted separately. Superseded documents never
    appear: only the current paper can lapse. Live assets only --
    a retired asset's expired certificate needs no renewal.
    """
    within_days = require_int(within_days, field="within_days", minimum=0, maximum=MAX_WITHIN_DAYS)
    judged = as_of_moment(as_of)
    try:
        horizon = judged + timedelta(days=within_days)
    except OverflowError:
        # as_of near 9999-12-31 has no representable horizon; refuse
        # typed rather than crash on the date arithmetic.
        raise ValidationError(
            "as_of plus within_days is beyond the last representable instant",
            code="bad_time",
        ) from None
    due: list[dict[str, Any]] = []
    for document in _documents(store):
        if not document["current"] or document["asset_status"] not in LIVE_STATUSES:
            continue
        if document["expires_at"] is None:
            continue
        if parse_instant(document["expires_at"], field="expires_at") <= horizon:
            due.append(_with_expiry(document, judged))
    due.sort(
        key=lambda document: (document["expires_at"], document["asset_code"], document["kind"])
    )
    return {
        "as_of": format_instant(judged),
        "within_days": within_days,
        "documents": due,
        "count": len(due),
        "expired_count": sum(1 for document in due if document["expired"]),
    }


def checked_requirements(
    store: Store, required_kinds: Mapping[str, Iterable[str]]
) -> dict[str, tuple[str, ...]]:
    """Validate the category-to-kinds mapping; unknown codes are errors.

    A mistyped category or kind must not masquerade as "nothing
    required", so both are refused rather than skipped.
    """
    if not isinstance(required_kinds, Mapping):
        raise ValidationError(
            "required_kinds must map category codes to document kinds",
            code="bad_requirements",
        )
    known = {str(row["code"]) for row in store.fetch_all("SELECT code FROM categories")}
    checked: dict[str, tuple[str, ...]] = {}
    for raw_category, raw_kinds in required_kinds.items():
        category = require_code(raw_category, field="category_code")
        if category in checked:
            raise ValidationError(
                f"category {category!r} is listed twice", code="duplicate_category"
            )
        if category not in known:
            raise NotFoundError(f"no category with code {category!r}", code="category_not_found")
        if isinstance(raw_kinds, (str, bytes)) or not isinstance(raw_kinds, Iterable):
            raise ValidationError(
                f"required kinds for {category} must be a list of kinds",
                code="bad_requirements",
            )
        kinds: list[str] = []
        for raw_kind in raw_kinds:
            kind = require_choice(raw_kind, DOCUMENT_KINDS, field="kind")
            if kind in kinds:
                raise ValidationError(
                    f"kind {kind!r} is required twice for {category}",
                    code="duplicate_kind",
                )
            kinds.append(kind)
        checked[category] = tuple(kinds)
    return checked


def missing_required(
    store: Store,
    required_kinds: Mapping[str, Iterable[str]],
    *,
    as_of: datetime | str | None = None,
) -> dict[str, Any]:
    """Live assets missing a required current document, by category.

    A requirement is met only by a current document of that kind that
    has not expired at ``as_of``; an expired current document is
    reported as ``expired`` (renew it) rather than ``absent`` (file
    one), because the remedy differs. Retired and lost assets are
    excluded entirely. Categories absent from the mapping require
    nothing and are not reported.
    """
    requirements = checked_requirements(store, required_kinds)
    judged = as_of_moment(as_of)
    current: dict[tuple[str, str], dict[str, Any]] = {}
    for document in _documents(store):
        if document["current"]:
            current[(document["asset_code"], document["kind"])] = document
    assets = store.fetch_all(
        "SELECT a.code, a.name, a.status, c.code AS category_code, d.code AS depot_code "
        "FROM assets a JOIN categories c ON c.id = a.category_id "
        "JOIN depots d ON d.id = a.depot_id "
        "WHERE a.status IN (?, ?) ORDER BY c.code, a.code",
        LIVE_STATUSES,
    )
    missing: list[dict[str, Any]] = []
    checked_assets = 0
    compliant_assets = 0
    for asset in assets:
        kinds = requirements.get(str(asset["category_code"]))
        if not kinds:
            continue
        checked_assets += 1
        gaps: list[dict[str, Any]] = []
        for kind in kinds:
            held = current.get((str(asset["code"]), kind))
            if held is None:
                gaps.append({"kind": kind, "reason": "absent", "expires_at": None})
            elif held["expires_at"] is not None and (
                parse_instant(held["expires_at"], field="expires_at") <= judged
            ):
                gaps.append({"kind": kind, "reason": "expired", "expires_at": held["expires_at"]})
        if gaps:
            missing.append(
                {
                    "asset_code": asset["code"],
                    "asset_name": asset["name"],
                    "asset_status": asset["status"],
                    "category_code": asset["category_code"],
                    "depot_code": asset["depot_code"],
                    "missing": gaps,
                }
            )
        else:
            compliant_assets += 1
    return {
        "as_of": format_instant(judged),
        "requirements": {category: list(kinds) for category, kinds in sorted(requirements.items())},
        "checked_assets": checked_assets,
        "compliant_assets": compliant_assets,
        "assets_with_gaps": len(missing),
        "missing": missing,
    }
