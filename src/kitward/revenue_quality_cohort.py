"""Cohort loading for revenue quality: the billed-customer cohort.

The cohort is every customer carrying at least one charge created in
the half-open window at or before ``as_of`` (optionally restricted to
one customer). Loading folds each customer's charges by kind, counts
their distinct cohort rentals once however many charge kinds a rental
carries, and folds settlement money linked to the cohort rentals:
``payment`` rows less ordinary ``refund`` rows are cash, ``writeoff``
rows are leakage, and deposit money (``deposit`` rows and deposit
refunds, matched by the ledger's ``"deposit refund"`` note marker,
case-insensitively as the balance calculation matches it) is custody,
returned beside the cohort as a memo total, never as cash. A repeat
customer completed a rental returned before the window opened.

Queries are set-based and every value travels as a bound parameter;
the optional customer filter is a bound ``NULL`` meaning every
customer. Money is exact integer cents throughout.
"""

from __future__ import annotations

from typing import Any

from kitward.ledger_rows import CHARGE_KINDS as KINDS
from kitward.ledger_rows import DEPOSIT_REFUND_MARKER as DEPOSIT_REFUND_MARKER
from kitward.ledger_rows import tax_from_charge_rows
from kitward.store import Store

CORE_KINDS = ("rental", "delivery")
FRICTION_KINDS = ("late", "damage", "cleaning")


def load_cohort(
    store: Store, start_text: str, end_text: str, moment_text: str, customer_id: int | None
) -> tuple[dict[int, dict[str, Any]], dict[str, dict[str, int]], int, int]:
    """Load the billed cohort for the window as of the moment.

    Returns the per-customer entries keyed by customer id, the
    per-kind charge buckets, the deposit custody memo in cents, and
    the registered customer count. Instants arrive already validated
    and formatted by the caller.
    """
    # The optional customer filter travels as a bound parameter in
    # every query: NULL means every customer.
    customer_params = (customer_id, customer_id)

    charge_rows = store.fetch_all(
        "SELECT c.id AS customer_id, c.code AS customer_code, c.name AS name, "
        "c.blocked AS blocked, ch.kind AS kind, "
        "SUM(CASE WHEN ch.amount_cents > 0 THEN ch.amount_cents ELSE 0 END) AS gross, "
        "SUM(CASE WHEN ch.amount_cents < 0 THEN -ch.amount_cents ELSE 0 END) AS credits, "
        "SUM(ch.amount_cents) AS net, COUNT(*) AS charge_count, "
        "COUNT(DISTINCT ch.rental_id) AS rental_count "
        "FROM charges ch JOIN rentals r ON r.id = ch.rental_id "
        "JOIN reservations res ON res.id = r.reservation_id "
        "JOIN customers c ON c.id = res.customer_id "
        "WHERE ch.created_at >= ? AND ch.created_at < ? AND ch.created_at <= ? "
        "AND (? IS NULL OR res.customer_id = ?) GROUP BY c.id, ch.kind",
        (start_text, end_text, moment_text, *customer_params),
    )
    payment_rows = store.fetch_all(
        "SELECT res.customer_id AS customer_id, p.kind AS kind, p.note AS note, "
        "SUM(p.amount_cents) AS amount, COUNT(*) AS payment_count "
        "FROM payments p JOIN rentals r ON r.id = p.rental_id "
        "JOIN reservations res ON res.id = r.reservation_id "
        "WHERE p.created_at <= ? AND p.rental_id IN ("
        "SELECT ch.rental_id FROM charges ch "
        "JOIN rentals r2 ON r2.id = ch.rental_id "
        "JOIN reservations res2 ON res2.id = r2.reservation_id "
        "WHERE ch.created_at >= ? AND ch.created_at < ? AND ch.created_at <= ? "
        "AND (? IS NULL OR res2.customer_id = ?)) GROUP BY res.customer_id, p.kind, "
        "CASE WHEN p.kind = 'refund' AND lower(p.note) LIKE ? THEN 1 ELSE 0 END",
        (
            moment_text,
            start_text,
            end_text,
            moment_text,
            *customer_params,
            DEPOSIT_REFUND_MARKER + "%",
        ),
    )
    repeat_rows = store.fetch_all(
        "SELECT DISTINCT res.customer_id AS customer_id FROM rentals r "
        "JOIN reservations res ON res.id = r.reservation_id "
        "WHERE r.status = 'returned' AND r.returned_at IS NOT NULL "
        "AND r.returned_at < ?",
        (start_text,),
    )
    repeat_ids = {int(row["customer_id"]) for row in repeat_rows}
    # Distinct rentals per customer, counted once however many charge
    # kinds the rental carries.
    rental_rows = store.fetch_all(
        "SELECT res.customer_id AS customer_id, COUNT(DISTINCT ch.rental_id) AS n "
        "FROM charges ch JOIN rentals r ON r.id = ch.rental_id "
        "JOIN reservations res ON res.id = r.reservation_id "
        "WHERE ch.created_at >= ? AND ch.created_at < ? AND ch.created_at <= ? "
        "AND (? IS NULL OR res.customer_id = ?) GROUP BY res.customer_id",
        (start_text, end_text, moment_text, *customer_params),
    )
    registered = store.fetch_one("SELECT COUNT(*) AS n FROM customers")
    registered_count = int(registered["n"]) if registered else 0

    customers: dict[int, dict[str, Any]] = {}
    kinds: dict[str, dict[str, int]] = {
        kind: {"gross": 0, "credits": 0, "net": 0, "charge_count": 0} for kind in KINDS
    }
    for row in charge_rows:
        cid = int(row["customer_id"])
        entry = customers.setdefault(
            cid,
            {
                "customer_code": str(row["customer_code"]),
                "name": str(row["name"]),
                "blocked": bool(row["blocked"]),
                "repeat_customer": cid in repeat_ids,
                "gross_cents": 0,
                "credits_cents": 0,
                "net_cents": 0,
                "core_net_cents": 0,
                "friction_net_cents": 0,
                "cash_collected_cents": 0,
                "tax_cents": 0,
                "writeoff_cents": 0,
                "deposit_refunds_cents": 0,
                "charge_count": 0,
                "rental_count": 0,
            },
        )
        gross, credits, net = int(row["gross"]), int(row["credits"]), int(row["net"])
        entry["gross_cents"] += gross
        entry["credits_cents"] += credits
        entry["net_cents"] += net
        entry["charge_count"] += int(row["charge_count"])
        if str(row["kind"]) in CORE_KINDS:
            entry["core_net_cents"] += net
        if str(row["kind"]) in FRICTION_KINDS:
            entry["friction_net_cents"] += net
        bucket = kinds[str(row["kind"])]
        bucket["gross"] += gross
        bucket["credits"] += credits
        bucket["net"] += net
        bucket["charge_count"] += int(row["charge_count"])

    for row in rental_rows:
        found = customers.get(int(row["customer_id"]))
        if found is not None:
            found["rental_count"] = int(row["n"])

    deposit_memo_cents = 0
    for row in payment_rows:
        found = customers.get(int(row["customer_id"]))
        if found is None:
            continue
        amount, kind = int(row["amount"]), str(row["kind"])
        if kind == "payment":
            found["cash_collected_cents"] += amount
        elif kind == "refund":
            if str(row["note"]).lower().startswith(DEPOSIT_REFUND_MARKER):
                found["deposit_refunds_cents"] += amount
                deposit_memo_cents += amount
            else:
                found["cash_collected_cents"] -= amount
        elif kind == "writeoff":
            found["writeoff_cents"] += amount
        elif kind == "deposit":
            deposit_memo_cents += amount

    # Frozen-rate tax on the window charges only: net revenue stays
    # before tax, outstanding carries the tax.
    window_rows = store.fetch_all(
        "SELECT ch.rental_id AS rental_id, res.customer_id AS customer_id, "
        "ch.amount_cents AS amount_cents, ch.taxable AS taxable FROM charges ch "
        "JOIN rentals r ON r.id = ch.rental_id "
        "JOIN reservations res ON res.id = r.reservation_id "
        "WHERE ch.created_at >= ? AND ch.created_at < ? AND ch.created_at <= ? "
        "AND (? IS NULL OR res.customer_id = ?)",
        (start_text, end_text, moment_text, *customer_params),
    )
    owner = {int(r["rental_id"]): int(r["customer_id"]) for r in window_rows}
    for rid, tax in tax_from_charge_rows(store, window_rows)[2].items():
        found = customers.get(owner[rid])
        if found is not None:
            found["tax_cents"] += tax
    return customers, kinds, deposit_memo_cents, registered_count
