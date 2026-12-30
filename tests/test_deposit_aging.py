"""Deposit aging: custody still held, aged from return or checkout."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import raises_code
from kitward import deposit_aging, reports
from kitward.errors import NotFoundError, ValidationError
from kitward.invoices import build_invoice
from kitward.invoices_render import render_invoice_text
from kitward.store import Store

UTC = timezone.utc
AS_OF = datetime(2026, 3, 15, 9, 0, tzinfo=UTC)
CREATED = "2026-01-01T00:00:00Z"


def _customer(store: Store, code: str, *, blocked: int = 0) -> int:
    cursor = store.connection.execute(
        "INSERT INTO customers(code, name, contact, blocked, created_at) VALUES (?, ?, ?, ?, ?)",
        (code, f"Customer {code}", f"{code.lower()}@example.test", blocked, CREATED),
    )
    return int(cursor.lastrowid or 0)


def _rental(
    store: Store,
    customer_id: int,
    *,
    checked_out_at: str,
    due_at: str,
    status: str,
    returned_at: str | None,
    deposit_held_cents: int,
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, "
        "quoted_cents, created_at) VALUES (?, ?, ?, 'fulfilled', 10000, ?)",
        (customer_id, checked_out_at, due_at, CREATED),
    )
    reservation_id = int(cursor.lastrowid or 0)
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            reservation_id,
            checked_out_at,
            due_at,
            returned_at,
            status,
            deposit_held_cents,
            CREATED,
        ),
    )
    return int(cursor.lastrowid or 0)


def _payment(
    store: Store,
    customer_id: int,
    rental_id: int,
    *,
    kind: str,
    amount_cents: int,
    note: str,
    method: str = "",
    created_at: str = CREATED,
) -> None:
    store.connection.execute(
        "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, method, "
        "note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (customer_id, rental_id, kind, amount_cents, method, note, created_at),
    )


def _seed_world(store: Store) -> dict[str, int]:
    """Aged custody at 2026-03-15T09:00Z; ages noted per rental."""
    ids: dict[str, int] = {}
    with store.transaction():
        acme = _customer(store, "ACME")
        beta = _customer(store, "BETA", blocked=1)
        gamma = _customer(store, "GAMMA")

        # Returned 60 days ago, partly refunded in two marker payments
        # (one capitalised, as the ledger matches case-insensitively).
        ids["old"] = _rental(
            store,
            acme,
            checked_out_at="2026-01-10T09:00:00Z",
            due_at="2026-01-14T09:00:00Z",
            status="returned",
            returned_at="2026-01-14T09:00:00Z",
            deposit_held_cents=50_000,
        )
        _payment(store, acme, ids["old"], kind="refund", amount_cents=12_000, note="deposit refund")
        _payment(
            store,
            acme,
            ids["old"],
            kind="refund",
            amount_cents=8_000,
            note="Deposit refund: balance after inspection",
            created_at="2026-01-20T09:00:00Z",
        )
        # Returned exactly 7 whole days ago: still the fresh bucket.
        ids["edge"] = _rental(
            store,
            acme,
            checked_out_at="2026-03-05T09:00:00Z",
            due_at="2026-03-08T09:00:00Z",
            status="returned",
            returned_at="2026-03-08T09:00:00Z",
            deposit_held_cents=10_000,
        )
        # Still out for 14 days; custody here is the normal state.
        ids["still_out"] = _rental(
            store,
            acme,
            checked_out_at="2026-03-01T09:00:00Z",
            due_at="2026-03-20T09:00:00Z",
            status="out",
            returned_at=None,
            deposit_held_cents=75_000,
        )
        # Returned 91 days ago and never refunded.
        ids["ancient"] = _rental(
            store,
            beta,
            checked_out_at="2025-12-10T09:00:00Z",
            due_at="2025-12-14T09:00:00Z",
            status="returned",
            returned_at="2025-12-14T09:00:00Z",
            deposit_held_cents=90_000,
        )
        # Returned 8 days and one second ago. An ordinary refund does
        # not reduce custody (no deposit-refund marker), but the
        # 3000 settlement payment from the deposit (method deposit)
        # is applied against the balance and stops counting as held.
        ids["eight"] = _rental(
            store,
            beta,
            checked_out_at="2026-03-04T09:00:00Z",
            due_at="2026-03-07T09:00:00Z",
            status="returned",
            returned_at="2026-03-07T08:59:59Z",
            deposit_held_cents=8_000,
        )
        _payment(store, beta, ids["eight"], kind="refund", amount_cents=8_000, note="goodwill")
        _payment(
            store,
            beta,
            ids["eight"],
            kind="payment",
            amount_cents=3_000,
            note="Deposit retained against balance",
            method="deposit",
        )
        # Return recorded after the evaluation instant: still out then.
        ids["future_return"] = _rental(
            store,
            gamma,
            checked_out_at="2026-03-10T09:00:00Z",
            due_at="2026-03-20T09:00:00Z",
            status="returned",
            returned_at="2026-03-20T09:00:00Z",
            deposit_held_cents=40_000,
        )
        # Fully refunded: counted in totals, never listed.
        ids["fully"] = _rental(
            store,
            gamma,
            checked_out_at="2026-01-28T09:00:00Z",
            due_at="2026-02-01T09:00:00Z",
            status="returned",
            returned_at="2026-02-01T09:00:00Z",
            deposit_held_cents=20_000,
        )
        _payment(
            store, gamma, ids["fully"], kind="refund", amount_cents=20_000, note="deposit refund"
        )
        # No deposit taken: outside the report entirely.
        ids["zero"] = _rental(
            store,
            gamma,
            checked_out_at="2026-03-01T09:00:00Z",
            due_at="2026-03-03T09:00:00Z",
            status="returned",
            returned_at="2026-03-03T09:00:00Z",
            deposit_held_cents=0,
        )
        # Checked out after the evaluation instant: held nothing then.
        ids["not_yet"] = _rental(
            store,
            gamma,
            checked_out_at="2026-03-16T09:00:00Z",
            due_at="2026-03-20T09:00:00Z",
            status="out",
            returned_at=None,
            deposit_held_cents=60_000,
        )
        # Refunded past the deposit (direct writes only): remaining
        # floors at 0 and the excess is named over-refunded.
        ids["over"] = _rental(
            store,
            gamma,
            checked_out_at="2026-03-12T09:00:00Z",
            due_at="2026-03-14T09:00:00Z",
            status="returned",
            returned_at="2026-03-14T09:00:00Z",
            deposit_held_cents=10_000,
        )
        _payment(
            store, gamma, ids["over"], kind="refund", amount_cents=12_000, note="deposit refund"
        )
        # Returned with no return instant: age unknown, never guessed.
        ids["unknown"] = _rental(
            store,
            gamma,
            checked_out_at="2026-02-20T09:00:00Z",
            due_at="2026-02-24T09:00:00Z",
            status="returned",
            returned_at=None,
            deposit_held_cents=5_000,
        )
    return ids


def test_aging_exact(store: Store) -> None:
    ids = _seed_world(store)
    report = deposit_aging.deposit_aging(store, AS_OF)

    assert report["as_of"] == "2026-03-15T09:00:00Z"
    assert report["customer_code"] is None
    # Awaiting refunds oldest return first, unknown age last among
    # them, then still-out oldest checkout first.
    assert [entry["rental_id"] for entry in report["entries"]] == [
        ids["ancient"],
        ids["old"],
        ids["eight"],
        ids["edge"],
        ids["over"],
        ids["unknown"],
        ids["still_out"],
        ids["future_return"],
    ]
    by_id = {entry["rental_id"]: entry for entry in report["entries"]}

    old = by_id[ids["old"]]
    assert old["state"] == "awaiting_refund"
    assert old["age_days"] == 60
    assert old["bucket"] == "days_31_60"
    assert old["deposit_held_cents"] == 50_000
    assert old["refunded_cents"] == 20_000
    assert old["remaining_cents"] == 30_000
    assert old["refund_count"] == 2
    assert old["last_refund_recorded_at"] == "2026-01-20T09:00:00Z"
    assert old["blocked"] is False

    assert by_id[ids["edge"]]["age_days"] == 7
    assert by_id[ids["edge"]]["bucket"] == "days_0_7"
    eight = by_id[ids["eight"]]
    assert eight["age_days"] == 8
    assert eight["age_seconds"] == 8 * 86400 + 1
    assert eight["bucket"] == "days_8_30"
    assert eight["refunded_cents"] == 0
    assert eight["applied_cents"] == 3_000
    assert eight["remaining_cents"] == 5_000
    assert eight["blocked"] is True
    assert by_id[ids["ancient"]]["age_days"] == 91
    assert by_id[ids["ancient"]]["bucket"] == "days_over_90"

    still = by_id[ids["still_out"]]
    assert still["state"] == "still_out"
    assert still["age_days"] == 14
    assert still["bucket"] is None
    assert still["age_basis_at"] == "2026-03-01T09:00:00Z"
    future = by_id[ids["future_return"]]
    assert future["state"] == "still_out"
    assert future["age_days"] == 5

    over = by_id[ids["over"]]
    assert over["remaining_cents"] == 0
    assert over["over_refunded_cents"] == 2_000
    assert over["bucket"] == "days_0_7"
    unknown = by_id[ids["unknown"]]
    assert unknown["state"] == "awaiting_refund"
    assert unknown["age_days"] is None
    assert unknown["bucket"] == "unknown"

    assert report["buckets"] == {
        "days_0_7": {"count": 2, "remaining_cents": 10_000},
        "days_8_30": {"count": 1, "remaining_cents": 5_000},
        "days_31_60": {"count": 1, "remaining_cents": 30_000},
        "days_61_90": {"count": 0, "remaining_cents": 0},
        "days_over_90": {"count": 1, "remaining_cents": 90_000},
        "unknown": {"count": 1, "remaining_cents": 5_000},
    }
    assert report["totals"] == {
        "rental_count": 9,
        "deposit_held_cents": 308_000,
        "refunded_cents": 52_000,
        "applied_cents": 3_000,
        "remaining_cents": 255_000,
        "fully_refunded_count": 1,
        "over_refunded_count": 1,
        "over_refunded_cents": 2_000,
        "still_out_count": 2,
        "still_out_cents": 115_000,
        "awaiting_refund_count": 6,
        "awaiting_refund_cents": 140_000,
        "not_yet_held_count": 1,
        "not_yet_held_cents": 60_000,
    }
    # Buckets and states both reconcile to the remaining custody.
    assert (
        sum(bucket["remaining_cents"] for bucket in report["buckets"].values())
        == report["totals"]["awaiting_refund_cents"]
    )
    assert (
        report["totals"]["awaiting_refund_cents"] + report["totals"]["still_out_cents"]
        == report["totals"]["remaining_cents"]
    )
    # And remaining plus not-yet-held, less the named over-refunded
    # excess, is the custody figure customer balances carries.
    balances = reports.customer_balances(store)
    assert sum(row["deposit_held_cents"] for row in balances) == 313_000
    assert (
        report["totals"]["remaining_cents"]
        + report["totals"]["not_yet_held_cents"]
        - report["totals"]["over_refunded_cents"]
        == 313_000
    )


def test_correction_releases_applied_deposit_back_to_custody(store: Store) -> None:
    ids = _seed_world(store)
    # Correcting eight's 3000 method=deposit payment releases it: the
    # whole 8000 deposit is held again, nothing applied.
    beta = store.fetch_one("SELECT id FROM customers WHERE code = 'BETA'")
    assert beta is not None
    with store.transaction():
        _payment(
            store,
            int(beta["id"]),
            ids["eight"],
            kind="refund",
            amount_cents=3_000,
            note="payment correction",
        )
    report = deposit_aging.deposit_aging(store, AS_OF)
    eight = next(e for e in report["entries"] if e["rental_id"] == ids["eight"])
    assert eight["applied_cents"] == 0
    assert eight["remaining_cents"] == 8_000
    assert report["totals"]["applied_cents"] == 0
    assert (
        report["totals"]["remaining_cents"]
        + report["totals"]["not_yet_held_cents"]
        - report["totals"]["over_refunded_cents"]
        == 316_000
    )
    balances = reports.customer_balances(store)
    assert sum(row["deposit_held_cents"] for row in balances) == 316_000


def test_ledger_applied_deposit_not_subtracted_twice(store: Store) -> None:
    # The ledger's apply path writes a custody row that already sits
    # in refunded_cents, so applied_cents (the part beyond refunds)
    # is 0 and remaining is held - refunded, never double-counted.
    with store.transaction():
        cust = _customer(store, "ACME")
        rental = _rental(
            store,
            cust,
            checked_out_at="2026-03-04T09:00:00Z",
            due_at="2026-03-07T09:00:00Z",
            status="returned",
            returned_at="2026-03-07T09:00:00Z",
            deposit_held_cents=8_000,
        )
        _payment(
            store,
            cust,
            rental,
            kind="payment",
            amount_cents=3_000,
            note="deposit applied to balance",
            method="deposit",
        )
        _payment(
            store,
            cust,
            rental,
            kind="refund",
            amount_cents=3_000,
            note="deposit refund: applied to balance",
            method="deposit",
        )
    report = deposit_aging.deposit_aging(store, AS_OF)
    (entry,) = report["entries"]
    assert entry["refunded_cents"] == 3_000
    assert entry["applied_cents"] == 0
    assert entry["remaining_cents"] == 5_000
    assert report["totals"]["remaining_cents"] == 5_000


def test_by_customer_rollup(store: Store) -> None:
    _seed_world(store)
    report = deposit_aging.deposit_aging(store, AS_OF)
    assert report["by_customer"] == [
        {
            "customer_code": "ACME",
            "customer_name": "Customer ACME",
            "blocked": False,
            "remaining_cents": 115_000,
            "over_refunded_cents": 0,
            "awaiting_refund_cents": 40_000,
            "awaiting_refund_count": 2,
            "still_out_cents": 75_000,
            "still_out_count": 1,
            "oldest_awaiting_returned_at": "2026-01-14T09:00:00Z",
        },
        {
            "customer_code": "BETA",
            "customer_name": "Customer BETA",
            "blocked": True,
            "remaining_cents": 95_000,
            "over_refunded_cents": 0,
            "awaiting_refund_cents": 95_000,
            "awaiting_refund_count": 2,
            "still_out_cents": 0,
            "still_out_count": 0,
            "oldest_awaiting_returned_at": "2025-12-14T09:00:00Z",
        },
        {
            "customer_code": "GAMMA",
            "customer_name": "Customer GAMMA",
            "blocked": False,
            "remaining_cents": 45_000,
            "over_refunded_cents": 2_000,
            "awaiting_refund_cents": 5_000,
            "awaiting_refund_count": 2,
            "still_out_cents": 40_000,
            "still_out_count": 1,
            "oldest_awaiting_returned_at": "2026-03-14T09:00:00Z",
        },
    ]


def test_unrefunded_list_exact(store: Store) -> None:
    ids = _seed_world(store)

    everything = deposit_aging.unrefunded_deposits(store, AS_OF)
    assert everything["count"] == 6
    assert everything["total_cents"] == 140_000
    assert [entry["rental_id"] for entry in everything["deposits"]] == [
        ids["ancient"],
        ids["old"],
        ids["eight"],
        ids["edge"],
        ids["over"],
        ids["unknown"],
    ]

    # At least 8 whole days: the unknown-age entry cannot prove its
    # age and drops out; the exactly-7-days entry is too fresh.
    week_plus = deposit_aging.unrefunded_deposits(store, AS_OF, min_days=8)
    assert week_plus["count"] == 3
    assert week_plus["total_cents"] == 125_000
    assert [entry["rental_id"] for entry in week_plus["deposits"]] == [
        ids["ancient"],
        ids["old"],
        ids["eight"],
    ]

    ancient_only = deposit_aging.unrefunded_deposits(store, AS_OF, min_days=61)
    assert ancient_only["count"] == 1
    assert ancient_only["total_cents"] == 90_000


def test_customer_filter(store: Store) -> None:
    ids = _seed_world(store)
    report = deposit_aging.deposit_aging(store, AS_OF, customer_code="ACME")
    assert report["customer_code"] == "ACME"
    assert [entry["rental_id"] for entry in report["entries"]] == [
        ids["old"],
        ids["edge"],
        ids["still_out"],
    ]
    assert report["totals"]["rental_count"] == 3
    assert report["totals"]["remaining_cents"] == 115_000
    assert report["totals"]["not_yet_held_count"] == 0

    listed = deposit_aging.unrefunded_deposits(store, AS_OF, customer_code="BETA")
    assert listed["count"] == 2
    assert listed["total_cents"] == 95_000


def test_offset_as_of_equivalent(store: Store) -> None:
    _seed_world(store)
    by_offset = deposit_aging.deposit_aging(store, "2026-03-15T11:00:00+02:00")
    assert by_offset == deposit_aging.deposit_aging(store, AS_OF)


def test_empty_store(store: Store) -> None:
    report = deposit_aging.deposit_aging(store, AS_OF)
    assert report["entries"] == []
    assert report["by_customer"] == []
    assert report["totals"]["remaining_cents"] == 0
    assert all(
        bucket == {"count": 0, "remaining_cents": 0} for bucket in report["buckets"].values()
    )
    listed = deposit_aging.unrefunded_deposits(store, AS_OF)
    assert listed["count"] == 0
    assert listed["total_cents"] == 0


def test_rows_flatten(store: Store) -> None:
    ids = _seed_world(store)
    rows = deposit_aging.deposit_aging_rows(deposit_aging.deposit_aging(store, AS_OF))
    assert rows[0] == {
        "rental_id": ids["ancient"],
        "customer_code": "BETA",
        "state": "awaiting_refund",
        "bucket": "days_over_90",
        "checked_out_at": "2025-12-10T09:00:00Z",
        "returned_at": "2025-12-14T09:00:00Z",
        "age_days": 91,
        "deposit_held_cents": 90_000,
        "refunded_cents": 0,
        "applied_cents": 0,
        "remaining_cents": 90_000,
        "over_refunded_cents": 0,
    }
    assert len(rows) == 8
    with raises_code(ValidationError, "bad_report"):
        deposit_aging.deposit_aging_rows({"entries": "nope"})
    with raises_code(ValidationError, "bad_report"):
        deposit_aging.deposit_aging_rows({})


def test_read_only(store: Store) -> None:
    _seed_world(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    deposit_aging.deposit_aging(store, AS_OF)
    deposit_aging.unrefunded_deposits(store, AS_OF, min_days=30)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before == after


@pytest.mark.parametrize(
    "as_of",
    [
        "2026-03-15T09:00:00.500Z",
        "2026-03-15T09:00:00",
        "not-a-time",
        datetime(2026, 3, 15, 9, 0),
    ],
)
def test_bad_as_of_refused(store: Store, as_of: object) -> None:
    with raises_code(ValidationError, "bad_time"):
        deposit_aging.deposit_aging(store, as_of)  # type: ignore[arg-type]


def test_bad_filters_refused(store: Store) -> None:
    _seed_world(store)
    with raises_code(NotFoundError, "customer_not_found"):
        deposit_aging.deposit_aging(store, AS_OF, customer_code="NOPE")
    with raises_code(ValidationError, "bad_code"):
        deposit_aging.deposit_aging(store, AS_OF, customer_code="bad code!")
    for min_days in (-1, 36_501, True):
        with raises_code(ValidationError, "bad_int"):
            deposit_aging.unrefunded_deposits(store, AS_OF, min_days=min_days)  # type: ignore[arg-type]


def test_over_refunded_named_on_invoice_and_aging(store: Store) -> None:
    """Held 100.00, refunded 500.00: remaining 0, excess 400.00 named."""
    with store.transaction():
        customer = _customer(store, "OVER")
        rental_id = _rental(
            store,
            customer,
            checked_out_at="2026-03-01T09:00:00Z",
            due_at="2026-03-03T09:00:00Z",
            status="returned",
            returned_at="2026-03-03T09:00:00Z",
            deposit_held_cents=10_000,
        )
        _payment(
            store, customer, rental_id, kind="refund", amount_cents=50_000, note="deposit refund"
        )
    invoice = build_invoice(store, rental_id, issued_at=AS_OF)
    assert invoice["custody"]["deposit_held_cents"] == 10_000
    assert invoice["custody"]["deposit_refunded_cents"] == 50_000
    assert invoice["custody"]["deposit_remaining_cents"] == 0
    assert invoice["custody"]["deposit_over_refunded_cents"] == 40_000
    assert "Deposit over-refunded" in render_invoice_text(invoice)
    assert "400.00" in render_invoice_text(invoice)

    report = deposit_aging.deposit_aging(store, AS_OF)
    (entry,) = report["entries"]
    assert entry["remaining_cents"] == 0
    assert entry["over_refunded_cents"] == 40_000
    assert report["totals"]["remaining_cents"] == 0
    assert report["totals"]["over_refunded_cents"] == 40_000
    assert report["totals"]["over_refunded_count"] == 1
    (row,) = deposit_aging.deposit_aging_rows(report)
    assert row["over_refunded_cents"] == 40_000
