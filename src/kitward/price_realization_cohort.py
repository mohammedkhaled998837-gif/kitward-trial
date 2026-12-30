"""Cohort loading for price realization.

One row per reservation line of rentals checked out in the
half-open window, charges split across lines by the
revenue-breakdown rule and quoted cents allocated by list-price
share, so category, depot and asset views sum back to the fleet
to the cent. A line-less rental keeps one unattributed row so its
charges stay visible rather than vanishing.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.price_realization_figures import allocate as _allocate
from kitward.price_realization_figures import band as _band
from kitward.price_realization_figures import percent as _percent
from kitward.price_realization_figures import split as _split
from kitward.pricing import GRACE
from kitward.store import Store
from kitward.timeparse import billable_days, parse_instant

__all__ = ["load"]


def load(
    store: Store,
    starts: datetime,
    ends: datetime,
    *,
    customer_code: str | None,
    depot_code: str | None,
    category_code: str | None,
) -> list[dict[str, Any]]:
    """One row per reservation line of cohort rentals, charges split."""
    rentals = store.fetch_all(
        "SELECT r.id AS rental_id, r.checked_out_at, r.due_at, r.returned_at, "
        "r.status, res.starts_at, res.ends_at, res.quoted_cents, "
        "c.code AS customer_code "
        "FROM rentals r JOIN reservations res ON res.id = r.reservation_id "
        "JOIN customers c ON c.id = res.customer_id "
        "WHERE r.checked_out_at >= ? AND r.checked_out_at < ? "
        "ORDER BY r.checked_out_at, r.id",
        (starts.strftime("%Y-%m-%dT%H:%M:%SZ"), ends.strftime("%Y-%m-%dT%H:%M:%SZ")),
    )
    rows: list[dict[str, Any]] = []
    for rental in rentals:
        if customer_code is not None and str(rental["customer_code"]) != customer_code:
            continue
        rental_id = int(rental["rental_id"])
        lines = store.fetch_all(
            "SELECT a.code AS asset_code, cat.code AS category_code, "
            "d.code AS depot_code, rl.daily_rate_cents, "
            "a.daily_rate_cents AS current_rate_cents "
            "FROM reservation_lines rl "
            "JOIN assets a ON a.id = rl.asset_id "
            "JOIN categories cat ON cat.id = a.category_id "
            "JOIN depots d ON d.id = a.depot_id "
            "JOIN rentals r ON r.reservation_id = rl.reservation_id "
            "WHERE r.id = ? ORDER BY d.code, a.code",
            (rental_id,),
        )
        charges = store.fetch_all(
            "SELECT kind, amount_cents FROM charges WHERE rental_id = ?",
            (rental_id,),
        )
        gross = sum(
            int(charge["amount_cents"])
            for charge in charges
            if charge["kind"] == "rental" and int(charge["amount_cents"]) > 0
        )
        credits = -sum(
            int(charge["amount_cents"])
            for charge in charges
            if charge["kind"] == "rental" and int(charge["amount_cents"]) < 0
        )
        other = sum(int(charge["amount_cents"]) for charge in charges if charge["kind"] != "rental")
        if not lines:
            # A line-less rental cannot be priced; its charges stay
            # visible on one unattributed row rather than vanishing.
            rows.append(
                {
                    "rental_id": rental_id,
                    "customer_code": str(rental["customer_code"]),
                    "asset_code": None,
                    "category_code": None,
                    "depot_code": None,
                    "checked_out_at": str(rental["checked_out_at"]),
                    "status": str(rental["status"]),
                    "provisional": str(rental["status"]) == "out",
                    "billable_days": 0,
                    "line_days": 0,
                    "snapshot_rate_cents": 0,
                    "current_rate_cents": 0,
                    "list_cents": 0,
                    "quoted_cents": int(rental["quoted_cents"]),
                    "gross_rental_cents": gross,
                    "rental_credits_cents": credits,
                    "other_charges_cents": other,
                }
            )
            continue
        days = billable_days(
            parse_instant(str(rental["starts_at"])),
            parse_instant(str(rental["ends_at"])),
            grace=GRACE,
        )
        list_shares = [int(line["daily_rate_cents"]) * days for line in lines]
        quoted_shares = _allocate(int(rental["quoted_cents"]), list_shares)
        gross_shares = _split(gross, len(lines))
        credit_shares = _split(credits, len(lines))
        other_shares = _split(other, len(lines))
        for index, line in enumerate(lines):
            if depot_code is not None and str(line["depot_code"]) != depot_code:
                continue
            if category_code is not None and str(line["category_code"]) != category_code:
                continue
            rows.append(
                {
                    "rental_id": rental_id,
                    "customer_code": str(rental["customer_code"]),
                    "asset_code": str(line["asset_code"]),
                    "category_code": str(line["category_code"]),
                    "depot_code": str(line["depot_code"]),
                    "checked_out_at": str(rental["checked_out_at"]),
                    "status": str(rental["status"]),
                    "provisional": str(rental["status"]) == "out",
                    "billable_days": days,
                    "line_days": days,
                    "snapshot_rate_cents": int(line["daily_rate_cents"]),
                    "current_rate_cents": int(line["current_rate_cents"]),
                    "list_cents": list_shares[index],
                    "quoted_cents": quoted_shares[index],
                    "gross_rental_cents": gross_shares[index],
                    "rental_credits_cents": credit_shares[index],
                    "other_charges_cents": other_shares[index],
                }
            )
    for row in rows:
        realized = int(row["gross_rental_cents"]) - int(row["rental_credits_cents"])
        row["realized_cents"] = realized
        row["leakage_cents"] = int(row["list_cents"]) - realized
        row["realization_percent"] = _percent(realized, int(row["list_cents"]))
        row["band"] = _band(int(row["list_cents"]), realized)
    return rows
