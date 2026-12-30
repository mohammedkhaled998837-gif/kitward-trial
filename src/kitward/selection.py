"""Shared reservation selection: window, customer and asset expansion.

Drafting a reservation and quoting one must agree exactly on what a
selection means, so both go through here: the window is validated the
same way, the customer and every named asset or kit must exist, kits
expand to their member assets, naming one asset twice -- directly,
through a kit, or through two kits -- is refused because the customer
would be priced twice for one physical item, and retired or lost assets
cannot be selected at all. An asset in maintenance may be selected; it
blocks confirmation (and a quote reports it as unavailable) until it is
back in service.

The blocking-status constants also live here: confirmation, quoting and
availability search must all treat the same statuses as holding an
asset, or a quote could promise what confirmation then refuses.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.markers import stored_moment
from kitward.store import Store
from kitward.timeparse import format_instant, require_window

# Statuses that hold an asset against other bookings. Drafts hold nothing,
# and cancelled or expired reservations have released whatever they held.
BLOCKING_RESERVATION_STATUSES = ("confirmed", "fulfilled")
BLOCKING_MAINTENANCE_STATUSES = ("scheduled", "in_progress")
BLOCKING_TRANSFER_STATUSES = ("planned", "in_transit")

# Asset statuses that can never be promised to a customer.
UNBOOKABLE_ASSET_STATUSES = ("maintenance", "retired", "lost")


def checked_instant(moment: datetime, *, field: str = "time") -> str:
    """Validate one aware, whole-second instant and return its stored form.

    Stored instants have second precision, so a fractional second must be
    refused rather than truncated: truncation could make two actually
    overlapping windows look merely touching and let both confirm.
    """
    if not isinstance(moment, datetime):
        raise ValidationError(f"{field} must be a datetime", code="bad_time")
    # stored_moment refuses naive and offset-less instants, a broken
    # tzinfo (raising, non-timedelta or a full day's offset) and
    # fractional seconds, all typed bad_time; checking tzinfo alone
    # would let a broken tzinfo crash raw in format_instant.
    return format_instant(stored_moment(moment, field=field))


def checked_window(starts_at: datetime, ends_at: datetime) -> tuple[str, str]:
    """Validate an aware, forward window and return its stored text form."""
    starts_text = checked_instant(starts_at, field="starts_at")
    ends_text = checked_instant(ends_at, field="ends_at")
    require_window(starts_at, ends_at, field="reservation window")
    return starts_text, ends_text


def customer_row(store: Store, customer_code: str) -> dict[str, Any]:
    """The customer a selection is for, or NotFoundError naming the code."""
    row = store.fetch_one(
        "SELECT id, code, name, blocked FROM customers WHERE code = ?",
        (customer_code,),
    )
    if row is None:
        raise NotFoundError(f"customer {customer_code!r} does not exist")
    return row


def asset_row(store: Store, asset_code: str) -> dict[str, Any]:
    row = store.fetch_one(
        "SELECT id, code, name, status, daily_rate_cents, deposit_cents, "
        "hourly_rate_cents, half_day_rate_cents, minimum_hours "
        "FROM assets WHERE code = ?",
        (asset_code,),
    )
    if row is None:
        raise NotFoundError(f"asset {asset_code!r} does not exist")
    return row


def _kit_asset_rows(store: Store, kit_code: str) -> list[dict[str, Any]]:
    kit = store.fetch_one("SELECT id, code FROM kits WHERE code = ?", (kit_code,))
    if kit is None:
        raise NotFoundError(f"kit {kit_code!r} does not exist")
    rows = store.fetch_all(
        "SELECT a.id, a.code, a.name, a.status, a.daily_rate_cents, a.deposit_cents, "
        "a.hourly_rate_cents, a.half_day_rate_cents, a.minimum_hours "
        "FROM kit_items AS ki JOIN assets AS a ON a.id = ki.asset_id "
        "WHERE ki.kit_id = ? ORDER BY a.code",
        (kit["id"],),
    )
    if not rows:
        raise ValidationError(f"kit {kit_code!r} contains no assets", code="empty_kit")
    return rows


def expand_selection(
    store: Store,
    asset_codes: Sequence[str],
    kit_codes: Sequence[str],
) -> list[dict[str, Any]]:
    """Expand named assets and kits to asset rows, sorted by code.

    Codes are assumed already validated by the caller, as is the
    at-least-one-asset-or-kit rule, so error precedence stays with the
    entry point. Duplicates and retired or lost assets are refused as
    described in the module docstring.
    """
    # One selection names at most this many assets and kits, and expands
    # to at most this many assets: the same cap drafting enforces, so a
    # quote cannot be turned into an unbounded scan either.
    if len(asset_codes) + len(kit_codes) > 1000:
        raise ValidationError(
            "a selection names at most 1000 assets and kits",
            code="selection_too_large",
        )
    selected: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add_asset(asset: dict[str, Any]) -> None:
        if len(selected) >= 1000:
            raise ValidationError(
                "a selection expands to at most 1000 assets",
                code="selection_too_large",
            )
        code = str(asset["code"])
        if code in seen:
            raise ValidationError(
                f"asset {code!r} is selected more than once",
                code="duplicate_asset",
            )
        seen.add(code)
        if asset["status"] in ("retired", "lost"):
            raise StateError(
                f"asset {code!r} is {asset['status']} and cannot be booked",
                code="asset_unavailable",
            )
        selected.append(asset)

    for code in asset_codes:
        add_asset(asset_row(store, code))
    for code in kit_codes:
        for asset in _kit_asset_rows(store, code):
            add_asset(asset)
    selected.sort(key=lambda asset: str(asset["code"]))
    return selected
