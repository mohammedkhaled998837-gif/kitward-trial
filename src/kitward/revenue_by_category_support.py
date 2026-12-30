"""Support layer for :mod:`kitward.revenue_by_category`.

Window-boundary checks, exact share presentation, the bucket
accumulator, UTC month clipping and the house charge split live
here; the report module keeps cohort loading and assembly. See that
module's docstring for the split rule and counting rules these
helpers serve.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.errors import ValidationError
from kitward.trend_support import guarded_moment as moment  # noqa: F401  (re-exported)
from kitward.trend_support import percent as percent
from kitward.trend_support import split_share as split  # noqa: F401

Instant = datetime | str

CHARGE_KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
UNATTRIBUTED = "unattributed"
# Fifty years of monthly buckets is far beyond any real reporting
# window; the cap keeps a forged or mistyped window from building an
# unbounded month list.
MAX_MONTHS = 600


class Bucket:
    """Exact accumulator for one slice of the window's charges."""

    __slots__ = ("charge_ids", "credits_cents", "gross_cents", "rental_ids", "total_cents")

    def __init__(self) -> None:
        self.total_cents = 0
        self.gross_cents = 0
        self.credits_cents = 0
        self.charge_ids: set[int] = set()
        self.rental_ids: set[int] = set()

    def add(self, amount_cents: int, charge_id: int, rental_id: int) -> None:
        self.total_cents += amount_cents
        if amount_cents > 0:
            self.gross_cents += amount_cents
        elif amount_cents < 0:
            self.credits_cents -= amount_cents
        self.charge_ids.add(charge_id)
        self.rental_ids.add(rental_id)

    def figures(self, window_total: int) -> dict[str, Any]:
        return {
            "total_cents": self.total_cents,
            "gross_cents": self.gross_cents,
            "credits_cents": self.credits_cents,
            "charge_count": len(self.charge_ids),
            "rental_count": len(self.rental_ids),
            "share_percent": percent(self.total_cents, window_total),
        }


def months(start: datetime, end: datetime) -> list[tuple[str, datetime, datetime]]:
    """UTC months intersecting ``[start, end)``, bounds clipped to it."""
    result: list[tuple[str, datetime, datetime]] = []
    cursor = start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    while cursor < end:
        if cursor.month == 12:
            following = cursor.replace(year=cursor.year + 1, month=1)
        else:
            following = cursor.replace(month=cursor.month + 1)
        result.append(
            (f"{cursor.year:04d}-{cursor.month:02d}", max(cursor, start), min(following, end))
        )
        if len(result) > MAX_MONTHS:
            raise ValidationError(f"window spans more than {MAX_MONTHS} months", code="bad_window")
        cursor = following
    return result
