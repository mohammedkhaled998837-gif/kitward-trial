"""Window blockers for kit bundle pricing previews.

Completeness is judged over the whole hire window, not one instant:
this module finds, per component asset, the first thing holding it
during the window in the priority order rental still out, overlapping
confirmed/fulfilled booking, scheduled/in-progress maintenance order,
planned/in-transit transfer. Overlap is half-open, so a booking
ending exactly when the window starts does not block it, and drafts
hold nothing. An overdue rental holds its assets past its due
instant, so no return is assumed for a rental still out. The preview
assembly itself lives in :mod:`kitward.kit_pricing`; register status
is judged there, ahead of every blocker found here. Nothing here
writes.
"""

from __future__ import annotations

from typing import Any

from kitward.kit_availability import first_blockers
from kitward.store import Store


def blockers(
    store: Store, asset_ids: list[int], starts_text: str, ends_text: str
) -> dict[int, dict[str, Any]]:
    """First window blocker per asset, in priority order, set-based."""
    return first_blockers(
        store,
        asset_ids,
        rental=("<", ends_text),
        start_op="<",
        start_bound=ends_text,
        end_bound=starts_text,
    )
