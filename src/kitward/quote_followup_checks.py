"""Boundary checks for the quote follow-up log.

Split from :mod:`kitward.quote_followup`, which records sent quotes
and answers follow-up questions. This module owns the caller-input
judgement those operations share: note/reason text that is refused
typed rather than defaulted, the quoted asset selection (existing,
quotable, no duplicates), the quoted window pair, an optional
customer filter that must name a registered customer, and the exact
half-up percentage presentation the conversion summary uses.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from kitward import markers, selection
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.store import Store
from kitward.validation import optional_text, require_code

MAX_QUOTE_ASSETS = 1000  # as the reservation selection cap


def checked_text(value: str, *, field: str) -> str:
    # optional_text alone would silently default None to ""; the note
    # has a real "" default and a lost reason must be stated, so a
    # non-text value is refused typed instead of defaulted.
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text", code="bad_text")
    return optional_text(value, field=field)


def checked_assets(store: Store, asset_codes: Sequence[str]) -> list[str]:
    """The quoted asset codes, sorted, each existing and quotable.

    Mirrors quote validation: bare string, empty selection, duplicates
    and retired/lost assets refused; maintenance assets may be quoted.
    """
    if isinstance(asset_codes, str) or not isinstance(asset_codes, Sequence):
        raise ValidationError("asset_codes must be a list of codes, not one code", code="bad_code")
    if len(asset_codes) > MAX_QUOTE_ASSETS:
        raise ValidationError(
            f"a quote names at most {MAX_QUOTE_ASSETS} assets", code="selection_too_large"
        )
    codes = [require_code(code, field="asset_code") for code in asset_codes]
    if not codes:
        raise ValidationError("a quote needs at least one asset", code="empty_selection")
    if len(set(codes)) != len(codes):
        raise ValidationError("an asset is quoted more than once", code="duplicate_asset")
    for code in codes:
        row = store.fetch_one("SELECT status FROM assets WHERE code = ?", (code,))
        if row is None:
            raise NotFoundError(f"asset {code!r} does not exist", code="asset_not_found")
        if row["status"] in ("retired", "lost"):
            raise StateError(
                f"asset {code!r} is {row['status']} and cannot be quoted",
                code="asset_unavailable",
            )
    return sorted(codes)


def checked_window(window: Sequence[datetime | str]) -> tuple[str, str]:
    if isinstance(window, (str, bytes)) or not isinstance(window, Sequence) or len(window) != 2:
        raise ValidationError("window must be a (starts_at, ends_at) pair", code="bad_window")
    starts = markers.stored_moment(window[0], field="starts_at")
    ends = markers.stored_moment(window[1], field="ends_at")
    return selection.checked_window(starts, ends)


def checked_customer(store: Store, customer_code: str | None) -> str | None:
    if customer_code is None:
        return None
    checked = require_code(customer_code, field="customer_code")
    selection.customer_row(store, checked)
    return checked


def percent(part: int, total: int) -> float | None:
    if total == 0:
        return None
    return float((Decimal(part * 100) / Decimal(total)).quantize(Decimal("0.01"), ROUND_HALF_UP))
