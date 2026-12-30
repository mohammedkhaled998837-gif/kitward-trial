"""Cohort loading for the kit damage trend report.

Rental lines grouped per rental in house split order, the kits a
rental touches (held line positions and the whole-kit flag), each
kit's collected share of a rental amount, and the per kit-month
damage tallies for returned rentals plus damage still open on
rentals out at the window end. Claims sit beside the charges,
never summed with them; distinct counts each rental touching any
kit once.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_damage_trend import _DAMAGE_SUMS
from kitward.scoped_trend_support import cohort_blank_fn, split_parts
from kitward.scoped_trend_support import grouped_rental_lines as rentals
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

SEVERE_NET_CENTS = 50000


blank_month = cohort_blank_fn(
    ("set", "customers"),
    ("zero", "max_net_cents"),
    ("list", "gross_shares"),
    ("zero", "returns whole whole_damaged damaged charges gross_cents credits_cents"),
    ("zero", "net_cents severe claims claimed_cents"),
)


RENTAL_LINES = (
    "SELECT rentals.id AS rental_id, reservations.customer_id AS customer_id, "  # noqa: S608
    "rentals.returned_at AS returned_at, lines.asset_id AS asset_id, "
    + _DAMAGE_SUMS
    + " FROM rentals "
    "JOIN reservations ON reservations.id = rentals.reservation_id "
    "JOIN reservation_lines AS lines ON lines.reservation_id = rentals.reservation_id "
    "JOIN assets ON assets.id = lines.asset_id "
    "JOIN depots ON depots.id = assets.depot_id "
)
RETURNED_QUERY = (
    RENTAL_LINES + "WHERE rentals.status = 'returned' "
    "AND rentals.returned_at >= ? AND rentals.returned_at < ? "
    "ORDER BY rentals.id, depots.code, assets.code"
)
OUT_QUERY = (
    RENTAL_LINES + "WHERE rentals.status = 'out' AND rentals.checked_out_at < ? "
    "ORDER BY rentals.id, depots.code, assets.code"
)
CLAIMS_QUERY = (
    "SELECT claims.rental_id AS rental_id, claims.asset_id AS asset_id, "
    "claims.claimed_cents AS claimed_cents FROM claims "
    "JOIN rentals ON rentals.id = claims.rental_id "
    "WHERE rentals.status = 'returned' "
    "AND rentals.returned_at >= ? AND rentals.returned_at < ?"
)


def held(
    lines: list[dict[str, Any]],
    components: dict[int, list[dict[str, Any]]],
    kits_of_asset: dict[int, list[int]],
) -> dict[int, tuple[list[int], bool]]:
    """Per touched kit: held line positions and whole-kit flag."""
    asset_ids = [int(row["asset_id"]) for row in lines]
    touched = {kit_id for asset_id in asset_ids for kit_id in kits_of_asset.get(asset_id, [])}
    result: dict[int, tuple[list[int], bool]] = {}
    for kit_id in touched:
        members = {int(m["asset_id"]) for m in components[kit_id]}
        positions = [index for index, asset_id in enumerate(asset_ids) if asset_id in members]
        result[kit_id] = (positions, bool(members) and members <= set(asset_ids))
    return result


def share(amount: int, lines: int, positions: list[int]) -> int:
    """One kit's collected share of a rental amount, house split."""
    parts = split_parts(amount, range(lines))
    return sum(part for index, (part, _line) in enumerate(parts) if index in positions)


def cohort(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
    components: dict[int, list[dict[str, Any]]],
    kits_of_asset: dict[int, list[int]],
) -> tuple[dict[int, list[dict[str, Any]]], list[int], list[int]]:
    """Returned-rental damage figures per kit-month, plus distinct."""
    count = len(month_index)
    tallies: dict[int, list[dict[str, Any]]] = {
        kit_id: [blank_month() for _ in range(count)] for kit_id in components
    }
    distinct = [0] * count
    distinct_damaged = [0] * count
    window = (format_instant(starts), format_instant(ends))
    grouped = rentals(store, RETURNED_QUERY, window)
    positions: dict[int, int] = {}
    for rental_id, lines in grouped.items():
        touched = held(lines, components, kits_of_asset)
        if not touched:
            continue
        first = lines[0]
        returned = parse_instant(str(first["returned_at"]))
        position = month_index[(returned.year, returned.month)]
        positions[rental_id] = position
        gross = int(first["gross_cents"])
        credits = int(first["credits_cents"])
        distinct[position] += 1
        distinct_damaged[position] += 1 if gross > 0 else 0
        for kit_id, (held_positions, whole) in touched.items():
            month = tallies[kit_id][position]
            month["returns"] += 1
            month["whole"] += 1 if whole else 0
            month["customers"].add(int(first["customer_id"]))
            month["charges"] += int(first["charges"])
            gross_share = share(gross, len(lines), held_positions)
            credit_share = share(credits, len(lines), held_positions)
            month["gross_cents"] += gross_share
            month["credits_cents"] += credit_share
            month["net_cents"] += gross_share + credit_share
            if gross > 0:
                month["damaged"] += 1
                month["whole_damaged"] += 1 if whole else 0
                month["gross_shares"].append(gross_share)
                month["max_net_cents"] = max(
                    int(month["max_net_cents"]), gross_share + credit_share
                )
                if gross_share + credit_share >= SEVERE_NET_CENTS:
                    month["severe"] += 1
    for row in store.fetch_all(CLAIMS_QUERY, window):
        rental_id = int(row["rental_id"])
        if rental_id not in positions:
            continue
        for kit_id in kits_of_asset.get(int(row["asset_id"]), []):
            month = tallies[kit_id][positions[rental_id]]
            month["claims"] += 1
            month["claimed_cents"] += int(row["claimed_cents"])
    return tallies, distinct, distinct_damaged


def open_damage(
    store: Store,
    ends: datetime,
    components: dict[int, list[dict[str, Any]]],
    kits_of_asset: dict[int, list[int]],
) -> tuple[dict[int, dict[str, int]], int]:
    """Damage charged on rentals still out at the window end, per kit."""
    per_kit: dict[int, dict[str, int]] = {
        kit_id: {"open_damaged": 0, "open_net_cents": 0} for kit_id in components
    }
    distinct = 0
    grouped = rentals(store, OUT_QUERY, (format_instant(ends),))
    for lines in grouped.values():
        first = lines[0]
        gross = int(first["gross_cents"])
        if gross <= 0:
            continue
        touched = held(lines, components, kits_of_asset)
        if not touched:
            continue
        distinct += 1
        net = gross + int(first["credits_cents"])
        for kit_id, (held_positions, _whole) in touched.items():
            entry = per_kit[kit_id]
            entry["open_damaged"] += 1
            entry["open_net_cents"] += share(net, len(lines), held_positions)
    return per_kit, distinct
