"""Payment plans: exact schedules, marker payments, derived status."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from conftest import CREATED, audit_actions, insert_customer
from kitward import ledger, payment_plans
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

UTC = timezone.utc
FIRST_DUE = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)


def seed_balance(store: Store, charge_cents: int = 10000) -> None:
    """CUST-1 owes exactly ``charge_cents``; CUST-2 owes nothing."""
    insert_customer(store, "CUST-1")
    insert_customer(store, "CUST-2")
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "created_at) VALUES (1, 1, '2026-02-01T09:00:00Z', "
            "'2026-02-03T09:00:00Z', 'fulfilled', ?)",
            (CREATED,),
        )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, "
            "returned_at, status, created_at) VALUES (1, 1, "
            "'2026-02-01T09:00:00Z', '2026-02-03T09:00:00Z', "
            "'2026-02-03T09:00:00Z', 'returned', ?)",
            (CREATED,),
        )
        conn.execute(
            "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
            "VALUES (1, 'rental', ?, '', ?)",
            (charge_cents, CREATED),
        )


def test_schedule_splits_exactly_with_remainder_first() -> None:
    schedule = payment_plans.plan_schedule(10000, 3, FIRST_DUE)
    assert schedule == [
        {
            "number": 1,
            "due_at": "2026-03-01T09:00:00Z",
            "amount_cents": 3334,
            "cumulative_cents": 3334,
        },
        {
            "number": 2,
            "due_at": "2026-03-31T09:00:00Z",
            "amount_cents": 3333,
            "cumulative_cents": 6667,
        },
        {
            "number": 3,
            "due_at": "2026-04-30T09:00:00Z",
            "amount_cents": 3333,
            "cumulative_cents": 10000,
        },
    ]
    assert sum(entry["amount_cents"] for entry in schedule) == 10000


def test_schedule_single_instalment_and_custom_interval() -> None:
    assert payment_plans.plan_schedule(501, 1, FIRST_DUE, interval_days=7) == [
        {
            "number": 1,
            "due_at": "2026-03-01T09:00:00Z",
            "amount_cents": 501,
            "cumulative_cents": 501,
        }
    ]
    weekly = payment_plans.plan_schedule(300, 3, FIRST_DUE, interval_days=7)
    assert [entry["due_at"] for entry in weekly] == [
        "2026-03-01T09:00:00Z",
        "2026-03-08T09:00:00Z",
        "2026-03-15T09:00:00Z",
    ]


@pytest.mark.parametrize(
    ("balance", "instalments", "interval", "code"),
    [
        (0, 3, 30, "bad_money"),
        (-500, 3, 30, "bad_money"),
        (10000, 0, 30, "bad_int"),
        (10000, 61, 30, "bad_int"),
        (10000, 3, 0, "bad_int"),
        (10000, 3, 367, "bad_int"),
        (2, 3, 30, "bad_plan"),
    ],
)
def test_schedule_refuses_unusable_inputs(
    balance: int, instalments: int, interval: int, code: str
) -> None:
    with pytest.raises(ValidationError) as caught:
        payment_plans.plan_schedule(balance, instalments, FIRST_DUE, interval_days=interval)
    assert caught.value.code == code


def test_schedule_refuses_naive_first_due() -> None:
    with pytest.raises(ValidationError) as caught:
        payment_plans.plan_schedule(10000, 3, datetime(2026, 3, 1, 9, 0))
    assert caught.value.code == "bad_time"


def test_create_plan_snapshots_balance_and_audits(store: Store, actor: str) -> None:
    seed_balance(store, 10000)
    plan = payment_plans.create_plan(store, actor, "CUST-1", 3, FIRST_DUE, note="agreed by phone")
    assert plan["customer_code"] == "CUST-1"
    assert plan["balance_cents"] == 10000
    assert plan["total_cents"] == 10000
    assert plan["instalment_count"] == 3
    assert plan["interval_days"] == 30
    assert plan["first_due_at"] == "2026-03-01T09:00:00Z"
    assert [entry["amount_cents"] for entry in plan["schedule"]] == [3334, 3333, 3333]
    assert audit_actions(store, "customer", 1) == ["payment_plan.create"]
    # Creating the agreement moves no money.
    assert ledger.customer_balance_cents(store, "CUST-1") == 10000


def test_create_plan_refuses_nothing_owed_and_unknown_customer(store: Store, actor: str) -> None:
    seed_balance(store)
    with pytest.raises(StateError) as caught:
        payment_plans.create_plan(store, actor, "CUST-2", 3, FIRST_DUE)
    assert caught.value.code == "nothing_owed"
    with pytest.raises(NotFoundError):
        payment_plans.create_plan(store, actor, "NOPE", 3, FIRST_DUE)
    assert audit_actions(store, "customer", 2) == []


def test_record_instalment_posts_marker_payment(store: Store, actor: str) -> None:
    seed_balance(store, 10000)
    payment = payment_plans.record_instalment(
        store, actor, "CUST-1", 3334, method="card", note="first"
    )
    assert payment["kind"] == "payment"
    assert payment["amount_cents"] == 3334
    assert payment["note"] == "payment plan instalment: first"
    assert payment["balance_after_cents"] == 6666
    assert payment["plan_paid_cents"] == 3334
    assert ledger.customer_balance_cents(store, "CUST-1") == 6666


def test_record_instalment_caps_at_outstanding_balance(store: Store, actor: str) -> None:
    seed_balance(store, 10000)
    with pytest.raises(ConflictError) as caught:
        payment_plans.record_instalment(store, actor, "CUST-1", 10001)
    assert caught.value.code == "exceeds_balance"
    with pytest.raises(StateError) as caught:
        payment_plans.record_instalment(store, actor, "CUST-2", 100)
    assert caught.value.code == "nothing_owed"
    with pytest.raises(ValidationError) as caught:
        payment_plans.record_instalment(store, actor, "CUST-1", 0)
    assert caught.value.code == "bad_money"
    assert ledger.customer_balance_cents(store, "CUST-1") == 10000


def test_status_on_track_arrears_and_complete(store: Store, actor: str) -> None:
    seed_balance(store, 10000)
    plan = payment_plans.create_plan(store, actor, "CUST-1", 3, FIRST_DUE)
    schedule = plan["schedule"]

    before = payment_plans.plan_status(
        store, "CUST-1", schedule, as_of=FIRST_DUE - timedelta(days=1)
    )
    assert before["status"] == "on_track"
    assert before["paid_cents"] == 0
    assert before["due_cents"] == 0
    assert before["arrears_cents"] == 0
    assert before["remaining_cents"] == 10000
    assert before["next_due"] == {
        "number": 1,
        "due_at": "2026-03-01T09:00:00Z",
        "amount_cents": 3334,
        "outstanding_cents": 3334,
    }
    assert [entry["state"] for entry in before["instalments"]] == [
        "upcoming",
        "upcoming",
        "upcoming",
    ]

    # First instalment date arrives unpaid: the whole 33.34 is arrears.
    due_day = payment_plans.plan_status(store, "CUST-1", schedule, as_of=FIRST_DUE)
    assert due_day["status"] == "in_arrears"
    assert due_day["due_cents"] == 3334
    assert due_day["arrears_cents"] == 3334
    assert due_day["instalments"][0]["state"] == "overdue"

    payment_plans.record_instalment(store, actor, "CUST-1", 3334)
    settled = payment_plans.plan_status(
        store, "CUST-1", schedule, as_of=FIRST_DUE + timedelta(days=365)
    )
    # Marker payments are stamped at recording time, so a far-future
    # as_of counts them; everything is due and 66.66 is still arrears.
    assert settled["paid_cents"] == 3334
    assert settled["due_cents"] == 10000
    assert settled["arrears_cents"] == 6666
    assert settled["remaining_cents"] == 6666
    assert settled["balance_cents"] == 6666
    assert settled["next_due"]["number"] == 2

    payment_plans.record_instalment(store, actor, "CUST-1", 6666)
    complete = payment_plans.plan_status(
        store, "CUST-1", schedule, as_of=FIRST_DUE + timedelta(days=365)
    )
    assert complete["status"] == "complete"
    assert complete["paid_cents"] == 10000
    assert complete["arrears_cents"] == 0
    assert complete["remaining_cents"] == 0
    assert complete["overpaid_cents"] == 0
    assert complete["next_due"] is None
    assert [entry["state"] for entry in complete["instalments"]] == ["paid"] * 3


def test_status_part_payment_allocates_oldest_first(store: Store, actor: str) -> None:
    seed_balance(store, 10000)
    schedule = payment_plans.plan_schedule(10000, 3, FIRST_DUE)
    payment_plans.record_instalment(store, actor, "CUST-1", 4000)
    status = payment_plans.plan_status(
        store, "CUST-1", schedule, as_of=FIRST_DUE + timedelta(days=365)
    )
    assert [
        (e["paid_cents"], e["outstanding_cents"], e["state"]) for e in status["instalments"]
    ] == [
        (3334, 0, "paid"),
        (666, 2667, "overdue"),
        (0, 3333, "overdue"),
    ]
    assert status["arrears_cents"] == 6000
    assert status["next_due"] == {
        "number": 2,
        "due_at": "2026-03-31T09:00:00Z",
        "amount_cents": 3333,
        "outstanding_cents": 2667,
    }


def test_status_ignores_ordinary_payments(store: Store, actor: str) -> None:
    seed_balance(store, 10000)
    schedule = payment_plans.plan_schedule(10000, 2, FIRST_DUE)
    ledger.record_payment(store, actor, "CUST-1", 5000, note="counter payment")
    status = payment_plans.plan_status(
        store, "CUST-1", schedule, as_of=FIRST_DUE + timedelta(days=365)
    )
    # The balance fell, but no plan instalment was recorded: the plan
    # still shows everything unpaid. That drift is the documented cost
    # of the no-table design.
    assert status["paid_cents"] == 0
    assert status["balance_cents"] == 5000
    assert status["arrears_cents"] == 10000


def test_status_refuses_bad_schedules(store: Store) -> None:
    seed_balance(store)
    with pytest.raises(ValidationError) as caught:
        payment_plans.plan_status(store, "CUST-1", [])
    assert caught.value.code == "bad_plan"
    backwards = [
        {"due_at": "2026-04-01T09:00:00Z", "amount_cents": 100},
        {"due_at": "2026-03-01T09:00:00Z", "amount_cents": 100},
    ]
    with pytest.raises(ValidationError) as caught:
        payment_plans.plan_status(store, "CUST-1", backwards)
    assert caught.value.code == "bad_plan"
    with pytest.raises(ValidationError) as caught:
        payment_plans.plan_status(
            store, "CUST-1", [{"due_at": "2026-03-01T09:00:00Z", "amount_cents": 0}]
        )
    assert caught.value.code == "bad_money"
    with pytest.raises(NotFoundError):
        payment_plans.plan_status(
            store, "NOPE", [{"due_at": "2026-03-01T09:00:00Z", "amount_cents": 100}]
        )


def test_fractional_instants_are_refused_not_truncated(store: Store, actor: str) -> None:
    seed_balance(store)
    fractional = FIRST_DUE + timedelta(microseconds=500000)
    with pytest.raises(ValidationError) as caught:
        payment_plans.plan_schedule(10000, 3, fractional)
    assert caught.value.code == "bad_time"
    with pytest.raises(ValidationError) as caught:
        payment_plans.create_plan(store, actor, "CUST-1", 3, fractional)
    assert caught.value.code == "bad_time"
    schedule = payment_plans.plan_schedule(10000, 3, FIRST_DUE)
    with pytest.raises(ValidationError) as caught:
        payment_plans.plan_status(store, "CUST-1", schedule, as_of=fractional)
    assert caught.value.code == "bad_time"
    for due_at in (fractional, "2026-03-01T09:00:00.500000Z"):
        with pytest.raises(ValidationError) as caught:
            payment_plans.plan_status(store, "CUST-1", [{"due_at": due_at, "amount_cents": 100}])
        assert caught.value.code == "bad_time"
    assert audit_actions(store, "customer", 1) == []


def test_absurd_digit_counts_are_typed_errors(store: Store, actor: str) -> None:
    seed_balance(store)
    absurd = 10**5000
    with pytest.raises(ValidationError) as caught:
        payment_plans.plan_schedule(-absurd, 3, FIRST_DUE)
    assert caught.value.code == "bad_money"
    with pytest.raises(ValidationError) as caught:
        payment_plans.plan_schedule(10000, absurd, FIRST_DUE)
    assert caught.value.code == "bad_int"
    with pytest.raises(ValidationError) as caught:
        payment_plans.record_instalment(store, actor, "CUST-1", absurd)
    assert caught.value.code == "bad_money"
    with pytest.raises(ValidationError) as caught:
        payment_plans.record_instalment(store, actor, "CUST-1", -absurd)
    assert caught.value.code == "bad_money"
    for amount in (absurd, -absurd):
        with pytest.raises(ValidationError) as caught:
            payment_plans.plan_status(
                store,
                "CUST-1",
                [{"due_at": "2026-03-01T09:00:00Z", "amount_cents": amount}],
            )
        assert caught.value.code == "bad_money"
    assert ledger.customer_balance_cents(store, "CUST-1") == 10000


def test_status_refuses_unbounded_schedule(store: Store) -> None:
    seed_balance(store)
    schedule = [
        {
            "due_at": format_instant_for_test(FIRST_DUE + timedelta(days=index)),
            "amount_cents": 1,
        }
        for index in range(1001)
    ]
    with pytest.raises(ValidationError) as caught:
        payment_plans.plan_status(store, "CUST-1", schedule)
    assert caught.value.code == "bad_plan"


def format_instant_for_test(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_customer_code_is_returned_normalised(store: Store, actor: str) -> None:
    seed_balance(store)
    plan = payment_plans.create_plan(store, actor, " CUST-1 ", 2, FIRST_DUE)
    assert plan["customer_code"] == "CUST-1"
    status = payment_plans.plan_status(store, " CUST-1 ", plan["schedule"], as_of=FIRST_DUE)
    assert status["customer_code"] == "CUST-1"
