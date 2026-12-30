"""Asset utilization trend cohort: register and booked-time loading.

The categories in scope, their current fleet, and the window's
confirmed/fulfilled reservation lines clipped to the window and
merged per asset, following the booked-time and denominator rules
documented in ``asset_utilization_trend``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kitward.asset_utilization_trend_support import RENTABLE
from kitward.errors import NotFoundError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_code


@dataclass(frozen=True)
class CohortData:
    """Categories in scope with their fleet and merged booked time."""

    categories: list[dict[str, Any]]
    assets: list[dict[str, Any]]
    rentable: list[dict[str, Any]]
    merged: dict[int, list[list[datetime]]]
    raw_lines: dict[int, list[tuple[datetime, datetime]]]


def booked_seconds(
    merged: dict[int, list[list[datetime]]], asset_id: int, start: datetime, end: datetime
) -> int:
    """Merged booked seconds for one asset inside a half-open span."""
    total = 0
    for stretch_start, stretch_end in merged.get(asset_id, []):
        overlap_start = max(stretch_start, start)
        overlap_end = min(stretch_end, end)
        if overlap_end > overlap_start:
            total += int((overlap_end - overlap_start).total_seconds())
    return total


def load(
    store: Store,
    category_code: str | None,
    window_start: datetime,
    window_end: datetime,
) -> CohortData:
    """Load the category cohort and merge the window's booked time."""
    categories = store.fetch_all("SELECT id, code, name FROM categories ORDER BY code")
    if category_code is not None:
        wanted = require_code(category_code, field="category_code")
        categories = [row for row in categories if row["code"] == wanted]
        if not categories:
            raise NotFoundError(f"no category with code {wanted!r}", code="category_not_found")
    category_ids = {int(row["id"]) for row in categories}

    asset_rows = store.fetch_all(
        """
        SELECT a.id AS asset_id, a.code AS asset_code, a.name AS asset_name,
               a.category_id AS category_id, a.status AS status,
               d.code AS depot_code
        FROM assets a
        JOIN depots d ON d.id = a.depot_id
        ORDER BY a.code
        """
    )
    assets = [dict(row) for row in asset_rows if int(row["category_id"]) in category_ids]
    rentable = [asset for asset in assets if asset["status"] in RENTABLE]
    rentable_ids = {int(asset["asset_id"]) for asset in rentable}

    # One set-based pass over the window; each line is clipped here and
    # merged per asset in Python, where the week boundaries are known.
    line_rows = store.fetch_all(
        """
        SELECT rl.asset_id AS asset_id,
               MAX(r.starts_at, ?) AS clipped_start,
               MIN(r.ends_at, ?) AS clipped_end
        FROM reservation_lines rl
        JOIN reservations r ON r.id = rl.reservation_id
        WHERE r.status IN ('confirmed', 'fulfilled')
          AND r.starts_at < ?
          AND r.ends_at > ?
        ORDER BY rl.asset_id, clipped_start, clipped_end
        """,
        (
            format_instant(window_start),
            format_instant(window_end),
            format_instant(window_end),
            format_instant(window_start),
        ),
    )
    # asset_id -> merged [start, end] stretches, plus raw line windows.
    merged: dict[int, list[list[datetime]]] = {}
    raw_lines: dict[int, list[tuple[datetime, datetime]]] = {}
    for row in line_rows:
        asset_id = int(row["asset_id"])
        if asset_id not in rentable_ids:
            continue
        start = parse_instant(str(row["clipped_start"]))
        end = parse_instant(str(row["clipped_end"]))
        raw_lines.setdefault(asset_id, []).append((start, end))
        stretches = merged.setdefault(asset_id, [])
        if stretches and start <= stretches[-1][1]:
            stretches[-1][1] = max(stretches[-1][1], end)
        else:
            stretches.append([start, end])
    return CohortData(
        categories=categories,
        assets=assets,
        rentable=rentable,
        merged=merged,
        raw_lines=raw_lines,
    )
