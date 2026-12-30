"""Trend reading for the asset booking trend report."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.category_demand_trend_reading import bookings_trend as trend
from kitward.trend_support import growth_reasons as _growth_reasons
from kitward.trend_support import status_tail as _status_tail

__all__ = ["reasons", "trend"]


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside one asset's booking trend figures."""
    entry_direction = str(entry["direction"])
    if entry_direction == "no_bookings":
        flags = ["no_bookings"]
    else:
        flags = _growth_reasons(entry, "bookings_growing", "bookings_declining")
    lost = int(entry["cancelled"]) + int(entry["expired"])
    if int(entry["bookings"]) > 0 and lost * 4 >= int(entry["bookings"]):
        flags.append("high_cancellation")
    if int(entry["draft"]) > 0 and int(entry["firm_bookings"]) == 0:
        flags.append("drafts_only")
    return flags + _status_tail(entry)
