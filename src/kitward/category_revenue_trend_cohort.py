"""Category revenue trend cohort: charge loading and house-rule splitting.

The loading layer behind ``category_revenue_trend``: two set-based queries
fetch the window's charges and their rentals' reservation lines, then each
charge splits evenly across its lines in memory, truncating toward zero
with the sign-carrying remainder on the first line by depot then asset
code. A rental with no lines lands on the ``unattributed`` row. Category
is the asset's current register value. Positive shares are gross, negative
shares credits; the mix groups kinds into core, friction and other beside
the per-kind figures. Counts are distinct charge and rental ids allocated
that month; fleet counts distinct overall."""

from __future__ import annotations

from typing import Any

from kitward.scoped_trend_support import scoped_blank_month_fn
from kitward.store import Store
from kitward.trend_support import split_share as split

KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
UNATTRIBUTED = "unattributed"
GROUP = {
    "rental": "core_cents",
    "delivery": "core_cents",
    "late": "friction_cents",
    "damage": "friction_cents",
    "cleaning": "friction_cents",
    "other": "other_cents",
}
SUM_KEYS = (
    "gross_revenue_cents",
    "credits_cents",
    "net_cents",
    "core_cents",
    "friction_cents",
    "other_cents",
)


blank_month = scoped_blank_month_fn(SUM_KEYS, ("charge_count", "rental_count"))


def allocations(
    store: Store, start_text: str, end_text: str
) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, dict[str, Any]]]:
    """Per-category and fleet monthly aggregates: two set-based queries,
    then the house split in memory. Counts are distinct ids allocated
    that month; fleet counts distinct overall."""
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
            "SELECT rl.reservation_id AS reservation_id, cat.code AS category_code "
            "FROM reservation_lines rl JOIN ("
            "SELECT DISTINCT rt.reservation_id AS reservation_id FROM charges c "
            "JOIN rentals rt ON rt.id = c.rental_id "
            "WHERE c.created_at >= ? AND c.created_at < ?) wc "
            "ON wc.reservation_id = rl.reservation_id "
            "JOIN assets a ON a.id = rl.asset_id "
            "JOIN categories cat ON cat.id = a.category_id "
            "JOIN depots d ON d.id = a.depot_id "
            "ORDER BY d.code, a.code",
            (start_text, end_text),
        ):
            lines_by_reservation.setdefault(int(row["reservation_id"]), []).append(
                str(row["category_code"])
            )

    def blank() -> dict[str, Any]:
        return {
            **{key: 0 for key in SUM_KEYS},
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
        bucket[GROUP[kind]] += cents
        if kind != "other":  # its group key already is ``other_cents``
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
        for category_code, cents in shares:
            bucket = monthly.setdefault((category_code, month), blank())
            add(bucket, kind, cents, charge_id, rental_id)
    return monthly, fleet
