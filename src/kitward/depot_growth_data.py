"""Depot growth loading: fleet, revenue, booked time and hires.

The set-based reads behind :mod:`kitward.depot_growth`, gathered
for the prior and current windows side by side (index 0 prior,
1 current): rentable fleet and replacement capital per depot,
charge revenue split evenly across each rental's reservation
lines with the sign-carrying remainder to the first line by depot
code then asset code, booked intervals clipped to each window,
and hires and customers counted at every depot a checked-out
rental touched. Charges on line-less rentals stay unattributed,
never guessed.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

RENTABLE = ("available", "maintenance")


class GrowthData:
    """Everything one growth report reads, per depot and period."""

    def __init__(
        self,
        depots: list[dict[str, Any]],
        stats: dict[int, dict[str, Any]],
        unattributed: dict[str, list[int]],
        fleet: dict[int, list[list[int]]],
        unrentable: dict[int, int],
        by_month: dict[str, list[int]],
        distinct_hires: list[set[int]],
        distinct_customers: list[set[int]],
    ) -> None:
        self.depots = depots
        self.stats = stats
        self.unattributed = unattributed
        self.fleet = fleet
        self.unrentable = unrentable
        self.by_month = by_month
        self.distinct_hires = distinct_hires
        self.distinct_customers = distinct_customers


def blank() -> dict[str, Any]:
    return {
        "gross": [0, 0],
        "credits": [0, 0],
        "booked_intervals": [[], []],  # (asset id, start, end) per period
        "hires": [set(), set()],
        "customers": [set(), set()],
    }


def load(store: Store, prior_start: datetime, start: datetime, end: datetime) -> GrowthData:
    """Fleet, revenue, booked time and hires for both windows."""
    bounds = [(prior_start, start), (start, end)]  # index 0 prior, 1 current

    depots = store.fetch_all("SELECT id, code, name, active FROM depots ORDER BY code")
    stats: dict[int, dict[str, Any]] = {int(row["id"]): blank() for row in depots}
    unattributed = {"gross": [0, 0], "credits": [0, 0]}

    assets = store.fetch_all(
        "SELECT id, code, depot_id, status, replacement_cents, created_at FROM assets"
    )
    asset_depot = {int(row["id"]): int(row["depot_id"]) for row in assets}
    fleet: dict[int, list[list[int]]] = {
        int(row["id"]): [[0, 0], [0, 0]] for row in depots
    }  # depot -> period -> [rentable count, replacement cents]
    unrentable = {int(row["id"]): 0 for row in depots}
    for row in assets:
        depot_id = int(row["depot_id"])
        if row["status"] not in RENTABLE:
            unrentable[depot_id] += 1
            continue
        registered = parse_instant(str(row["created_at"]))
        for period, (_lo, hi) in enumerate(bounds):
            if registered < hi:
                fleet[depot_id][period][0] += 1
                fleet[depot_id][period][1] += int(row["replacement_cents"])

    # Revenue: charges in either window, split across rental lines.
    charges = store.fetch_all(
        "SELECT rental_id, amount_cents, created_at FROM charges "
        "WHERE created_at >= ? AND created_at < ?",
        (format_instant(prior_start), format_instant(end)),
    )
    lines_by_rental: dict[int, list[tuple[str, str, int]]] = {}
    if charges:
        for row in store.fetch_all(
            "SELECT r.id AS rental_id, a.code AS asset_code, d.code AS depot_code, "
            "a.depot_id AS depot_id FROM rentals r "
            "JOIN reservation_lines rl ON rl.reservation_id = r.reservation_id "
            "JOIN assets a ON a.id = rl.asset_id "
            "JOIN depots d ON d.id = a.depot_id "
            "WHERE EXISTS (SELECT 1 FROM charges c WHERE c.rental_id = r.id "
            "AND c.created_at >= ? AND c.created_at < ?)",
            (format_instant(prior_start), format_instant(end)),
        ):
            lines_by_rental.setdefault(int(row["rental_id"]), []).append(
                (str(row["depot_code"]), str(row["asset_code"]), int(row["depot_id"]))
            )
        for lines in lines_by_rental.values():
            lines.sort()
    by_month: dict[str, list[int]] = {}
    month = prior_start.replace(day=1, hour=0, minute=0, second=0)
    while month < end:
        by_month[month.strftime("%Y-%m")] = [0, 0, 0]  # gross, credits, charges
        month = (month + timedelta(days=32)).replace(day=1)
    for row in charges:
        created = parse_instant(str(row["created_at"]))
        period = 0 if created < start else 1
        amount = int(row["amount_cents"])
        bucket = by_month[created.strftime("%Y-%m")]
        bucket[0 if amount > 0 else 1] += amount if amount > 0 else -amount
        bucket[2] += 1
        lines = lines_by_rental.get(int(row["rental_id"]), [])
        if not lines:
            key = "gross" if amount > 0 else "credits"
            unattributed[key][period] += amount if amount > 0 else -amount
            continue
        # Truncate toward zero; the sign-carrying remainder goes to
        # the first line, as in the revenue breakdown.
        share = abs(amount) // len(lines)
        if amount < 0:
            share = -share
        remainder = amount - share * len(lines)
        for index, (_depot_code, _asset_code, depot_id) in enumerate(lines):
            part = share + (remainder if index == 0 else 0)
            key = "gross" if part > 0 else "credits"
            stats[depot_id][key][period] += part if part > 0 else -part

    # Booked time: confirmed/fulfilled lines clipped per window.
    for row in store.fetch_all(
        "SELECT rl.asset_id AS asset_id, r.starts_at AS starts_at, "
        "r.ends_at AS ends_at FROM reservations r "
        "JOIN reservation_lines rl ON rl.reservation_id = r.id "
        "WHERE r.status IN ('confirmed', 'fulfilled') "
        "AND r.starts_at < ? AND r.ends_at > ?",
        (format_instant(end), format_instant(prior_start)),
    ):
        asset_id = int(row["asset_id"])
        home_depot = asset_depot.get(asset_id)
        if home_depot is None:
            continue
        line_start = parse_instant(str(row["starts_at"]))
        line_end = parse_instant(str(row["ends_at"]))
        for period, (lo, hi) in enumerate(bounds):
            clipped = (max(line_start, lo), min(line_end, hi))
            if clipped[1] > clipped[0]:
                stats[home_depot]["booked_intervals"][period].append((asset_id, *clipped))

    # Hires and customers: rentals checked out in either window,
    # counted at every depot the rental touched.
    distinct_hires: list[set[int]] = [set(), set()]
    distinct_customers: list[set[int]] = [set(), set()]
    for row in store.fetch_all(
        "SELECT r.id AS rental_id, res.customer_id AS customer_id, "
        "r.checked_out_at AS checked_out_at, a.depot_id AS depot_id "
        "FROM rentals r JOIN reservations res ON res.id = r.reservation_id "
        "LEFT JOIN reservation_lines rl ON rl.reservation_id = r.reservation_id "
        "LEFT JOIN assets a ON a.id = rl.asset_id "
        "WHERE r.checked_out_at >= ? AND r.checked_out_at < ?",
        (format_instant(prior_start), format_instant(end)),
    ):
        period = 0 if parse_instant(str(row["checked_out_at"])) < start else 1
        distinct_hires[period].add(int(row["rental_id"]))
        distinct_customers[period].add(int(row["customer_id"]))
        if row["depot_id"] is not None:
            entry = stats[int(row["depot_id"])]
            entry["hires"][period].add(int(row["rental_id"]))
            entry["customers"][period].add(int(row["customer_id"]))

    return GrowthData(
        depots,
        stats,
        unattributed,
        fleet,
        unrentable,
        by_month,
        distinct_hires,
        distinct_customers,
    )
