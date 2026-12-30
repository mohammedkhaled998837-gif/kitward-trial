"""Evidence loading for the asset condition report.

One set-based pass per register: every asset with its depot and
category codes, inspections, claims and returned rental lines grouped
by asset id, and photo records grouped by asset code. Unreadable
photo markers registered at or before the evaluation instant are
counted here, beside the loading that sees them; they satisfy
nothing and are never guessed at.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kitward import asset_photos
from kitward.asset_report_support import grouped_by_asset as grouped
from kitward.asset_report_support import scoped_assets as _scoped_assets
from kitward.store import Store
from kitward.timeparse import parse_instant


@dataclass(frozen=True)
class CohortData:
    """Everything the condition report scores, loaded in one pass."""

    assets: list[dict[str, Any]]
    inspections: dict[int, list[dict[str, Any]]]
    claims: dict[int, list[dict[str, Any]]]
    returned: dict[int, list[dict[str, Any]]]
    photos_by_code: dict[str, list[dict[str, Any]]]
    unreadable: int


def load(store: Store, moment: datetime) -> CohortData:
    """Load the asset register and its condition evidence."""
    assets = _scoped_assets(
        store,
        "a.id, a.code, a.status, a.replacement_cents, "
        "a.created_at, d.code AS depot_code, c.code AS category_code",
    )

    inspections = grouped(
        store.fetch_all(
            "SELECT asset_id, result, damage_cents, created_at FROM inspections "
            "ORDER BY asset_id, created_at, id"
        )
    )
    claims = grouped(
        store.fetch_all(
            "SELECT asset_id, status, claimed_cents, assessed_cents, created_at "
            "FROM claims ORDER BY asset_id, created_at, id"
        )
    )
    returned = grouped(
        store.fetch_all(
            "SELECT rl.asset_id AS asset_id, r.id AS rental_id, r.returned_at "
            "FROM rentals r JOIN reservation_lines rl "
            "ON rl.reservation_id = r.reservation_id "
            "WHERE r.status = 'returned' AND r.returned_at IS NOT NULL "
            "ORDER BY rl.asset_id, r.returned_at, r.id"
        )
    )
    photos_by_code: dict[str, list[dict[str, Any]]] = {}
    unreadable = 0
    for photo in asset_photos.list_photos(store):
        photos_by_code.setdefault(str(photo["asset_code"]), []).append(photo)
        if not photo["readable"] and parse_instant(str(photo["registered_at"])) <= moment:
            unreadable += 1
    return CohortData(
        assets=assets,
        inspections=inspections,
        claims=claims,
        returned=returned,
        photos_by_code=photos_by_code,
        unreadable=unreadable,
    )
