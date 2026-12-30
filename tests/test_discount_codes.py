"""Discount codes: caller registry, exact totals, audit-counted caps."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from conftest import insert_customer
from kitward import discount_codes
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

UTC = timezone.utc
NOW = datetime(2026, 2, 15, 9, 0, tzinfo=UTC)


def make_codes() -> dict[str, dict[str, Any]]:
    return {
        "SAVE10": {"percent": 10, "min_spend_cents": 5000, "max_uses": 100},
        "FLAT25": {"fixed_cents": 2500},
        "FEB20": {
            "percent": 20,
            "valid_from": "2026-02-01T00:00:00Z",
            "expires_at": "2026-03-01T00:00:00Z",
        },
        "ONCE": {"percent": 50, "max_uses": 1},
    }


def seed_customers(store: Store) -> None:
    insert_customer(store, "CUST-1")
    insert_customer(store, "CUST-2")
    insert_customer(store, "CUST-10")


def audit_count(store: Store) -> int:
    row = store.fetch_one(
        "SELECT COUNT(*) AS n FROM audit_log WHERE action = ?",
        (discount_codes.DISCOUNT_ACTION,),
    )
    assert row is not None
    return int(row["n"])


def test_validate_codes_normalises_registry() -> None:
    codes = {
        "save10": {"percent": 10, "min_spend_cents": 5000, "max_uses": 100},
        "FLAT25": {"fixed_cents": 2500, "expires_at": "2026-03-01T02:00:00+02:00"},
    }
    assert discount_codes.validate_codes(codes) == {
        "SAVE10": {
            "code": "SAVE10",
            "kind": "percent",
            "percent": 10,
            "fixed_cents": None,
            "min_spend_cents": 5000,
            "valid_from": None,
            "expires_at": None,
            "max_uses": 100,
        },
        "FLAT25": {
            "code": "FLAT25",
            "kind": "fixed",
            "percent": None,
            "fixed_cents": 2500,
            "min_spend_cents": 0,
            "valid_from": None,
            "expires_at": "2026-03-01T00:00:00Z",
            "max_uses": None,
        },
    }


@pytest.mark.parametrize(
    ("codes", "error_code"),
    [
        ({"A": {"percent": 10, "fixed_cents": 100}}, "bad_discount_code"),
        ({"A": {"min_spend_cents": 100}}, "bad_discount_code"),
        ({"A": {"percent": 0}}, "bad_int"),
        ({"A": {"percent": 91}}, "bad_int"),
        ({"A": {"percent": True}}, "bad_int"),
        ({"A": {"percent": 10.0}}, "bad_int"),
        ({"A": {"fixed_cents": 0}}, "bad_money"),
        ({"A": {"fixed_cents": -500}}, "bad_money"),
        ({"A": {"fixed_cents": True}}, "bad_money"),
        ({"A": {"percent": 10, "min_spend_cents": -1}}, "bad_money"),
        ({"A": {"percent": 10, "max_uses": 0}}, "bad_int"),
        ({"A": {"percent": 10, "max_uses": True}}, "bad_int"),
        ({"A": {"percent": 10, "bogus": 1}}, "unknown_field"),
        ({"A": "percent"}, "bad_discount_code"),
        ({"SAVE 10": {"percent": 10}}, "bad_code"),
        ({"": {"percent": 10}}, "blank"),
        ({"save10": {"percent": 10}, "SAVE10": {"percent": 20}}, "bad_discount_code"),
        (
            {
                "A": {
                    "percent": 10,
                    "valid_from": "2026-03-01T00:00:00Z",
                    "expires_at": "2026-03-01T00:00:00Z",
                }
            },
            "bad_window",
        ),
        (
            {
                "A": {
                    "percent": 10,
                    "valid_from": "2026-03-02T00:00:00Z",
                    "expires_at": "2026-03-01T00:00:00Z",
                }
            },
            "bad_window",
        ),
        ({"A": {"percent": 10, "expires_at": datetime(2026, 3, 1)}}, "bad_time"),
        ({"A": {"percent": 10, "expires_at": "2026-03-01"}}, "bad_time"),
        ({"A": {"percent": 10, "expires_at": 20260301}}, "bad_time"),
    ],
)
def test_invalid_definitions_are_refused(codes: dict[str, Any], error_code: str) -> None:
    with pytest.raises(ValidationError) as caught:
        discount_codes.validate_codes(codes)
    assert caught.value.code == error_code
    assert caught.value.exit_status == 2


def test_registry_must_be_a_mapping() -> None:
    with pytest.raises(ValidationError) as caught:
        discount_codes.validate_codes([("SAVE10", {"percent": 10})])  # type: ignore[arg-type]
    assert caught.value.code == "bad_discount_code"


def test_preview_percent_rounds_exactly() -> None:
    codes = {"TEN": {"percent": 10}, "FIVE": {"percent": 5}}
    priced = discount_codes.preview_discount(codes, "ten", 3333, now=NOW)
    assert priced["code"] == "TEN"
    assert priced["discount_cents"] == 333
    assert priced["total_cents"] == 3000
    # 52.5 rounds half away from zero.
    priced = discount_codes.preview_discount(codes, "FIVE", 1050, now=NOW)
    assert priced["discount_cents"] == 53
    assert priced["total_cents"] == 997


def test_preview_fixed_discount_is_capped_at_the_quote() -> None:
    codes = make_codes()
    priced = discount_codes.preview_discount(codes, "FLAT25", 10000, now=NOW)
    assert (priced["discount_cents"], priced["total_cents"]) == (2500, 7500)
    priced = discount_codes.preview_discount(codes, "FLAT25", 3000, now=NOW)
    assert (priced["discount_cents"], priced["total_cents"]) == (2500, 500)
    priced = discount_codes.preview_discount({"BIG": {"fixed_cents": 5000}}, "BIG", 3000, now=NOW)
    assert (priced["discount_cents"], priced["total_cents"]) == (3000, 0)


def test_min_spend_boundary() -> None:
    codes = make_codes()
    priced = discount_codes.preview_discount(codes, "SAVE10", 5000, now=NOW)
    assert (priced["discount_cents"], priced["total_cents"]) == (500, 4500)
    with pytest.raises(StateError) as caught:
        discount_codes.preview_discount(codes, "SAVE10", 4999, now=NOW)
    assert caught.value.code == "discount_min_spend"
    assert caught.value.exit_status == 1


def test_validity_window_is_half_open() -> None:
    codes = make_codes()
    with pytest.raises(StateError) as caught:
        discount_codes.preview_discount(
            codes, "FEB20", 10000, now=datetime(2026, 1, 31, 23, 59, 59, tzinfo=UTC)
        )
    assert caught.value.code == "discount_not_started"
    priced = discount_codes.preview_discount(
        codes, "FEB20", 10000, now=datetime(2026, 2, 1, tzinfo=UTC)
    )
    assert (priced["discount_cents"], priced["total_cents"]) == (2000, 8000)
    priced = discount_codes.preview_discount(
        codes, "FEB20", 10000, now=datetime(2026, 2, 28, 23, 59, 59, tzinfo=UTC)
    )
    assert priced["total_cents"] == 8000
    with pytest.raises(StateError) as caught:
        discount_codes.preview_discount(codes, "FEB20", 10000, now=datetime(2026, 3, 1, tzinfo=UTC))
    assert caught.value.code == "discount_expired"


def test_unknown_and_malformed_codes() -> None:
    with pytest.raises(NotFoundError) as caught:
        discount_codes.preview_discount(make_codes(), "NOPE", 10000, now=NOW)
    assert caught.value.code == "discount_not_found"
    assert caught.value.exit_status == 1
    with pytest.raises(ValidationError) as caught:
        discount_codes.preview_discount(make_codes(), "!!", 10000, now=NOW)
    assert caught.value.code == "bad_code"


@pytest.mark.parametrize("quoted", [0, -100, True, 10.5, 10**15])
def test_bad_quoted_totals_are_refused(quoted: Any) -> None:
    with pytest.raises(ValidationError) as caught:
        discount_codes.preview_discount(make_codes(), "FLAT25", quoted, now=NOW)
    assert caught.value.code == "bad_money"


def test_bad_evaluation_instants_are_refused() -> None:
    with pytest.raises(ValidationError) as caught:
        discount_codes.preview_discount(make_codes(), "FLAT25", 10000, now=datetime(2026, 2, 15))
    assert caught.value.code == "bad_time"
    with pytest.raises(ValidationError) as caught:
        discount_codes.preview_discount(
            make_codes(),
            "FLAT25",
            10000,
            now="2026-02-15T09:00:00Z",  # type: ignore[arg-type]
        )
    assert caught.value.code == "bad_time"


def test_apply_records_use_and_returns_exact_total(store: Store, actor: str) -> None:
    seed_customers(store)
    result = discount_codes.apply_discount(
        store, actor, "CUST-1", make_codes(), "save10", 10000, now=NOW
    )
    assert result == {
        "code": "SAVE10",
        "kind": "percent",
        "percent": 10,
        "fixed_cents": None,
        "quoted_cents": 10000,
        "discount_cents": 1000,
        "total_cents": 9000,
        "min_spend_cents": 5000,
        "valid_from": None,
        "expires_at": None,
        "evaluated_at": "2026-02-15T09:00:00Z",
        "customer_code": "CUST-1",
        "uses": 1,
        "max_uses": 100,
        "remaining_uses": 99,
    }
    usage = discount_codes.list_usage(store)
    assert len(usage) == 1
    assert usage[0]["actor"] == actor
    assert usage[0]["code"] == "SAVE10"
    assert usage[0]["customer_code"] == "CUST-1"
    assert usage[0]["quoted_cents"] == 10000
    assert usage[0]["discount_cents"] == 1000
    assert usage[0]["total_cents"] == 9000
    assert usage[0]["detail"] == (
        "code SAVE10 customer CUST-1 quoted_cents 10000 discount_cents 1000 total_cents 9000"
    )


def test_apply_unlimited_code_reports_no_remaining(store: Store, actor: str) -> None:
    seed_customers(store)
    result = discount_codes.apply_discount(
        store, actor, "CUST-1", make_codes(), "FLAT25", 10000, now=NOW
    )
    assert result["uses"] == 1
    assert result["max_uses"] is None
    assert result["remaining_uses"] is None


def test_usage_cap_is_global_across_customers(store: Store, actor: str) -> None:
    seed_customers(store)
    codes = {"TWICE": {"percent": 10, "max_uses": 2}}
    first = discount_codes.apply_discount(store, actor, "CUST-1", codes, "TWICE", 10000, now=NOW)
    second = discount_codes.apply_discount(store, actor, "CUST-2", codes, "TWICE", 20000, now=NOW)
    assert (first["remaining_uses"], second["remaining_uses"]) == (1, 0)
    with pytest.raises(ConflictError) as caught:
        discount_codes.apply_discount(store, actor, "CUST-1", codes, "TWICE", 10000, now=NOW)
    assert caught.value.code == "discount_exhausted"
    assert caught.value.exit_status == 1
    assert audit_count(store) == 2


def test_preview_writes_nothing_and_ignores_the_cap(store: Store, actor: str) -> None:
    seed_customers(store)
    codes = make_codes()
    discount_codes.preview_discount(codes, "ONCE", 10000, now=NOW)
    assert audit_count(store) == 0
    discount_codes.apply_discount(store, actor, "CUST-1", codes, "ONCE", 10000, now=NOW)
    priced = discount_codes.preview_discount(codes, "ONCE", 10000, now=NOW)
    assert priced["total_cents"] == 5000
    with pytest.raises(ConflictError):
        discount_codes.apply_discount(store, actor, "CUST-1", codes, "ONCE", 10000, now=NOW)
    assert audit_count(store) == 1


def test_failed_applications_record_nothing(store: Store, actor: str) -> None:
    seed_customers(store)
    codes = make_codes()
    with pytest.raises(StateError):
        discount_codes.apply_discount(
            store, actor, "CUST-1", codes, "FEB20", 10000, now=NOW + timedelta(days=30)
        )
    with pytest.raises(StateError):
        discount_codes.apply_discount(store, actor, "CUST-1", codes, "SAVE10", 4999, now=NOW)
    with pytest.raises(NotFoundError) as caught:
        discount_codes.apply_discount(store, actor, "GHOST", codes, "FLAT25", 10000, now=NOW)
    assert caught.value.code == "not_found"
    with pytest.raises(ValidationError) as caught:
        discount_codes.apply_discount(store, "  ", "CUST-1", codes, "FLAT25", 10000, now=NOW)
    assert caught.value.code == "blank"
    assert audit_count(store) == 0


def test_list_usage_filters_and_limit(store: Store, actor: str) -> None:
    seed_customers(store)
    codes = make_codes()
    discount_codes.apply_discount(store, actor, "CUST-1", codes, "SAVE10", 10000, now=NOW)
    discount_codes.apply_discount(store, actor, "CUST-10", codes, "FLAT25", 10000, now=NOW)
    discount_codes.apply_discount(store, actor, "CUST-1", codes, "FLAT25", 20000, now=NOW)

    assert [row["code"] for row in discount_codes.list_usage(store)] == [
        "SAVE10",
        "FLAT25",
        "FLAT25",
    ]
    by_code = discount_codes.list_usage(store, code="flat25")
    assert [row["total_cents"] for row in by_code] == [7500, 17500]
    by_customer = discount_codes.list_usage(store, customer_code="CUST-1")
    assert [row["code"] for row in by_customer] == ["SAVE10", "FLAT25"]
    assert discount_codes.list_usage(store, customer_code="CUST-10")[0]["code"] == "FLAT25"
    assert len(discount_codes.list_usage(store, limit=2)) == 2
    assert discount_codes.list_usage(store, code="NOPE") == []
    for bad_limit in (0, 1001, True):
        with pytest.raises(ValidationError) as caught:
            discount_codes.list_usage(store, limit=bad_limit)
        assert caught.value.code == "bad_int"


def test_usage_counting_reads_the_audit_marker(store: Store, actor: str) -> None:
    """The documented convention: marker rows are the usage record."""
    seed_customers(store)
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES (?, ?, 'customer', 1, ?, '2026-02-01T00:00:00Z')",
            (
                actor,
                discount_codes.DISCOUNT_ACTION,
                "code ONCE customer CUST-1 quoted_cents 10000 discount_cents 5000 total_cents 5000",
            ),
        )
        conn.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES (?, ?, 'customer', 1, 'garbage', '2026-02-01T00:00:00Z')",
            (actor, discount_codes.DISCOUNT_ACTION),
        )
    with pytest.raises(ConflictError) as caught:
        discount_codes.apply_discount(store, actor, "CUST-1", make_codes(), "ONCE", 10000, now=NOW)
    assert caught.value.code == "discount_exhausted"
    usage = discount_codes.list_usage(store)
    assert usage[0]["code"] == "ONCE"
    assert usage[1]["code"] is None
    assert usage[1]["detail"] == "garbage"
    assert usage[1]["total_cents"] is None
