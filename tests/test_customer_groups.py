"""Customer groups: membership markers, exact balances, credit exposure."""

from __future__ import annotations

import pytest

from conftest import CREATED, audit_actions, insert_customer, raises_code
from kitward import customer_groups, ledger
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store


def seed_money(
    store: Store,
    customer_id: int,
    *,
    charges_cents: int,
    payments_cents: int = 0,
    deposit_held_cents: int = 0,
) -> None:
    """One fulfilled rental carrying the customer's charges and payments."""
    with store.transaction() as conn:
        cursor = conn.execute(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, "
            "quoted_cents, deposit_cents, created_at) VALUES "
            "(?, '2026-02-02T09:00:00Z', '2026-02-04T09:00:00Z', 'fulfilled', ?, ?, ?)",
            (customer_id, charges_cents, deposit_held_cents, CREATED),
        )
        rental = conn.execute(
            "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
            "status, deposit_held_cents, created_at) VALUES "
            "(?, '2026-02-02T09:00:00Z', '2026-02-04T09:00:00Z', "
            "'2026-02-04T09:00:00Z', 'returned', ?, ?)",
            (cursor.lastrowid, deposit_held_cents, CREATED),
        )
        conn.execute(
            "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
            "VALUES (?, 'rental', ?, '', ?)",
            (rental.lastrowid, charges_cents, CREATED),
        )
        if payments_cents:
            conn.execute(
                "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, "
                "method, note, created_at) VALUES (?, ?, 'payment', ?, '', '', ?)",
                (customer_id, rental.lastrowid, payments_cents, CREATED),
            )


@pytest.fixture()
def holdco(store: Store, actor: str) -> dict[str, int]:
    """Three grouped customers with known balances, one outsider.

    ALPHA-1 owes 50,000 of a 100,000 limit (20,000 deposit held);
    ALPHA-2 owes 60,000 against a 50,000 limit; ALPHA-3 has no
    enforced limit and sits 15,000 in credit. OUT-1 owes 999,999 and
    belongs to no group, so group figures must never include it.
    """
    ids = {
        "ALPHA-1": insert_customer(store, "ALPHA-1", credit_limit_cents=100_000),
        "ALPHA-2": insert_customer(store, "ALPHA-2", credit_limit_cents=50_000),
        "ALPHA-3": insert_customer(store, "ALPHA-3", credit_limit_cents=0),
        "OUT-1": insert_customer(store, "OUT-1", credit_limit_cents=999_999),
    }
    seed_money(
        store,
        ids["ALPHA-1"],
        charges_cents=80_000,
        payments_cents=30_000,
        deposit_held_cents=20_000,
    )
    seed_money(store, ids["ALPHA-2"], charges_cents=70_000, payments_cents=10_000)
    seed_money(store, ids["ALPHA-3"], charges_cents=10_000, payments_cents=25_000)
    seed_money(store, ids["OUT-1"], charges_cents=999_999)
    for code in ("ALPHA-1", "ALPHA-2", "ALPHA-3"):
        customer_groups.assign_group(store, actor, code, "HOLDCO")
    return ids


def test_assign_members_and_lookup(store: Store, actor: str, holdco: dict[str, int]) -> None:
    result = customer_groups.group_members(store, "HOLDCO")
    assert result["group_code"] == "HOLDCO"
    assert result["member_count"] == 3
    assert result["unreadable_records"] == 0
    assert [m["customer_code"] for m in result["members"]] == ["ALPHA-1", "ALPHA-2", "ALPHA-3"]
    first = result["members"][0]
    assert first["credit_limit_cents"] == 100_000
    assert first["blocked"] is False
    assert first["assigned_by"] == actor
    assert first["assigned_at"]

    lookup = customer_groups.customer_group(store, "ALPHA-2")
    assert lookup["group_code"] == "HOLDCO"
    assert lookup["assigned_by"] == actor
    assert customer_groups.customer_group(store, "OUT-1")["group_code"] is None
    assert customer_groups.list_groups(store) == [{"group_code": "HOLDCO", "member_count": 3}]


def test_assign_moves_customer_between_groups(
    store: Store, actor: str, holdco: dict[str, int]
) -> None:
    moved = customer_groups.assign_group(store, actor, "ALPHA-3", "OTHERCO")
    assert moved == {
        "customer_code": "ALPHA-3",
        "group_code": "OTHERCO",
        "previous_group_code": "HOLDCO",
        "changed": True,
    }
    assert customer_groups.group_members(store, "HOLDCO")["member_count"] == 2
    assert customer_groups.list_groups(store) == [
        {"group_code": "HOLDCO", "member_count": 2},
        {"group_code": "OTHERCO", "member_count": 1},
    ]
    # The whole history stays in the audit trail.
    assert audit_actions(store, "customer", holdco["ALPHA-3"]) == [
        "customer_group.assigned",
        "customer_group.assigned",
    ]


def test_assign_same_group_is_noop_without_audit(
    store: Store, actor: str, holdco: dict[str, int]
) -> None:
    again = customer_groups.assign_group(store, actor, "ALPHA-1", "HOLDCO")
    assert again["changed"] is False
    assert again["previous_group_code"] == "HOLDCO"
    assert audit_actions(store, "customer", holdco["ALPHA-1"]) == ["customer_group.assigned"]


def test_remove_group_and_noop_remove(store: Store, actor: str, holdco: dict[str, int]) -> None:
    removed = customer_groups.remove_group(store, actor, "ALPHA-1")
    assert removed == {
        "customer_code": "ALPHA-1",
        "group_code": None,
        "previous_group_code": "HOLDCO",
        "changed": True,
    }
    assert customer_groups.customer_group(store, "ALPHA-1")["group_code"] is None
    assert customer_groups.group_members(store, "HOLDCO")["member_count"] == 2

    again = customer_groups.remove_group(store, actor, "ALPHA-1")
    assert again["changed"] is False
    assert audit_actions(store, "customer", holdco["ALPHA-1"]) == [
        "customer_group.assigned",
        "customer_group.removed",
    ]


def test_blocked_customer_can_be_grouped(store: Store, actor: str) -> None:
    insert_customer(store, "BLOCKED-1", blocked=1)
    result = customer_groups.assign_group(store, actor, "BLOCKED-1", "HOLDCO")
    assert result["changed"] is True
    members = customer_groups.group_members(store, "HOLDCO")["members"]
    assert members[0]["blocked"] is True


def test_assign_refusals_write_nothing(store: Store, actor: str, holdco: dict[str, int]) -> None:
    with raises_code(NotFoundError, "customer_not_found"):
        customer_groups.assign_group(store, actor, "NOPE-1", "HOLDCO")
    with raises_code(ValidationError, "bad_code"):
        customer_groups.assign_group(store, actor, "ALPHA-1", "not a code!")
    with raises_code(ValidationError, "blank"):
        customer_groups.assign_group(store, "  ", "ALPHA-1", "HOLDCO")
    with raises_code(NotFoundError, "customer_not_found"):
        customer_groups.remove_group(store, actor, "NOPE-1")
    assert audit_actions(store, "customer", holdco["ALPHA-1"]) == ["customer_group.assigned"]


def test_group_balances_exact_and_reconciled(
    store: Store, actor: str, holdco: dict[str, int]
) -> None:
    result = customer_groups.group_balances(store, "HOLDCO")
    assert result["member_count"] == 3
    assert [(m["customer_code"], m["balance_cents"]) for m in result["members"]] == [
        ("ALPHA-1", 50_000),
        ("ALPHA-2", 60_000),
        ("ALPHA-3", -15_000),
    ]
    # Each member figure is the ledger balance, to the cent.
    for member in result["members"]:
        assert member["balance_cents"] == ledger.customer_balance_cents(
            store, member["customer_code"]
        )
    assert result["total_balance_cents"] == 95_000
    assert result["total_owed_cents"] == 110_000
    assert result["total_in_credit_cents"] == -15_000
    assert result["total_charges_cents"] == 160_000
    assert result["total_payments_cents"] == 65_000
    # Deposit custody is reported, never netted into the balance.
    assert result["total_deposit_held_cents"] == 20_000
    assert result["unreadable_records"] == 0


def test_credit_exposure_against_member_and_group_limits(
    store: Store, actor: str, holdco: dict[str, int]
) -> None:
    result = customer_groups.group_credit_exposure(store, "HOLDCO", 100_000)
    assert result["exposure_cents"] == 110_000
    assert result["total_balance_cents"] == 95_000
    assert result["member_credit_limit_cents"] == 150_000
    assert result["limited_exposure_cents"] == 110_000
    assert result["members_without_limit"] == 1
    assert result["unlimited_exposure_cents"] == 0
    assert result["over_member_limits"] is False
    # ALPHA-2 alone is over its own limit even though the sum is not.
    assert result["members_over_limit"] == ["ALPHA-2"]
    assert result["group_limit_cents"] == 100_000
    assert result["over_group_limit"] is True
    assert result["headroom_cents"] == -10_000
    assert result["utilisation_percent"] == 110.0


def test_credit_exposure_without_group_limit(
    store: Store, actor: str, holdco: dict[str, int]
) -> None:
    result = customer_groups.group_credit_exposure(store, "HOLDCO")
    assert result["group_limit_cents"] is None
    assert result["over_group_limit"] is False
    assert result["headroom_cents"] is None
    assert result["utilisation_percent"] is None

    zero = customer_groups.group_credit_exposure(store, "HOLDCO", 0)
    assert zero["over_group_limit"] is True
    assert zero["headroom_cents"] == -110_000
    assert zero["utilisation_percent"] is None


def test_unlimited_member_exposure_is_separate(store: Store, actor: str) -> None:
    customer_id = insert_customer(store, "FREE-1", credit_limit_cents=0)
    seed_money(store, customer_id, charges_cents=40_000)
    customer_groups.assign_group(store, actor, "FREE-1", "FREEGRP")
    result = customer_groups.group_credit_exposure(store, "FREEGRP")
    assert result["exposure_cents"] == 40_000
    assert result["member_credit_limit_cents"] == 0
    assert result["limited_exposure_cents"] == 0
    assert result["members_without_limit"] == 1
    assert result["unlimited_exposure_cents"] == 40_000
    # No enforced limit exists, so none can be exceeded.
    assert result["over_member_limits"] is False
    assert result["members_over_limit"] == []


def test_unknown_group_is_empty_not_an_error(store: Store, actor: str) -> None:
    members = customer_groups.group_members(store, "GHOST")
    assert members["member_count"] == 0
    assert members["members"] == []
    balances = customer_groups.group_balances(store, "GHOST")
    assert balances["total_balance_cents"] == 0
    assert balances["total_owed_cents"] == 0
    exposure = customer_groups.group_credit_exposure(store, "GHOST", 10_000)
    assert exposure["exposure_cents"] == 0
    assert exposure["over_group_limit"] is False
    assert exposure["headroom_cents"] == 10_000
    assert exposure["utilisation_percent"] == 0.0
    assert customer_groups.list_groups(store) == []


def test_bad_group_limit_refused(store: Store, actor: str, holdco: dict[str, int]) -> None:
    with raises_code(ValidationError, "bad_money"):
        customer_groups.group_credit_exposure(store, "HOLDCO", -1)
    with raises_code(ValidationError, "bad_money"):
        customer_groups.group_credit_exposure(store, "HOLDCO", True)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_money"):
        customer_groups.group_credit_exposure(store, "HOLDCO", 10**30)


def test_corrupt_marker_leaves_customer_groupless_and_counted(
    store: Store, actor: str, holdco: dict[str, int]
) -> None:
    with store.transaction():
        store.audit(actor, "customer_group.assigned", "customer", holdco["ALPHA-1"], "not json")
    lookup = customer_groups.customer_group(store, "ALPHA-1")
    assert lookup["group_code"] is None
    assert lookup["unreadable_records"] == 1
    balances = customer_groups.group_balances(store, "HOLDCO")
    assert balances["member_count"] == 2
    assert balances["unreadable_records"] == 1
    # A fresh assignment through the API recovers the customer.
    customer_groups.assign_group(store, actor, "ALPHA-1", "HOLDCO")
    assert customer_groups.customer_group(store, "ALPHA-1")["group_code"] == "HOLDCO"


def test_reads_write_nothing(store: Store, actor: str, holdco: dict[str, int]) -> None:
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None
    customer_groups.group_members(store, "HOLDCO")
    customer_groups.group_balances(store, "HOLDCO")
    customer_groups.group_credit_exposure(store, "HOLDCO", 100_000)
    customer_groups.list_groups(store)
    customer_groups.customer_group(store, "ALPHA-1")
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert after is not None
    assert after["n"] == before["n"]
