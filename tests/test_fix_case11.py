from __future__ import annotations

from datetime import datetime, timezone

from kitward.invoices import build_invoice
from kitward.store import Store


def seed(store: Store) -> None:
    """March rental invoiced 1650.00, then April movements net -100.00."""
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO depots(id, code, name, address, created_at) "
            "VALUES (1, 'NORTH', 'North depot', '', '2026-03-01T08:00:00Z')"
        )
        conn.execute(
            "INSERT INTO customers(id, code, name, contact, created_at) "
            "VALUES (1, 'ACME', 'Acme Builders', '', '2026-03-01T08:00:00Z')"
        )
        conn.execute(
            "INSERT INTO categories(id, code, name, created_at) "
            "VALUES (1, 'TOOLS', 'Tools', '2026-03-01T08:00:00Z')"
        )
        conn.execute(
            "INSERT INTO assets(id, code, name, category_id, depot_id, "
            "daily_rate_cents, deposit_cents, replacement_cents, created_at) "
            "VALUES (1, 'GEN-1', 'Generator', 1, 1, 5000, 10000, 90000, "
            "'2026-03-01T08:00:00Z')"
        )
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "quoted_cents, deposit_cents, created_at) VALUES "
            "(7, 1, '2026-03-01T08:00:00Z', '2026-03-03T08:00:00Z', 'fulfilled', "
            "150000, 10000, '2026-03-01T08:00:00Z')"
        )
        conn.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, "
            "daily_rate_cents, deposit_cents) VALUES (7, 1, 5000, 10000)"
        )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, "
            "returned_at, status, deposit_held_cents, created_at) VALUES "
            "(7, 7, '2026-03-01T08:00:00Z', '2026-03-03T08:00:00Z', "
            "'2026-03-03T09:00:00Z', 'returned', 10000, '2026-03-01T08:00:00Z')"
        )
        conn.executemany(
            "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
            "VALUES (7, ?, ?, ?, ?)",
            [
                ("rental", 150000, "March rental", "2026-03-10T08:00:00Z"),
                ("other", -10000, "April correction", "2026-04-05T08:00:00Z"),
            ],
        )
        conn.executemany(
            "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, "
            "method, note, created_at) VALUES (1, 7, ?, ?, '', ?, ?)",
            [
                ("deposit", 10000, "deposit held at checkout", "2026-03-01T08:00:00Z"),
                ("payment", 50000, "", "2026-03-15T08:00:00Z"),
                ("refund", 4000, "deposit refund: part returned", "2026-03-20T08:00:00Z"),
                ("payment", 20000, "", "2026-04-06T08:00:00Z"),
                ("refund", 6000, "deposit refund: rest returned", "2026-04-07T08:00:00Z"),
            ],
        )


def test_invoice_issued_in_march_ignores_april_movements(store: Store) -> None:
    seed(store)
    march = build_invoice(
        store, 7, tax_percent=10, issued_at=datetime(2026, 3, 31, tzinfo=timezone.utc)
    )
    # Hand numbers: charges 1500.00, tax 150.00, total 1650.00; paid
    # 500.00 by 31 March, so 1150.00 due; deposit 100.00 held, 40.00
    # refunded, 60.00 remaining. April must not move any of these.
    assert march["subtotal_cents"] == 150000
    assert march["tax_cents"] == 15000
    assert march["total_cents"] == 165000
    assert march["payments_applied_cents"] == 50000
    assert march["balance_due_cents"] == 115000
    assert march["ledger_balance_cents"] == 100000
    assert march["custody"]["deposit_held_cents"] == 10000
    assert march["custody"]["deposit_refunded_cents"] == 4000
    assert march["custody"]["deposit_remaining_cents"] == 6000

    today = build_invoice(
        store, 7, tax_percent=10, issued_at=datetime(2026, 4, 30, tzinfo=timezone.utc)
    )
    # April: -100.00 correction, +200.00 paid, last 60.00 deposit back.
    assert today["subtotal_cents"] == 140000
    assert today["tax_cents"] == 14000
    assert today["total_cents"] == 154000
    assert today["payments_applied_cents"] == 70000
    assert today["balance_due_cents"] == 84000
    assert today["custody"]["deposit_refunded_cents"] == 10000
    assert today["custody"]["deposit_remaining_cents"] == 0

    # Without issued_at nothing changes: the full ledger, as before.
    current = build_invoice(store, 7, tax_percent=10)
    assert current["total_cents"] == 154000
    assert current["payments_applied_cents"] == 70000
    assert current["custody"]["deposit_refunded_cents"] == 10000
