"""Depot revenue trend cohort loading: monthly shares per depot.

The loading layer behind :mod:`kitward.depot_revenue_trend`: charge
kinds and their core/friction/other grouping, the house split of a
charge across its rental's lines, and the per-depot and fleet monthly
aggregates the report assembly reads.
"""

from __future__ import annotations

from typing import Any

from kitward.scoped_trend_support import scoped_blank_month_fn
from kitward.store import Store

KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
UNATTRIBUTED = "unattributed"
GROUP = {
    **dict.fromkeys(("rental", "delivery"), "core_cents"),
    **dict.fromkeys(("late", "damage", "cleaning"), "friction_cents"),
    "other": "other_cents",
}
SUM_KEYS: tuple[str, ...] = ("gross_revenue_cents", "credits_cents", "net_cents")
SUM_KEYS += ("core_cents", "friction_cents", "other_cents")


def split(amount_cents: int, line_count: int) -> tuple[int, int]:
    """Per-line share and sign-carrying remainder, truncating to zero."""
    share = abs(amount_cents) // line_count * (-1 if amount_cents < 0 else 1)
    return share, amount_cents - share * line_count


blank_month = scoped_blank_month_fn(SUM_KEYS, ("charge_count", "rental_count"))


def allocations(
    store: Store, start_text: str, end_text: str
) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, dict[str, Any]]]:
    """Per-depot and fleet monthly aggregates.

    Two set-based queries, then the house split in memory (the remainder
    cent belongs to one named line). Counts are distinct ids allocated that
    month, a zero share still touched; fleet counts distinct overall.
    """
    charges = store.fetch_all(
        "SELECT c.id AS charge_id, c.rental_id AS rental_id, "
        "rt.reservation_id AS reservation_id, c.kind AS kind, "
        "c.amount_cents AS amount_cents, c.created_at AS created_at "
        "FROM charges c JOIN rentals rt ON rt.id = c.rental_id "
        "WHERE c.created_at >= ? AND c.created_at < ? ORDER BY c.created_at, c.id",
        (start_text, end_text),
    )
    lines_by_reservation: dict[int, list[str]] = {}
    if charges:
        for row in store.fetch_all(
            "SELECT rl.reservation_id AS reservation_id, d.code AS depot_code "
            "FROM reservation_lines rl JOIN ("
            "SELECT DISTINCT rt.reservation_id AS reservation_id FROM charges c "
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

    def blank() -> dict[str, Any]:
        return {
            **dict.fromkeys(SUM_KEYS, 0),
            **{f"{kind}_cents": 0 for kind in KINDS},
            "charge_ids": set(),
            "rental_ids": set(),
        }

    def add(bucket: dict[str, Any], kind: str, cents: int, charge_id: int, rental_id: int) -> None:
        if cents > 0:
            bucket["gross_revenue_cents"] += cents
        elif cents < 0:
            bucket["credits_cents"] += -cents
        bucket["net_cents"] += cents
        if GROUP[kind] != f"{kind}_cents":
            bucket[GROUP[kind]] += cents
        bucket[f"{kind}_cents"] += cents
        bucket["charge_ids"].add(charge_id)
        bucket["rental_ids"].add(rental_id)

    monthly: dict[tuple[str, str], dict[str, Any]] = {}
    fleet: dict[str, dict[str, Any]] = {}
    for charge in charges:
        charge_id, rental_id = int(charge["charge_id"]), int(charge["rental_id"])
        amount, kind = int(charge["amount_cents"]), str(charge["kind"])
        month = str(charge["created_at"])[:7]
        add(fleet.setdefault(month, blank()), kind, amount, charge_id, rental_id)
        lines = lines_by_reservation.get(int(charge["reservation_id"]), [])
        if lines:
            share, remainder = split(amount, len(lines))
            shares = [
                (code, share + (remainder if index == 0 else 0)) for index, code in enumerate(lines)
            ]
        else:
            shares = [(UNATTRIBUTED, amount)]
        for depot_code, cents in shares:
            add(monthly.setdefault((depot_code, month), blank()), kind, cents, charge_id, rental_id)
    return monthly, fleet
