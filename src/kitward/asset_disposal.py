"""Disposal workflow for retired and lost assets, without a disposal table.

Three recorded steps, each an audit row on the asset:
:func:`propose_disposal` (reason, expected proceeds, depreciation
terms snapshotted so a policy change cannot restate an open
disposal), :func:`approve_disposal` (approver must differ from the
proposer; :func:`reject_disposal` closes a proposal instead), then
:func:`record_sale` or :func:`write_off_disposal`, which recompute
book value under the proposal's terms via
:mod:`kitward.depreciation` and record gain/loss to the cent. Only
``retired``/``lost`` assets, never while out on a rental; a completed
disposal is terminal.

State is a marker convention over the audit log, not a table: latest
disposal row wins, each detail JSON carrying exact figures. The
database file is the security boundary, but through the API only
this module writes these actions and every transition re-checks
state inside its transaction. An unparseable marker means state
``unknown`` and refuses transitions rather than guessing.

Limits: completion does not delete the asset (fleet valuation still
includes it retired/lost); a found written-off asset may return to
``available`` but its disposal stands; proceeds are recorded, not
collected; book value follows the depreciation model, so editing
``replacement_cents`` restates an open proposal's completion figure.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward import depreciation
from kitward.asset_disposal_report import asset_row as _asset_row
from kitward.asset_disposal_report import disposal_report as disposal_report
from kitward.asset_disposal_report import disposal_status as disposal_status
from kitward.asset_disposal_report import moment as _moment
from kitward.disposal_records import (
    APPROVED_ACTION as APPROVED_ACTION,
)
from kitward.disposal_records import (
    COMPLETED_ACTION as COMPLETED_ACTION,
)
from kitward.disposal_records import (
    PROPOSED_ACTION as PROPOSED_ACTION,
)
from kitward.disposal_records import (
    REJECTED_ACTION as REJECTED_ACTION,
)
from kitward.disposal_records import (
    _open_proposal,
    _records,
    _refuse_unknown,
    _summary,
    _written,
)
from kitward.errors import ConflictError, StateError
from kitward.markers import checked_cents, write_marker
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import optional_text, require_actor, require_text

# Default valuation policy for a proposal that does not state its own.
DEFAULT_METHOD = "straight_line"
DEFAULT_LIFE_YEARS = 5
DEFAULT_SALVAGE_PERCENT = 10

_DISPOSABLE_STATUSES = ("retired", "lost")
_VALUATION_KEYS = ("method", "life_years", "salvage_percent", "cost_cents", "book_value_cents")


def _check_disposable(store: Store, asset: dict[str, Any]) -> None:
    """Status and possession guards shared by proposing and completing."""
    if asset["status"] not in _DISPOSABLE_STATUSES:
        raise StateError(
            f"asset {asset['code']!r} is {asset['status']}; only retired or lost "
            "assets can be disposed of",
            code="asset_not_disposable",
        )
    out = store.fetch_one(
        "SELECT rt.id AS rental_id FROM rentals rt "
        "JOIN reservation_lines l ON l.reservation_id = rt.reservation_id "
        "WHERE rt.status = 'out' AND l.asset_id = ? ORDER BY rt.id LIMIT 1",
        (int(asset["id"]),),
    )
    if out is not None:
        raise StateError(
            f"asset {asset['code']!r} is still out on rental {out['rental_id']} "
            "and cannot be disposed of",
            code="asset_out",
        )


def _book_value(
    store: Store, asset: dict[str, Any], terms: dict[str, Any], moment: datetime
) -> dict[str, Any]:
    return depreciation.book_value(
        store,
        str(asset["code"]),
        str(terms["method"]),
        int(terms["life_years"]),
        int(terms["salvage_percent"]),
        as_of=moment,
    )


def propose_disposal(
    store: Store,
    actor: str,
    asset_code: str,
    reason: str,
    expected_proceeds_cents: int,
    *,
    method: str = DEFAULT_METHOD,
    life_years: int = DEFAULT_LIFE_YEARS,
    salvage_percent: int = DEFAULT_SALVAGE_PERCENT,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Propose disposing of a retired or lost asset, terms snapshotted and
    book value at ``as_of`` recorded; refusals write nothing."""
    actor = require_actor(actor)
    reason = require_text(reason, field="reason", max_length=500)
    expected = checked_cents(expected_proceeds_cents, field="expected_proceeds_cents")
    moment = _moment(as_of)
    terms = {"method": method, "life_years": life_years, "salvage_percent": salvage_percent}
    with store.transaction():
        asset = _asset_row(store, asset_code)
        _check_disposable(store, asset)
        records = _records(store, int(asset["id"]))
        current = records[-1] if records else None
        _refuse_unknown(asset, current)
        if current is not None and current["state"] == "completed":
            raise ConflictError(
                f"asset {asset['code']!r} has already been disposed of "
                f"({current['detail'].get('kind', 'completed')} at "
                f"{current['detail'].get('completed_at', current['recorded_at'])})",
                code="disposal_already_completed",
            )
        if current is not None and current["state"] in ("proposed", "approved"):
            raise ConflictError(
                f"asset {asset['code']!r} already has an open disposal proposal "
                f"by {current['detail'].get('proposed_by', current['actor'])}",
                code="disposal_already_open",
            )
        valued = _book_value(store, asset, terms, moment)
        detail = {
            "reason": reason,
            "expected_proceeds_cents": expected,
            **{key: valued[key] for key in _VALUATION_KEYS},
            "expected_gain_loss_cents": expected - int(valued["book_value_cents"]),
            "proposed_by": actor,
            "proposed_at": format_instant(moment),
        }
        write_marker(store, actor, PROPOSED_ACTION, "asset", int(asset["id"]), detail)
        return _summary(asset, _written(actor, PROPOSED_ACTION, detail, moment))


def _require_open(
    store: Store, asset_code: str, states: tuple[str, ...], *, verb: str
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """Asset, its records and the current record, if the state allows ``verb``."""
    asset = _asset_row(store, asset_code)
    records = _records(store, int(asset["id"]))
    current = records[-1] if records else None
    _refuse_unknown(asset, current)
    if current is None or current["state"] not in states:
        state = "none" if current is None else str(current["state"])
        raise StateError(
            f"asset {asset['code']!r} cannot be {verb}: disposal state is {state}",
            code="disposal_bad_state",
        )
    return asset, records, current


def _decide(
    store: Store, actor: str, asset_code: str, *, approve: bool, reason: str, as_of: datetime | None
) -> dict[str, Any]:
    """Shared approval/rejection of an open proposal."""
    actor = require_actor(actor)
    moment = _moment(as_of)
    states = ("proposed",) if approve else ("proposed", "approved")
    with store.transaction():
        asset, records, _current_record = _require_open(
            store, asset_code, states, verb="approved" if approve else "rejected"
        )
        proposal = _open_proposal(records)
        assert proposal is not None  # an open state implies its proposal
        proposer = str(proposal["detail"].get("proposed_by", proposal["actor"]))
        if approve and actor == proposer:
            raise StateError(
                f"disposal of {asset['code']!r} was proposed by {proposer!r}; "
                "a different operator must approve it",
                code="disposal_same_actor",
            )
        if approve:
            action, state = APPROVED_ACTION, "approved"
            detail = {"approved_by": actor, "approved_at": format_instant(moment)}
        else:
            action, state = REJECTED_ACTION, "rejected"
            detail = {
                "rejected_by": actor,
                "rejected_at": format_instant(moment),
                "rejection_reason": optional_text(reason, field="reason", max_length=500),
            }
        write_marker(store, actor, action, "asset", int(asset["id"]), detail)
        return {**_summary(asset, proposal), **detail, "state": state}


def approve_disposal(
    store: Store, actor: str, asset_code: str, *, as_of: datetime | None = None
) -> dict[str, Any]:
    """Approve an open proposal. The approver must not be the proposer."""
    return _decide(store, actor, asset_code, approve=True, reason="", as_of=as_of)


def reject_disposal(
    store: Store, actor: str, asset_code: str, reason: str = "", *, as_of: datetime | None = None
) -> dict[str, Any]:
    """Close an open proposal without disposing; a fresh one may follow.

    Allowed from ``proposed`` and ``approved`` alike, and by the
    proposer, which is how a proposal is withdrawn.
    """
    return _decide(store, actor, asset_code, approve=False, reason=reason, as_of=as_of)


def _complete(
    store: Store,
    actor: str,
    asset_code: str,
    *,
    kind: str,
    proceeds_cents: int,
    buyer: str,
    as_of: datetime | None,
) -> dict[str, Any]:
    """Shared completion: sale and write-off differ only in proceeds."""
    actor = require_actor(actor)
    proceeds = checked_cents(proceeds_cents, field="proceeds_cents")
    buyer = optional_text(buyer, field="buyer", max_length=200)
    moment = _moment(as_of)
    with store.transaction():
        asset, records, _current_record = _require_open(
            store, asset_code, ("approved",), verb="completed"
        )
        _check_disposable(store, asset)
        proposal = _open_proposal(records)
        assert proposal is not None
        terms = proposal["detail"]
        valued = _book_value(store, asset, terms, moment)
        book = int(valued["book_value_cents"])
        detail = {
            "kind": kind,
            "reason": terms.get("reason", ""),
            "expected_proceeds_cents": terms.get("expected_proceeds_cents"),
            "proceeds_cents": proceeds,
            "buyer": buyer,
            **{key: valued[key] for key in _VALUATION_KEYS},
            "accumulated_cents": valued["accumulated_cents"],
            "gain_loss_cents": proceeds - book,
            "proposed_by": terms.get("proposed_by", proposal["actor"]),
            "proposed_at": terms.get("proposed_at"),
            "completed_by": actor,
            "completed_at": format_instant(moment),
        }
        write_marker(store, actor, COMPLETED_ACTION, "asset", int(asset["id"]), detail)
        return _summary(asset, _written(actor, COMPLETED_ACTION, detail, moment))


def record_sale(
    store: Store,
    actor: str,
    asset_code: str,
    proceeds_cents: int,
    *,
    buyer: str = "",
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Record the sale of an approved disposal for exact proceeds.

    Proceeds may be zero but never negative; gain/loss against book
    value at ``as_of`` is exact cents.
    """
    return _complete(
        store,
        actor,
        asset_code,
        kind="sold",
        proceeds_cents=proceeds_cents,
        buyer=buyer,
        as_of=as_of,
    )


def write_off_disposal(
    store: Store, actor: str, asset_code: str, *, as_of: datetime | None = None
) -> dict[str, Any]:
    """Write off an approved disposal: no proceeds, whole book value lost
    (salvage value for a fully depreciated asset, never silently zero)."""
    return _complete(
        store, actor, asset_code, kind="write_off", proceeds_cents=0, buyer="", as_of=as_of
    )
