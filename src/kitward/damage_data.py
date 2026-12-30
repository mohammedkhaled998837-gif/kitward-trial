"""Damage report data loading: asset scope and charge attribution.

A damage charge splits evenly across the rental's lines -- truncating
division, sign-carrying remainder to the first line by depot then
asset code, as the revenue breakdown splits -- attributed to each
asset's current category and home depot. A rental with no lines is
unattributed for asset views but counts for customer, month and
totals; under a filter such charges are excluded and reported as
``excluded_unattributed_net_cents`` by the caller.
:mod:`kitward.damage_analytics` owns the report rollups; this module
owns loading the scoped assets and the attributed charge shares.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_report_support import scoped_assets as _scoped_assets
from kitward.errors import NotFoundError
from kitward.store import Store
from kitward.validation import require_code


def _scope(
    store: Store, depot_code: str | None, category_code: str | None
) -> tuple[list[dict[str, Any]], set[int]]:
    """Assets in scope; unknown filter codes are typed not-found."""
    if depot_code is not None:
        depot_code = require_code(depot_code, field="depot_code")
        if store.fetch_one("SELECT id FROM depots WHERE code = ?", (depot_code,)) is None:
            raise NotFoundError(f"depot {depot_code!r} does not exist", code="depot_not_found")
    if category_code is not None:
        category_code = require_code(category_code, field="category_code")
        if store.fetch_one("SELECT id FROM categories WHERE code = ?", (category_code,)) is None:
            raise NotFoundError(
                f"category {category_code!r} does not exist", code="category_not_found"
            )
    assets = _scoped_assets(
        store,
        "a.id, a.code, a.status, d.code AS depot_code, c.code AS category_code",
        depot_code,
        category_code,
    )
    return assets, {int(asset["id"]) for asset in assets}


def _charge_shares(
    store: Store, start_text: str, end_text: str, scope: set[int], filtered: bool
) -> tuple[list[dict[str, Any]], int]:
    """Damage-charge shares attributed to assets, customers and months.

    Also returns the net of unattributed charges excluded by a filter.
    """
    charges = store.fetch_all(
        "SELECT ch.rental_id, ch.amount_cents, ch.created_at, cu.code AS customer_code "
        "FROM charges ch JOIN rentals rt ON rt.id = ch.rental_id "
        "JOIN reservations r ON r.id = rt.reservation_id "
        "JOIN customers cu ON cu.id = r.customer_id "
        "WHERE ch.kind = 'damage' AND ch.created_at >= ? AND ch.created_at < ? ORDER BY ch.id",
        (start_text, end_text),
    )
    if not charges:
        return [], 0
    lines = store.fetch_all(
        "SELECT rt.id AS rental_id, rl.asset_id FROM reservation_lines rl "
        "JOIN rentals rt ON rt.reservation_id = rl.reservation_id "
        "JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id "
        "WHERE rt.id IN (SELECT rental_id FROM charges WHERE kind = 'damage' "
        "AND created_at >= ? AND created_at < ?) ORDER BY rt.id, d.code, a.code",
        (start_text, end_text),
    )
    lines_by_rental: dict[int, list[int]] = {}
    for line in lines:
        lines_by_rental.setdefault(int(line["rental_id"]), []).append(int(line["asset_id"]))
    shares: list[dict[str, Any]] = []
    excluded_unattributed_net = 0
    for charge in charges:
        amount = int(charge["amount_cents"])
        asset_ids = lines_by_rental.get(int(charge["rental_id"]), [])
        base = dict(
            rental_id=int(charge["rental_id"]),
            customer_code=charge["customer_code"],
            month=str(charge["created_at"])[:7],
        )
        if not asset_ids:
            if filtered:
                excluded_unattributed_net += amount
            else:
                shares.append({**base, "asset_id": None, "amount_cents": amount})
            continue
        each = abs(amount) // len(asset_ids)
        each = -each if amount < 0 else each
        remainder = amount - each * len(asset_ids)
        for index, asset_id in enumerate(asset_ids):
            if filtered and asset_id not in scope:
                continue
            share = each + (remainder if index == 0 else 0)
            shares.append({**base, "asset_id": asset_id, "amount_cents": share})
    return shares, excluded_unattributed_net
