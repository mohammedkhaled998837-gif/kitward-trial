"""Case 9: correcting an old debt must not make it younger.

Hand numbers (Shaaban's review of bundle 883c5ea5): a 300.00 debt due
2025-12-01, corrected on 2026-03-10 to 290.00 (-300.00 then +290.00 on
the same rental), read on 2026-03-15. Before the correction the aging
report shows 300.00 over 90 days; after it, the 290.00 stays over 90
days, because the unchanged part keeps its first date. Corrected up to
320.00 instead, 300.00 stays over 90 days and only the 20.00 increase
is 1-30 days old.
"""

from __future__ import annotations

from kitward.ledger_reports import receivables_aging
from kitward.store import Store

NOW = "2025-11-30T09:00:00Z"


def _world(store: Store, corrected_cents: int) -> None:
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO depots(id, code, name, created_at) VALUES (1, 'NORTH', 'North', ?)",
            (NOW,),
        )
        conn.execute(
            "INSERT INTO customers(id, code, name, created_at) "
            "VALUES (1, 'ACME', 'Acme Builders', ?)",
            (NOW,),
        )
        conn.execute(
            "INSERT INTO categories(id, code, name, created_at) VALUES (1, 'TOOLS', 'Tools', ?)",
            (NOW,),
        )
        conn.execute(
            "INSERT INTO assets(id, code, name, category_id, depot_id, "
            "daily_rate_cents, deposit_cents, replacement_cents, created_at) "
            "VALUES (1, 'DRILL-1', 'Rotary drill', 1, 1, 1000, 5000, 90000, ?)",
            (NOW,),
        )
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "created_at) VALUES (1, 1, '2025-11-30T08:00:00Z', "
            "'2025-12-01T00:00:00Z', 'fulfilled', ?)",
            (NOW,),
        )
        conn.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, "
            "daily_rate_cents, deposit_cents) VALUES (1, 1, 1000, 5000)"
        )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, "
            "returned_at, status, deposit_held_cents, created_at) VALUES "
            "(1, 1, '2025-11-30T08:00:00Z', '2025-12-01T00:00:00Z', "
            "'2025-12-01T00:00:00Z', 'returned', 0, ?)",
            (NOW,),
        )
        conn.executemany(
            "INSERT INTO charges(id, rental_id, kind, amount_cents, created_at) "
            "VALUES (?, 1, 'rental', ?, ?)",
            [
                (1, 30000, "2025-11-30T08:00:00Z"),
                (2, -30000, "2026-03-10T09:00:00Z"),
                (3, corrected_cents, "2026-03-10T09:00:00Z"),
            ],
        )


def test_correction_down_keeps_the_debt_over_90_days(store: Store) -> None:
    _world(store, 29000)
    before = receivables_aging(store, "2026-03-09T09:00:00Z")
    (row,) = before["customers"]
    assert row["balance_cents"] == 30000
    assert row["days_over_90_cents"] == 30000

    after = receivables_aging(store, "2026-03-15T09:00:00Z")
    (row,) = after["customers"]
    assert row["balance_cents"] == 29000
    assert row["days_over_90_cents"] == 29000
    assert row["days_1_30_cents"] == 0


def test_correction_up_ages_only_the_increase(store: Store) -> None:
    _world(store, 32000)
    after = receivables_aging(store, "2026-03-15T09:00:00Z")
    (row,) = after["customers"]
    assert row["balance_cents"] == 32000
    assert row["days_over_90_cents"] == 30000
    assert row["days_1_30_cents"] == 2000


def test_unallocated_settlement_clears_newest_debt_by_aging_date(store: Store) -> None:
    # Hand numbers as of 2026-03-15: rental 1 due 100 days earlier owes
    # 100.00 and is paid tied in full; rental 2 due 40 days earlier owes
    # 100.00 and a tied ordinary refund of 30.00 reopens it to 130.00 in
    # 31-60; rental 3 due 5 days earlier owes 100.00 in 1-30. An
    # unallocated settlement of 60.00 clears the newest debt first, so
    # 1-30 falls to 40.00 and 31-60 stays 130.00, balance 170.00. The
    # refund layer must be ordered by its aging date, not by where it
    # was appended while payments were read.
    _world(store, 29000)
    with store.transaction() as conn:
        conn.execute("DELETE FROM charges")
        conn.executemany(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "created_at) VALUES (?, 1, '2025-11-30T08:00:00Z', ?, 'fulfilled', ?)",
            [
                (2, "2026-02-03T00:00:00Z", NOW),
                (3, "2026-03-10T00:00:00Z", NOW),
            ],
        )
        conn.executemany(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, "
            "returned_at, status, deposit_held_cents, created_at) VALUES "
            "(?, ?, '2025-11-30T08:00:00Z', ?, ?, 'returned', 0, ?)",
            [
                (2, 2, "2026-02-03T00:00:00Z", "2026-02-03T00:00:00Z", NOW),
                (3, 3, "2026-03-10T00:00:00Z", "2026-03-10T00:00:00Z", NOW),
            ],
        )
        conn.execute(
            "UPDATE rentals SET due_at = '2025-12-05T00:00:00Z', "
            "returned_at = '2025-12-05T00:00:00Z' WHERE id = 1"
        )
        conn.executemany(
            "INSERT INTO charges(id, rental_id, kind, amount_cents, created_at) "
            "VALUES (?, ?, 'rental', 10000, '2025-11-30T08:00:00Z')",
            [(1, 1), (2, 2), (3, 3)],
        )
        conn.executemany(
            "INSERT INTO payments(id, customer_id, rental_id, kind, amount_cents, "
            "note, created_at) VALUES (?, 1, ?, ?, ?, ?, ?)",
            [
                (1, 1, "payment", 10000, "", "2025-12-06T09:00:00Z"),
                (2, 2, "refund", 3000, "ordinary", "2026-02-04T09:00:00Z"),
                (3, None, "payment", 6000, "", "2026-03-14T09:00:00Z"),
            ],
        )
    report = receivables_aging(store, "2026-03-15T09:00:00Z")
    (row,) = report["customers"]
    assert row["balance_cents"] == 17000
    assert row["days_31_60_cents"] == 13000
    assert row["days_1_30_cents"] == 4000
    assert row["days_over_90_cents"] == 0


def test_tied_refund_reopens_old_debt_at_its_due_date(store: Store) -> None:
    # Hand numbers: 100.00 due 2025-12-05, paid tied in full, then an
    # ordinary tied refund of 30.00 on 2026-03-10 reopens 30.00 of the
    # same debt. Read on 2026-03-15 it is 100 days past due, so the
    # 30.00 is over 90 days, never 1-30 from the refund date.
    _world(store, 29000)
    with store.transaction() as conn:
        conn.execute("DELETE FROM charges")
        conn.execute(
            "UPDATE rentals SET due_at = '2025-12-05T00:00:00Z', "
            "returned_at = '2025-12-05T00:00:00Z' WHERE id = 1"
        )
        conn.execute(
            "INSERT INTO charges(id, rental_id, kind, amount_cents, created_at) "
            "VALUES (1, 1, 'rental', 10000, '2025-11-30T08:00:00Z')"
        )
        conn.executemany(
            "INSERT INTO payments(id, customer_id, rental_id, kind, amount_cents, "
            "note, created_at) VALUES (?, 1, 1, ?, ?, ?, ?)",
            [
                (1, "payment", 10000, "", "2025-12-06T09:00:00Z"),
                (2, "refund", 3000, "ordinary", "2026-03-10T09:00:00Z"),
            ],
        )
    report = receivables_aging(store, "2026-03-15T09:00:00Z")
    (row,) = report["customers"]
    assert row["balance_cents"] == 3000
    assert row["days_over_90_cents"] == 3000
    assert row["days_1_30_cents"] == 0


def test_settlement_credit_is_not_dropped_before_a_later_refund(store: Store) -> None:
    # Hand numbers: no charges, an unallocated settlement of 340.00
    # recorded before an unallocated ordinary refund of 360.00. The
    # settlement is customer credit, so the net balance is 20.00
    # current, never the refund's full 360.00.
    _world(store, 29000)
    with store.transaction() as conn:
        conn.execute("DELETE FROM charges")
        conn.executemany(
            "INSERT INTO payments(id, customer_id, rental_id, kind, amount_cents, "
            "note, created_at) VALUES (?, 1, NULL, ?, ?, '', ?)",
            [
                (1, "payment", 34000, "2026-03-01T09:00:00Z"),
                (2, "refund", 36000, "2026-03-10T09:00:00Z"),
            ],
        )
    report = receivables_aging(store, "2026-03-15T09:00:00Z")
    (row,) = report["customers"]
    assert row["balance_cents"] == 2000
    assert row["current_cents"] == 2000
