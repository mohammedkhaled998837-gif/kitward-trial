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

from kitward import pricing
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.ledger_rows import require_storable_cents
from kitward.markers import stored_moment
from kitward.store import Store, coded_row
from kitward.timeparse import format_instant, require_window
from kitward.trend_support import checked_asset_codes
from kitward.validation import require_code

# Statuses that hold an asset against other bookings. Drafts hold nothing,
# and cancelled or expired reservations have released whatever they held.
BLOCKING_RESERVATION_STATUSES = ("confirmed", "fulfilled")
BLOCKING_MAINTENANCE_STATUSES = ("scheduled", "in_progress")
BLOCKING_TRANSFER_STATUSES = ("planned", "in_transit")

# Asset statuses that can never be promised to a customer.
UNBOOKABLE_ASSET_STATUSES = ("maintenance", "retired", "lost")


# SQL fragment: asset ``a`` has no blocking overlap with the window.
# The window bounds are bound parameters, ends before starts in each
# overlap test; blocking_overlap_params supplies them in order.
# Availability search and waitlist promotion must refuse exactly the
# same overlaps, so the fragment lives here once.
NO_BLOCKING_OVERLAP_CLAUSE = (
    "AND NOT EXISTS ("
    "  SELECT 1 FROM reservation_lines AS rl "
    "  JOIN reservations AS r ON r.id = rl.reservation_id "
    "  WHERE rl.asset_id = a.id AND r.status IN (?, ?) "
    "  AND r.starts_at < ? AND ? < r.ends_at"
    ") AND NOT EXISTS ("
    "  SELECT 1 FROM maintenance_orders AS m "
    "  WHERE m.asset_id = a.id AND m.status IN (?, ?) "
    "  AND m.starts_at < ? AND ? < m.ends_at"
    ") AND NOT EXISTS ("
    "  SELECT 1 FROM transfers AS t "
    "  WHERE t.asset_id = a.id AND t.status IN (?, ?) "
    "  AND t.starts_at < ? AND ? < t.ends_at"
    ")"
)


def blocking_overlap_params(starts_text: str, ends_text: str) -> tuple[str, ...]:
    """Bind parameters for ``NO_BLOCKING_OVERLAP_CLAUSE``, in order."""
    return (
        *BLOCKING_RESERVATION_STATUSES,
        ends_text,
        starts_text,
        *BLOCKING_MAINTENANCE_STATUSES,
        ends_text,
        starts_text,
        *BLOCKING_TRANSFER_STATUSES,
        ends_text,
        starts_text,
    )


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
    return coded_row(
        store,
        "customers",
        customer_code,
        field="customer_code",
        noun="customer",
        columns="id, code, name, blocked",
        clean=False,
        exists_message=True,
    )


def asset_row(store: Store, asset_code: str) -> dict[str, Any]:
    return coded_row(
        store,
        "assets",
        asset_code,
        field="asset_code",
        noun="asset",
        columns="id, code, name, status, daily_rate_cents, deposit_cents, "
        "hourly_rate_cents, half_day_rate_cents, minimum_hours",
        clean=False,
        exists_message=True,
    )


def kit_component_rows(store: Store, kit_code: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The kit a read is for and its component rows in code order.

    Kit completeness and kit bundle pricing judge the same components,
    so both read them here: an unknown kit is ``kit_not_found`` naming
    the code, and an empty kit yields no rows for the caller to judge.
    """
    kit = store.fetch_one("SELECT id, code, name FROM kits WHERE code = ?", (kit_code,))
    if kit is None:
        raise NotFoundError(f"no kit with code {kit_code!r}", code="kit_not_found")
    rows = store.fetch_all(
        "SELECT a.id, a.code, a.name, a.status, a.daily_rate_cents, a.deposit_cents, "
        "c.code AS category_code, d.code AS depot_code "
        "FROM kit_items AS ki "
        "JOIN assets AS a ON a.id = ki.asset_id "
        "JOIN categories AS c ON c.id = a.category_id "
        "JOIN depots AS d ON d.id = a.depot_id "
        "WHERE ki.kit_id = ? ORDER BY a.code",
        (kit["id"],),
    )
    return kit, rows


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


def preview_inputs(
    customer_code: str,
    asset_codes: Sequence[str],
    starts_at: datetime,
    ends_at: datetime,
) -> tuple[str, str, str, list[str]]:
    """The checked head of a price preview, in refusal order.

    What each preview validates before this and reads after it stays
    its own, so error precedence is exactly what it was.
    """
    checked_customer = require_code(customer_code, field="customer_code")
    starts_text, ends_text = checked_window(starts_at, ends_at)
    wanted = checked_asset_codes(asset_codes)
    return checked_customer, starts_text, ends_text, wanted


def preview_standard(
    store: Store,
    wanted: Sequence[str],
    starts_at: datetime,
    ends_at: datetime,
    *,
    max_days: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], int]:
    """The expanded selection and its standard quote for a preview.

    A preview that caps its billable days passes ``max_days``; the
    refusal words are the ones those previews have always used.
    """
    selected = expand_selection(store, wanted, [])
    standard = pricing.quote_window(
        starts_at,
        ends_at,
        [int(asset["daily_rate_cents"]) for asset in selected],
        [int(asset["deposit_cents"]) for asset in selected],
    )
    days = standard["days"]
    if max_days is not None and days > max_days:
        raise ValidationError(
            f"a preview covers at most {max_days} billable days, got {days}",
            code="bad_window",
        )
    return selected, standard, days


def preview_result(
    *,
    checked_customer: str,
    customer: dict[str, Any],
    starts_text: str,
    ends_text: str,
    days: int,
    lines: list[dict[str, Any]],
    standard: dict[str, Any],
    adjusted_name: str,
    adjusted_cents: int,
    saving: bool,
    extra: dict[str, Any] | None = None,
    extra_before_lines: bool = False,
) -> dict[str, Any]:
    """The shared tail of a price preview: totals beside the standard.

    ``adjusted_name`` names the preview's own price in its rental and
    upfront keys; ``extra`` carries its own keys where it always put
    them. The deposit is never adjusted.
    """
    standard_rental = require_storable_cents(
        standard["rental_cents"], field="standard_rental_cents"
    )
    adjusted_rental = require_storable_cents(adjusted_cents, field=f"{adjusted_name}_rental_cents")
    deposit = standard["deposit_cents"]
    difference = standard_rental - adjusted_rental if saving else adjusted_rental - standard_rental
    result: dict[str, Any] = {
        "customer_code": checked_customer,
        "customer_blocked": bool(customer["blocked"]),
        "starts_at": starts_text,
        "ends_at": ends_text,
        "days": days,
    }
    if extra_before_lines and extra:
        result.update(extra)
    result["lines"] = lines
    if extra and not extra_before_lines:
        result.update(extra)
    result["standard_rental_cents"] = standard_rental
    result[f"{adjusted_name}_rental_cents"] = adjusted_rental
    result["saving_cents" if saving else "difference_cents"] = difference
    result["deposit_cents"] = deposit
    result["standard_upfront_cents"] = standard_rental + deposit
    result[f"{adjusted_name}_upfront_cents"] = adjusted_rental + deposit
    return result
