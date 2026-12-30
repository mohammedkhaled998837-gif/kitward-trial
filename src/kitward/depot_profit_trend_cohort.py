"""Depot profit trend cohort loading: monthly aggregates per depot.

The loading layer behind :mod:`kitward.depot_profit_trend`: charges split
evenly across their rental's lines by the house rule, maintenance on the
asset's current home depot, write-offs unattributed only.
"""

from __future__ import annotations

from typing import Any

from kitward.scoped_trend_support import cohort_blank_fn
from kitward.store import Store

KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
UNATTRIBUTED = "unattributed"
SUM_KEYS = (
    "gross_revenue_cents", "credits_cents", "net_revenue_cents",
    "maintenance_cents", "committed_maintenance_cents", "gross_profit_cents",
    "writeoff_cents", "operating_profit_cents",
)  # fmt: skip
COUNT_KEYS = (
    "maintenance_order_count", "committed_maintenance_order_count", "writeoff_count",
)  # fmt: skip


def split(amount_cents: int, line_count: int) -> tuple[int, int]:
    share = abs(amount_cents) // line_count * (-1 if amount_cents < 0 else 1)
    return share, amount_cents - share * line_count


blank = cohort_blank_fn(
    ("zero", (*SUM_KEYS, *COUNT_KEYS, *(f"{kind}_cents" for kind in KINDS))),
    ("set", "charge_ids rental_ids"),
)


def allocations(
    store: Store, start_text: str, end_text: str
) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, dict[str, Any]]]:
    """Per-depot/fleet monthly aggregates; charges split by the house rule,
    maintenance on the current home depot, write-offs unattributed only.
    Counts are distinct ids allocated that month (zero shares touched)."""
    charges = store.fetch_all(
        "SELECT c.id AS charge_id, c.rental_id, rt.reservation_id, c.kind, "
        "c.amount_cents, c.created_at FROM charges c "
        "JOIN rentals rt ON rt.id = c.rental_id "
        "WHERE c.created_at >= ? AND c.created_at < ? ORDER BY c.created_at, c.id",
        (start_text, end_text),
    )
    lines_by_reservation: dict[int, list[str]] = {}
    if charges:
        for row in store.fetch_all(
            "SELECT rl.reservation_id, d.code AS depot_code FROM reservation_lines rl "
            "JOIN (SELECT DISTINCT rt.reservation_id FROM charges c "
            "JOIN rentals rt ON rt.id = c.rental_id "
            "WHERE c.created_at >= ? AND c.created_at < ?) wc "
            "ON wc.reservation_id = rl.reservation_id "
            "JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id "
            "ORDER BY d.code, a.code",
            (start_text, end_text),
        ):
            lines_by_reservation.setdefault(int(row["reservation_id"]), []).append(
                str(row["depot_code"])
            )
    monthly: dict[tuple[str, str], dict[str, Any]] = {}
    fleet: dict[str, dict[str, Any]] = {}

    def pair(code: str, month: str) -> tuple[dict[str, Any], dict[str, Any]]:
        return monthly.setdefault((code, month), blank()), fleet.setdefault(month, blank())

    def add_charge(bucket: dict[str, Any], kind: str, cents: int, cid: int, rid: int) -> None:
        bucket["gross_revenue_cents" if cents > 0 else "credits_cents"] += abs(cents)
        bucket["net_revenue_cents"] += cents
        bucket[f"{kind}_cents"] += cents
        bucket["charge_ids"].add(cid)
        bucket["rental_ids"].add(rid)

    for charge in charges:
        cid, rid = int(charge["charge_id"]), int(charge["rental_id"])
        amount, kind = int(charge["amount_cents"]), str(charge["kind"])
        month = str(charge["created_at"])[:7]
        add_charge(fleet.setdefault(month, blank()), kind, amount, cid, rid)
        lines = lines_by_reservation.get(int(charge["reservation_id"]), [])
        if lines:
            share, remainder = split(amount, len(lines))
            shares = [(c, share + (remainder if i == 0 else 0)) for i, c in enumerate(lines)]
        else:
            shares = [(UNATTRIBUTED, amount)]
        for depot_code, cents in shares:
            add_charge(monthly.setdefault((depot_code, month), blank()), kind, cents, cid, rid)

    for row in store.fetch_all(
        "SELECT d.code AS depot_code, substr(m.starts_at, 1, 7) AS month, m.status, "
        "COUNT(*) AS order_count, COALESCE(SUM(m.cost_cents), 0) AS cost_cents "
        "FROM maintenance_orders m JOIN assets a ON a.id = m.asset_id "
        "JOIN depots d ON d.id = a.depot_id "
        "WHERE m.status IN ('done', 'scheduled', 'in_progress') "
        "AND m.starts_at >= ? AND m.starts_at < ? GROUP BY d.code, month, m.status",
        (start_text, end_text),
    ):
        done = str(row["status"]) == "done"
        cost_key = "maintenance_cents" if done else "committed_maintenance_cents"
        count_key = "maintenance_order_count" if done else "committed_maintenance_order_count"
        for bucket in pair(str(row["depot_code"]), str(row["month"])):
            bucket[cost_key] += int(row["cost_cents"])
            bucket[count_key] += int(row["order_count"])

    for row in store.fetch_all(
        "SELECT substr(created_at, 1, 7) AS month, COUNT(*) AS writeoff_count, "
        "COALESCE(SUM(amount_cents), 0) AS total_cents FROM payments "
        "WHERE kind = 'writeoff' AND created_at >= ? AND created_at < ? GROUP BY month",
        (start_text, end_text),
    ):
        for bucket in pair(UNATTRIBUTED, str(row["month"])):
            bucket["writeoff_cents"] += int(row["total_cents"])
            bucket["writeoff_count"] += int(row["writeoff_count"])

    for bucket in [*monthly.values(), *fleet.values()]:
        bucket["gross_profit_cents"] = bucket["net_revenue_cents"] - bucket["maintenance_cents"]
        bucket["operating_profit_cents"] = bucket["gross_profit_cents"] - bucket["writeoff_cents"]
    return monthly, fleet
