"""Cohort loading for customer profitability.

Charge aggregates and recorded-discount attribution are loaded here so
the report module can concentrate on validation, ranking and totals.
"""

from __future__ import annotations

import re
from typing import Any

from kitward.discount_codes import DISCOUNT_ACTION
from kitward.store import Store

# Stored money is capped well below this digit count. Bounding the
# pattern also keeps a forged audit row with an absurd digit count from
# reaching Python's integer text conversion limit.
_AMOUNT = r"(\d{1,15})"
_DISCOUNT_DETAIL = re.compile(
    rf"^code \S+ customer (\S+) quoted_cents {_AMOUNT} "
    rf"discount_cents {_AMOUNT} total_cents {_AMOUNT}$"
)
_PRICING_DETAIL = re.compile(
    rf"^customer (\S+), \d+ asset\(s\), \S+ to \S+; pricing base {_AMOUNT} "
    rf"cents, weekend uplift {_AMOUNT} cents, discount {_AMOUNT} cents, "
    rf"quoted {_AMOUNT} cents$"
)
CHARGE_KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")


def charge_rows(store: Store, start_text: str, end_text: str) -> list[dict[str, Any]]:
    """Per-customer charge aggregates for the window, one set-based query."""
    kind_columns = ",\n               ".join(
        f"COALESCE(SUM(CASE WHEN ch.kind = '{kind}' THEN ch.amount_cents END), 0) AS {kind}_cents"
        for kind in CHARGE_KINDS
    )
    return store.fetch_all(
        f"""
        SELECT cu.id AS customer_id,
               cu.code AS customer_code,
               cu.name AS name,
               cu.blocked AS blocked,
               COUNT(DISTINCT CASE WHEN ch.id IS NOT NULL THEN rt.id END)
                   AS rental_count,
               COUNT(ch.id) AS charge_count,
               COALESCE(SUM(CASE WHEN ch.amount_cents > 0
                                 THEN ch.amount_cents END), 0)
                   AS gross_revenue_cents,
               COALESCE(SUM(CASE WHEN ch.amount_cents < 0
                                 THEN -ch.amount_cents END), 0)
                   AS credits_cents,
               COALESCE(SUM(ch.amount_cents), 0) AS net_cents,
               COALESCE(SUM(CASE WHEN ch.kind = 'damage'
                                  AND ch.amount_cents > 0
                                 THEN ch.amount_cents END), 0)
                   AS damage_gross_cents,
               COALESCE(SUM(CASE WHEN ch.kind = 'damage'
                                  AND ch.amount_cents < 0
                                 THEN -ch.amount_cents END), 0)
                   AS damage_credits_cents,
               COALESCE(SUM(CASE WHEN ch.kind = 'delivery'
                                  AND ch.amount_cents > 0
                                 THEN ch.amount_cents END), 0)
                   AS delivery_gross_cents,
               COALESCE(SUM(CASE WHEN ch.kind = 'delivery'
                                  AND ch.amount_cents < 0
                                 THEN -ch.amount_cents END), 0)
                   AS delivery_credits_cents,
               {kind_columns}
        FROM customers cu
        LEFT JOIN reservations res ON res.customer_id = cu.id
        LEFT JOIN rentals rt ON rt.reservation_id = res.id
        LEFT JOIN charges ch
               ON ch.rental_id = rt.id
              AND ch.created_at >= ?
              AND ch.created_at < ?
        GROUP BY cu.id, cu.code, cu.name, cu.blocked
        ORDER BY cu.code
        """,  # noqa: S608 - kind names are fixed literals above
        (start_text, end_text),
    )


def discounts(
    store: Store, start_text: str, end_text: str
) -> tuple[dict[int, dict[str, int]], int]:
    """Recorded discounts by customer id, plus the unreadable count.

    Discount-code rows hang off the customer; pricing-rule rows hang
    off the reservation and are attributed through it. A row whose
    detail does not parse, whose amounts do not reconcile, or whose
    named customer does not match the entity it hangs off is unreadable:
    counted, never included in a customer's discount total. When the
    entity still identifies a customer, the unreadable count is also
    attributed to that customer so the gap is visible on their row.
    """
    rows = store.fetch_all(
        """
        SELECT a.action AS action,
               a.entity AS entity,
               a.entity_id AS entity_id,
               a.detail AS detail,
               COALESCE(cu.id, owner.id) AS customer_id,
               COALESCE(cu.code, owner.code) AS customer_code
        FROM audit_log a
        LEFT JOIN customers cu
               ON a.entity = 'customer' AND cu.id = a.entity_id
        LEFT JOIN reservations res
               ON a.entity = 'reservation' AND res.id = a.entity_id
        LEFT JOIN customers owner
               ON owner.id = res.customer_id
        WHERE a.created_at >= ? AND a.created_at < ?
          AND a.action IN (?, 'reservation.created')
        ORDER BY a.id
        """,
        (start_text, end_text, DISCOUNT_ACTION),
    )
    by_customer: dict[int, dict[str, int]] = {}
    unreadable = 0

    def bucket(customer_id: int) -> dict[str, int]:
        return by_customer.setdefault(
            customer_id,
            {
                "pricing_discount_cents": 0,
                "discount_code_cents": 0,
                "discount_count": 0,
                "unreadable_discount_records": 0,
            },
        )

    for row in rows:
        detail = str(row["detail"])
        if row["action"] == DISCOUNT_ACTION:
            customer_id = row["customer_id"]
            match = _DISCOUNT_DETAIL.match(detail)
            valid = (
                row["entity"] == "customer"
                and customer_id is not None
                and match is not None
                and match.group(1) == row["customer_code"]
                and int(match.group(2)) - int(match.group(3)) == int(match.group(4))
            )
            if not valid:
                unreadable += 1
                if customer_id is not None:
                    bucket(int(customer_id))["unreadable_discount_records"] += 1
                continue
            assert match is not None and customer_id is not None
            entry = bucket(int(customer_id))
            entry["discount_code_cents"] += int(match.group(3))
            entry["discount_count"] += 1
            continue

        # reservation.created: only rows carrying a pricing breakdown
        # record a discount; a plain creation records none.
        if "; pricing " not in detail:
            continue
        customer_id = row["customer_id"] if row["entity"] == "reservation" else None
        match = _PRICING_DETAIL.match(detail)
        valid = (
            customer_id is not None
            and match is not None
            and match.group(1) == row["customer_code"]
            and int(match.group(2)) + int(match.group(3)) - int(match.group(4))
            == int(match.group(5))
        )
        if not valid:
            unreadable += 1
            if customer_id is not None:
                bucket(int(customer_id))["unreadable_discount_records"] += 1
            continue
        assert match is not None and customer_id is not None
        entry = bucket(int(customer_id))
        entry["pricing_discount_cents"] += int(match.group(4))
        entry["discount_count"] += 1
    return by_customer, unreadable
