"""Boundary checks for the waitlist operations.

Split from :mod:`kitward.waitlist` at the checks seam: register row
loading with typed not-found, and the hand-checked choice, note and
instant validation the queue operations share. Nothing here writes;
the operations in :mod:`kitward.waitlist` own every transaction.
"""

from __future__ import annotations

from datetime import datetime

from kitward.selection import asset_row as asset_row
from kitward.selection import customer_row as customer_row
from kitward.validation import checked_choice as checked_choice
from kitward.validation import checked_optional_text as checked_optional_text
from kitward.validation import require_aware


def require_instant(value: datetime, field: str) -> datetime:
    return require_aware(
        value,
        field=field,
        aware_message=f"{field} must be an aware datetime",
        fractional_message=f"{field} must be a whole second",
    )
