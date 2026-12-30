"""Cohort loading for :mod:`kitward.revenue_by_category`.

Register rows, the window's charges and their reservation lines are
loaded here and accumulated into the exact buckets every view reads;
the report module keeps window validation and row shaping. See that
module's docstring for the split rule and counting rules this
accumulation serves.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from kitward.revenue_by_category_support import CHARGE_KINDS, UNATTRIBUTED, Bucket, split
from kitward.store import Store


@dataclass(frozen=True)
class CohortData:
    """Register rows and accumulated buckets for one window."""

    categories: list[dict[str, Any]]
    depots: list[dict[str, Any]]
    totals: Bucket
    by_category: dict[str, Bucket]
    by_depot: dict[str, Bucket]
    by_month: dict[str, Bucket]
    by_kind: dict[str, Bucket]
    category_kind: dict[tuple[str, str], Bucket]
    category_depot: dict[tuple[str, str], Bucket]
    category_month: dict[tuple[str, str], Bucket]
    depot_kind: dict[tuple[str, str], Bucket]
    depot_month: dict[tuple[str, str], Bucket]
    month_kind: dict[tuple[str, str], Bucket]
    cells: dict[tuple[str, str, str], Bucket]


def load(store: Store, start_text: str, end_text: str, month_keys: list[str]) -> CohortData:
    """Load the window's charges and accumulate every bucket."""
    categories = store.fetch_all("SELECT code, name FROM categories ORDER BY code", ())
    depots = store.fetch_all("SELECT code, name, active FROM depots ORDER BY code", ())
    charges = store.fetch_all(
        """
        SELECT c.id AS charge_id, c.rental_id AS rental_id,
               rt.reservation_id AS reservation_id, c.kind AS kind,
               c.amount_cents AS amount_cents, c.created_at AS created_at
        FROM charges c
        JOIN rentals rt ON rt.id = c.rental_id
        WHERE c.created_at >= ? AND c.created_at < ?
        ORDER BY c.created_at, c.id
        """,
        (start_text, end_text),
    )
    lines_by_reservation: dict[int, list[tuple[str, str, str]]] = {}
    if charges:
        line_rows = store.fetch_all(
            """
            SELECT rl.reservation_id AS reservation_id,
                   a.code AS asset_code, cat.code AS category_code,
                   d.code AS depot_code
            FROM reservation_lines rl
            JOIN (
                SELECT DISTINCT rt.reservation_id AS reservation_id
                FROM charges c
                JOIN rentals rt ON rt.id = c.rental_id
                WHERE c.created_at >= ? AND c.created_at < ?
            ) wc ON wc.reservation_id = rl.reservation_id
            JOIN assets a ON a.id = rl.asset_id
            JOIN categories cat ON cat.id = a.category_id
            JOIN depots d ON d.id = a.depot_id
            ORDER BY d.code, a.code
            """,
            (start_text, end_text),
        )
        for row in line_rows:
            lines_by_reservation.setdefault(int(row["reservation_id"]), []).append(
                (row["asset_code"], row["category_code"], row["depot_code"])
            )

    category_codes = [row["code"] for row in categories]
    depot_codes = [row["code"] for row in depots]

    totals = Bucket()
    by_category: dict[str, Bucket] = {code: Bucket() for code in category_codes}
    by_depot: dict[str, Bucket] = {code: Bucket() for code in depot_codes}
    by_month: dict[str, Bucket] = {key: Bucket() for key in month_keys}
    by_kind: dict[str, Bucket] = {kind: Bucket() for kind in CHARGE_KINDS}
    category_kind: dict[tuple[str, str], Bucket] = {}
    category_depot: dict[tuple[str, str], Bucket] = {}
    category_month: dict[tuple[str, str], Bucket] = {}
    depot_kind: dict[tuple[str, str], Bucket] = {}
    depot_month: dict[tuple[str, str], Bucket] = {}
    month_kind: dict[tuple[str, str], Bucket] = {}
    cells: dict[tuple[str, str, str], Bucket] = {}

    def bucket(table: dict[Any, Bucket], key: Any) -> Bucket:
        found = table.get(key)
        if found is None:
            found = table[key] = Bucket()
        return found

    for charge in charges:
        charge_id = int(charge["charge_id"])
        rental_id = int(charge["rental_id"])
        amount = int(charge["amount_cents"])
        kind = charge["kind"]
        month = str(charge["created_at"])[:7]
        lines = lines_by_reservation.get(int(charge["reservation_id"]), [])
        if lines:
            share, remainder = split(amount, len(lines))
            allocations = [
                (category_code, depot_code, share + (remainder if index == 0 else 0))
                for index, (_, category_code, depot_code) in enumerate(lines)
            ]
        else:
            allocations = [(UNATTRIBUTED, UNATTRIBUTED, amount)]
        totals.add(amount, charge_id, rental_id)
        by_month[month].add(amount, charge_id, rental_id)
        by_kind[kind].add(amount, charge_id, rental_id)
        bucket(month_kind, (month, kind)).add(amount, charge_id, rental_id)
        for category_code, depot_code, cents in allocations:
            bucket(by_category, category_code).add(cents, charge_id, rental_id)
            bucket(by_depot, depot_code).add(cents, charge_id, rental_id)
            bucket(category_kind, (category_code, kind)).add(cents, charge_id, rental_id)
            bucket(category_depot, (category_code, depot_code)).add(cents, charge_id, rental_id)
            bucket(category_month, (category_code, month)).add(cents, charge_id, rental_id)
            bucket(depot_kind, (depot_code, kind)).add(cents, charge_id, rental_id)
            bucket(depot_month, (depot_code, month)).add(cents, charge_id, rental_id)
            bucket(cells, (category_code, depot_code, month)).add(cents, charge_id, rental_id)

    return CohortData(
        categories=categories,
        depots=depots,
        totals=totals,
        by_category=by_category,
        by_depot=by_depot,
        by_month=by_month,
        by_kind=by_kind,
        category_kind=category_kind,
        category_depot=category_depot,
        category_month=category_month,
        depot_kind=depot_kind,
        depot_month=depot_month,
        month_kind=month_kind,
        cells=cells,
    )
