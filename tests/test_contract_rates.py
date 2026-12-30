"""Long-term contract rates: exact windows, overlap, preview, expiry."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from conftest import insert_asset, insert_category, raises_code, seed_fleet, set_asset_status
from kitward import contract_rates
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

UTC = timezone.utc
ACTOR = "tester"


def instant(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


@pytest.fixture()
def fleet(store: Store) -> Store:
    seed_fleet(store)
    return store


def audit_count(store: Store) -> int:
    row = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert row is not None
    return int(row["n"])


def record(store: Store, **overrides: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "customer_code": "CUST-1",
        "category_code": "POWER",
        "starts_at": instant("2026-01-01T00:00:00Z"),
        "ends_at": instant("2027-01-01T00:00:00Z"),
        "percent": 10,
    }
    kwargs.update(overrides)
    return contract_rates.record_contract(store, ACTOR, **kwargs)


def test_record_percent_contract_exact_fields(fleet: Store) -> None:
    result = record(fleet, reference="AGR-2026-01", note="Framework agreement")
    assert result["customer_code"] == "CUST-1"
    assert result["customer_name"] == "Alpha Builders"
    assert result["customer_blocked"] is False
    assert result["category_code"] == "POWER"
    assert result["kind"] == "percent"
    assert result["percent"] == 10
    assert result["daily_rate_cents"] is None
    assert result["reference"] == "AGR-2026-01"
    assert result["note"] == "Framework agreement"
    assert result["starts_at"] == "2026-01-01T00:00:00Z"
    assert result["ends_at"] == "2027-01-01T00:00:00Z"
    assert result["recorded_by"] == ACTOR
    assert result["audit_id"] > 0
    assert audit_count(fleet) == 1


def test_record_fixed_contract_and_touching_renewal(fleet: Store) -> None:
    first = record(
        fleet,
        percent=None,
        daily_rate_cents=8000,
        starts_at="2026-01-01T02:00:00+02:00",
        ends_at=instant("2026-07-01T00:00:00Z"),
    )
    assert first["kind"] == "fixed_daily"
    assert first["percent"] is None
    assert first["daily_rate_cents"] == 8000
    assert first["starts_at"] == "2026-01-01T00:00:00Z"
    renewal = record(
        fleet,
        percent=15,
        starts_at=instant("2026-07-01T00:00:00Z"),
        ends_at=instant("2027-01-01T00:00:00Z"),
    )
    assert renewal["percent"] == 15
    listed = contract_rates.list_contracts(fleet, as_of=instant("2026-07-01T00:00:00Z"))
    assert listed["count"] == 2
    assert [c["state"] for c in listed["contracts"]] == ["expired", "active"]


def test_overlapping_contract_refused_and_writes_nothing(fleet: Store) -> None:
    record(fleet)
    before = audit_count(fleet)
    overlaps = [
        ("2026-06-01T00:00:00Z", "2027-06-01T00:00:00Z"),
        ("2026-03-01T00:00:00Z", "2026-04-01T00:00:00Z"),
        ("2025-01-01T00:00:00Z", "2028-01-01T00:00:00Z"),
        ("2025-06-01T00:00:00Z", "2026-06-01T00:00:00Z"),
    ]
    for starts, ends in overlaps:
        with raises_code(ConflictError, "contract_overlap"):
            record(fleet, starts_at=instant(starts), ends_at=instant(ends))
    assert audit_count(fleet) == before
    # Another category and another customer overlap freely.
    insert_category(fleet, "TOOLS")
    record(fleet, category_code="TOOLS")
    record(fleet, customer_code="CUST-2")
    assert contract_rates.list_contracts(fleet)["count"] == 3


def test_record_refusal_matrix_writes_nothing(fleet: Store) -> None:
    before = audit_count(fleet)
    cases: list[tuple[dict[str, Any], type[Exception], str]] = [
        ({"percent": 10, "daily_rate_cents": 8000}, ValidationError, "bad_contract"),
        ({"percent": None}, ValidationError, "bad_contract"),
        ({"percent": 0}, ValidationError, "bad_int"),
        ({"percent": 91}, ValidationError, "bad_int"),
        ({"percent": True}, ValidationError, "bad_int"),
        ({"percent": None, "daily_rate_cents": -1}, ValidationError, "bad_money"),
        ({"percent": None, "daily_rate_cents": 10**30}, ValidationError, "bad_money"),
        ({"customer_code": "NOPE"}, NotFoundError, "customer_not_found"),
        ({"category_code": "NOPE"}, NotFoundError, "category_not_found"),
        (
            {
                "starts_at": instant("2027-01-01T00:00:00Z"),
                "ends_at": instant("2026-01-01T00:00:00Z"),
            },
            ValidationError,
            "bad_window",
        ),
        ({"starts_at": "2026-01-01T00:00:00.500Z"}, ValidationError, "bad_time"),
        ({"starts_at": datetime(2026, 1, 1)}, ValidationError, "bad_time"),
    ]
    for overrides, error, code in cases:
        with raises_code(error, code):
            record(fleet, **overrides)
    with raises_code(ValidationError, "blank"):
        contract_rates.record_contract(
            fleet,
            "  ",
            "CUST-1",
            "POWER",
            instant("2026-01-01T00:00:00Z"),
            instant("2027-01-01T00:00:00Z"),
            percent=10,
        )
    assert audit_count(fleet) == before


def test_list_filters_and_states(fleet: Store) -> None:
    record(fleet)
    insert_category(fleet, "TOOLS")
    record(
        fleet,
        category_code="TOOLS",
        starts_at=instant("2027-06-01T00:00:00Z"),
        ends_at=instant("2028-06-01T00:00:00Z"),
    )
    record(fleet, customer_code="CUST-2", percent=20)
    as_of = instant("2026-06-01T00:00:00Z")
    listed = contract_rates.list_contracts(fleet, as_of=as_of)
    assert listed["as_of"] == "2026-06-01T00:00:00Z"
    assert listed["count"] == 3
    assert listed["unreadable_records"] == 0
    assert [(c["customer_code"], c["category_code"], c["state"]) for c in listed["contracts"]] == [
        ("CUST-1", "POWER", "active"),
        ("CUST-1", "TOOLS", "upcoming"),
        ("CUST-2", "POWER", "active"),
    ]
    only_tools = contract_rates.list_contracts(fleet, category_code="TOOLS", as_of=as_of)
    assert [c["category_code"] for c in only_tools["contracts"]] == ["TOOLS"]
    only_cust2 = contract_rates.list_contracts(fleet, customer_code="CUST-2", as_of=as_of)
    assert [c["percent"] for c in only_cust2["contracts"]] == [20]
    with raises_code(NotFoundError, "customer_not_found"):
        contract_rates.list_contracts(fleet, customer_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        contract_rates.list_contracts(fleet, category_code="NOPE")
    # Half-open boundaries: active at the start instant, expired at the end.
    at_start = contract_rates.list_contracts(
        fleet, customer_code="CUST-2", as_of=instant("2026-01-01T00:00:00Z")
    )
    assert at_start["contracts"][0]["state"] == "active"
    at_end = contract_rates.list_contracts(
        fleet, customer_code="CUST-2", as_of=instant("2027-01-01T00:00:00Z")
    )
    assert at_end["contracts"][0]["state"] == "expired"


def test_expiring_contracts_exact_warnings(fleet: Store) -> None:
    record(fleet, ends_at=instant("2026-03-01T00:00:00Z"), reference="AGR-1")
    record(
        fleet,
        starts_at=instant("2026-03-01T00:00:00Z"),
        ends_at=instant("2027-03-01T00:00:00Z"),
        percent=12,
        reference="AGR-2",
    )
    record(fleet, customer_code="CUST-2", ends_at=instant("2026-02-20T00:00:00Z"))
    insert_category(fleet, "TOOLS")
    # Upcoming and already-expired contracts are not expiring warnings.
    record(
        fleet,
        category_code="TOOLS",
        starts_at=instant("2026-03-10T00:00:00Z"),
        ends_at=instant("2026-03-20T00:00:00Z"),
    )
    record(
        fleet,
        customer_code="CUST-2",
        category_code="TOOLS",
        starts_at=instant("2025-01-01T00:00:00Z"),
        ends_at=instant("2026-01-15T00:00:00Z"),
    )
    result = contract_rates.expiring_contracts(
        fleet, within_days=30, as_of=instant("2026-02-02T09:00:00Z")
    )
    assert result["count"] == 2
    assert result["unrenewed_count"] == 1
    first, second = result["contracts"]
    assert first["customer_code"] == "CUST-2"
    assert first["ends_at"] == "2026-02-20T00:00:00Z"
    assert first["days_remaining"] == 17
    assert first["seconds_remaining"] == 17 * 86400 + 15 * 3600
    assert first["renewal_recorded"] is False
    assert second["customer_code"] == "CUST-1"
    assert second["reference"] == "AGR-1"
    assert second["days_remaining"] == 26
    assert second["seconds_remaining"] == 26 * 86400 + 15 * 3600
    assert second["renewal_recorded"] is True
    # Ending exactly at the horizon is included; one day less excludes it.
    horizon = contract_rates.expiring_contracts(
        fleet, within_days=27, as_of=instant("2026-02-02T00:00:00Z")
    )
    assert [c["ends_at"] for c in horizon["contracts"]] == [
        "2026-02-20T00:00:00Z",
        "2026-03-01T00:00:00Z",
    ]
    shorter = contract_rates.expiring_contracts(
        fleet, within_days=26, as_of=instant("2026-02-02T00:00:00Z")
    )
    assert [c["ends_at"] for c in shorter["contracts"]] == ["2026-02-20T00:00:00Z"]
    for bad in (-1, 3651, True):
        with raises_code(ValidationError, "bad_int"):
            contract_rates.expiring_contracts(fleet, within_days=bad)  # type: ignore[arg-type]


def test_preview_percent_fully_covered_exact(fleet: Store) -> None:
    record(fleet)
    before = audit_count(fleet)
    result = contract_rates.price_preview(
        fleet,
        "CUST-1",
        ["GEN-1", "DRILL-1"],
        instant("2026-02-02T09:00:00Z"),
        instant("2026-02-06T09:00:00Z"),
    )
    assert audit_count(fleet) == before  # a preview writes nothing
    assert result["customer_blocked"] is False
    assert result["days"] == 4
    assert result["fully_covered"] is True
    assert result["standard_rental_cents"] == 56000
    assert result["contract_rental_cents"] == 50400
    assert result["saving_cents"] == 5600
    assert result["deposit_cents"] == 70000
    assert result["standard_upfront_cents"] == 126000
    assert result["contract_upfront_cents"] == 120400
    drill, gen = result["lines"]
    assert drill["asset_code"] == "DRILL-1"
    assert drill["contract_days"] == 4
    assert drill["standard_days"] == 0
    assert drill["standard_cents"] == 16000
    assert drill["contract_cents"] == 14400
    assert drill["contracts"][0]["contract_daily_rate_cents"] == 3600
    assert drill["contracts"][0]["days"] == 4
    assert gen["asset_code"] == "GEN-1"
    assert gen["standard_cents"] == 40000
    assert gen["contract_cents"] == 36000
    assert gen["saving_cents"] == 4000


def test_preview_straddling_expiry_splits_exactly(fleet: Store) -> None:
    record(fleet, ends_at=instant("2026-02-04T09:00:00Z"))
    result = contract_rates.price_preview(
        fleet,
        "CUST-1",
        ["GEN-1"],
        instant("2026-02-02T09:00:00Z"),
        instant("2026-02-06T09:00:00Z"),
    )
    # Block starts Feb 2 and Feb 3 are inside; Feb 4 starts exactly at
    # the expiry instant and Feb 5 after it, so both price at standard.
    assert result["days"] == 4
    assert result["fully_covered"] is False
    line = result["lines"][0]
    assert line["contract_days"] == 2
    assert line["standard_days"] == 2
    assert line["standard_cents"] == 40000
    assert line["contract_cents"] == 2 * 9000 + 2 * 10000
    assert result["saving_cents"] == 2000


def test_preview_renewal_chain_applies_each_contract(fleet: Store) -> None:
    record(fleet, ends_at=instant("2026-02-04T09:00:00Z"), reference="AGR-1")
    record(
        fleet,
        starts_at=instant("2026-02-04T09:00:00Z"),
        percent=20,
        reference="AGR-2",
    )
    result = contract_rates.price_preview(
        fleet,
        "CUST-1",
        ["GEN-1"],
        instant("2026-02-02T09:00:00Z"),
        instant("2026-02-06T09:00:00Z"),
    )
    line = result["lines"][0]
    assert line["contract_days"] == 4
    assert line["contract_cents"] == 2 * 9000 + 2 * 8000
    assert [(c["reference"], c["days"]) for c in line["contracts"]] == [
        ("AGR-1", 2),
        ("AGR-2", 2),
    ]
    assert result["saving_cents"] == 6000


def test_preview_fixed_above_standard_and_uncovered_category(fleet: Store) -> None:
    record(fleet, percent=None, daily_rate_cents=12000)
    tools_id = insert_category(fleet, "TOOLS")
    insert_asset(fleet, "MIX-1", 1, tools_id, daily_rate_cents=5000, deposit_cents=10000)
    result = contract_rates.price_preview(
        fleet,
        "CUST-1",
        ["GEN-1", "MIX-1"],
        instant("2026-02-02T09:00:00Z"),
        instant("2026-02-04T09:00:00Z"),
    )
    assert result["standard_rental_cents"] == 30000
    assert result["contract_rental_cents"] == 34000
    assert result["saving_cents"] == -4000
    assert result["deposit_cents"] == 60000
    gen, mix = result["lines"]
    assert gen["contract_cents"] == 24000
    assert gen["saving_cents"] == -4000
    assert mix["category_code"] == "TOOLS"
    assert mix["contract_days"] == 0
    assert mix["standard_days"] == 2
    assert mix["contracts"] == []
    assert mix["contract_cents"] == 10000


def test_preview_percent_rounds_per_day(fleet: Store) -> None:
    record(fleet, percent=20)
    insert_asset(fleet, "ODD-1", 1, 1, daily_rate_cents=9999, deposit_cents=10000)
    result = contract_rates.price_preview(
        fleet,
        "CUST-1",
        ["ODD-1"],
        instant("2026-02-02T09:00:00Z"),
        instant("2026-02-05T09:00:00Z"),
    )
    # 20% of 9999 is 1999.8, rounded half away from zero to 2000 a day.
    line = result["lines"][0]
    assert line["contracts"][0]["contract_daily_rate_cents"] == 7999
    assert line["standard_cents"] == 29997
    assert line["contract_cents"] == 23997
    assert result["saving_cents"] == 6000


def test_preview_grace_day_judged_by_block_start(fleet: Store) -> None:
    record(fleet, ends_at=instant("2026-02-03T00:00:00Z"))
    result = contract_rates.price_preview(
        fleet,
        "CUST-1",
        ["GEN-1"],
        instant("2026-02-02T09:00:00Z"),
        instant("2026-02-03T11:00:00Z"),  # 26 hours: one billable day
    )
    assert result["days"] == 1
    assert result["lines"][0]["contract_days"] == 1
    assert result["contract_rental_cents"] == 9000


def test_preview_no_contract_prices_at_standard(fleet: Store) -> None:
    result = contract_rates.price_preview(
        fleet,
        "CUST-2",
        ["GEN-1"],
        instant("2026-02-02T09:00:00Z"),
        instant("2026-02-04T09:00:00Z"),
    )
    assert result["standard_rental_cents"] == 20000
    assert result["contract_rental_cents"] == 20000
    assert result["saving_cents"] == 0
    assert result["fully_covered"] is False


def test_preview_blocked_customer_flagged(fleet: Store) -> None:
    record(fleet, customer_code="CUST-BAD")
    result = contract_rates.price_preview(
        fleet,
        "CUST-BAD",
        ["GEN-1"],
        instant("2026-02-02T09:00:00Z"),
        instant("2026-02-03T09:00:00Z"),
    )
    assert result["customer_blocked"] is True
    assert result["contract_rental_cents"] == 9000


def test_preview_refusals(fleet: Store) -> None:
    record(fleet)
    starts = instant("2026-02-02T09:00:00Z")
    ends = instant("2026-02-04T09:00:00Z")
    with raises_code(NotFoundError, "customer_not_found"):
        contract_rates.price_preview(fleet, "NOPE", ["GEN-1"], starts, ends)
    with raises_code(NotFoundError, "not_found"):
        contract_rates.price_preview(fleet, "CUST-1", ["NOPE"], starts, ends)
    with raises_code(ValidationError, "duplicate_asset"):
        contract_rates.price_preview(fleet, "CUST-1", ["GEN-1", "GEN-1"], starts, ends)
    with raises_code(ValidationError, "empty_selection"):
        contract_rates.price_preview(fleet, "CUST-1", [], starts, ends)
    with raises_code(ValidationError, "bad_code"):
        contract_rates.price_preview(fleet, "CUST-1", "GEN-1", starts, ends)  # type: ignore[arg-type]
    set_asset_status(fleet, "GEN-1", "retired")
    with raises_code(StateError, "asset_unavailable"):
        contract_rates.price_preview(fleet, "CUST-1", ["GEN-1"], starts, ends)


def test_corrupt_marker_counted_and_refuses_guesses(fleet: Store) -> None:
    record(fleet)
    with fleet.transaction() as conn:
        conn.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES ('tester', ?, 'customer', 1, 'not json', '2026-01-02T00:00:00Z')",
            (contract_rates.CONTRACT_ACTION,),
        )
        conn.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES ('tester', ?, 'customer', 2, ?, '2026-01-02T00:00:00Z')",
            (
                contract_rates.CONTRACT_ACTION,
                '{"category_code": "POWER", "kind": "percent", "percent": 500,'
                ' "daily_rate_cents": null, "reference": "", "note": "",'
                ' "starts_at": "2026-01-01T00:00:00Z",'
                ' "ends_at": "2027-01-01T00:00:00Z"}',
            ),
        )
    listed = contract_rates.list_contracts(fleet)
    assert listed["count"] == 1
    assert listed["unreadable_records"] == 2
    before = audit_count(fleet)
    with raises_code(StateError, "contract_record_corrupt"):
        record(
            fleet,
            starts_at=instant("2027-01-01T00:00:00Z"),
            ends_at=instant("2028-01-01T00:00:00Z"),
        )
    with raises_code(StateError, "contract_record_corrupt"):
        contract_rates.price_preview(
            fleet,
            "CUST-1",
            ["GEN-1"],
            instant("2026-02-02T09:00:00Z"),
            instant("2026-02-03T09:00:00Z"),
        )
    assert audit_count(fleet) == before
