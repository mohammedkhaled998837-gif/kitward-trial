"""Asset insurance register: exact windows, overlap refusal, expiry."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from conftest import raises_code, seed_fleet
from kitward import insurance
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


def record_gen1(store: Store, **overrides: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "insurer": "Acme Mutual",
        "policy_number": "POL-100",
        "premium_cents": 125000,
        "starts_at": instant("2026-01-01T00:00:00Z"),
        "ends_at": instant("2027-01-01T00:00:00Z"),
        "excess_cents": 50000,
    }
    kwargs.update(overrides)
    return insurance.record_policy(store, ACTOR, "GEN-1", **kwargs)


def test_record_policy_exact_fields(fleet: Store) -> None:
    result = record_gen1(fleet)
    assert result["asset_code"] == "GEN-1"
    assert result["depot_code"] == "NORTH"
    assert result["asset_status"] == "available"
    assert result["insurer"] == "Acme Mutual"
    assert result["policy_number"] == "POL-100"
    assert result["premium_cents"] == 125000
    assert result["excess_cents"] == 50000
    assert result["starts_at"] == "2026-01-01T00:00:00Z"
    assert result["ends_at"] == "2027-01-01T00:00:00Z"
    assert result["recorded_by"] == ACTOR
    assert result["audit_id"] > 0


def test_record_accepts_iso_text_and_offsets(fleet: Store) -> None:
    result = record_gen1(
        fleet, starts_at="2026-01-01T02:00:00+02:00", ends_at="2027-01-01T00:00:00Z"
    )
    assert result["starts_at"] == "2026-01-01T00:00:00Z"
    assert result["ends_at"] == "2027-01-01T00:00:00Z"


def test_overlapping_policy_refused_and_writes_nothing(fleet: Store) -> None:
    record_gen1(fleet)
    before = audit_count(fleet)
    overlaps = [
        # Starts inside, ends after.
        ("2026-06-01T00:00:00Z", "2027-06-01T00:00:00Z"),
        # Wholly inside.
        ("2026-03-01T00:00:00Z", "2026-04-01T00:00:00Z"),
        # Wholly containing.
        ("2025-01-01T00:00:00Z", "2028-01-01T00:00:00Z"),
        # Identical window, different insurer.
        ("2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z"),
        # One second of overlap at the end.
        ("2026-12-31T23:59:59Z", "2027-12-31T00:00:00Z"),
    ]
    for starts, ends in overlaps:
        with raises_code(ConflictError, "insurance_overlap"):
            record_gen1(
                fleet,
                insurer="Other Co",
                policy_number="POL-200",
                starts_at=instant(starts),
                ends_at=instant(ends),
            )
    assert audit_count(fleet) == before


def test_touching_renewal_and_other_asset_allowed(fleet: Store) -> None:
    record_gen1(fleet)
    renewal = record_gen1(
        fleet,
        policy_number="POL-101",
        starts_at=instant("2027-01-01T00:00:00Z"),
        ends_at=instant("2028-01-01T00:00:00Z"),
    )
    assert renewal["starts_at"] == "2027-01-01T00:00:00Z"
    # The same fleet policy number may cover another asset in the
    # same window; overlap is judged per asset.
    other = insurance.record_policy(
        fleet,
        ACTOR,
        "GEN-2",
        "Acme Mutual",
        "POL-100",
        90000,
        instant("2026-01-01T00:00:00Z"),
        instant("2027-01-01T00:00:00Z"),
        25000,
    )
    assert other["asset_code"] == "GEN-2"
    assert other["premium_cents"] == 90000


def test_coverage_check_half_open_boundaries(fleet: Store) -> None:
    record_gen1(fleet)
    record_gen1(
        fleet,
        policy_number="POL-101",
        starts_at=instant("2027-06-01T00:00:00Z"),
        ends_at=instant("2028-06-01T00:00:00Z"),
    )
    at_start = insurance.coverage_check(fleet, "GEN-1", instant("2026-01-01T00:00:00Z"))
    assert at_start["covered"] is True
    assert at_start["policy"]["policy_number"] == "POL-100"
    assert at_start["policy"]["state"] == "active"
    assert at_start["next_policy_starts_at"] == "2027-06-01T00:00:00Z"

    last_second = insurance.coverage_check(fleet, "GEN-1", instant("2026-12-31T23:59:59Z"))
    assert last_second["covered"] is True

    at_end = insurance.coverage_check(fleet, "GEN-1", instant("2027-01-01T00:00:00Z"))
    assert at_end["covered"] is False
    assert at_end["policy"] is None
    assert at_end["next_policy_starts_at"] == "2027-06-01T00:00:00Z"

    before = insurance.coverage_check(fleet, "GEN-1", instant("2025-12-31T23:59:59Z"))
    assert before["covered"] is False
    assert before["next_policy_starts_at"] == "2026-01-01T00:00:00Z"

    after = insurance.coverage_check(fleet, "GEN-1", instant("2028-06-01T00:00:00Z"))
    assert after["covered"] is False
    assert after["next_policy_starts_at"] is None


def test_coverage_check_uninsured_asset(fleet: Store) -> None:
    result = insurance.coverage_check(fleet, "SAW-1", instant("2026-06-01T00:00:00Z"))
    assert result["covered"] is False
    assert result["policy"] is None
    assert result["next_policy_starts_at"] is None
    assert result["asset_status"] == "available"


def test_list_policies_states_and_order(fleet: Store) -> None:
    record_gen1(
        fleet,
        policy_number="POL-101",
        starts_at=instant("2027-01-01T00:00:00Z"),
        ends_at=instant("2028-01-01T00:00:00Z"),
    )
    record_gen1(fleet)
    insurance.record_policy(
        fleet,
        ACTOR,
        "DRILL-1",
        "Acme Mutual",
        "POL-300",
        10000,
        instant("2025-01-01T00:00:00Z"),
        instant("2026-01-01T00:00:00Z"),
        5000,
    )
    result = insurance.list_policies(fleet, as_of=instant("2026-06-01T00:00:00Z"))
    assert result["as_of"] == "2026-06-01T00:00:00Z"
    assert result["unreadable_records"] == 0
    seen = [(p["asset_code"], p["policy_number"], p["state"]) for p in result["policies"]]
    assert seen == [
        ("DRILL-1", "POL-300", "expired"),
        ("GEN-1", "POL-100", "active"),
        ("GEN-1", "POL-101", "upcoming"),
    ]
    only_gen1 = insurance.list_policies(fleet, "GEN-1", as_of=instant("2026-06-01T00:00:00Z"))
    assert [p["policy_number"] for p in only_gen1["policies"]] == ["POL-100", "POL-101"]


def test_expiring_policies_exact_horizon(fleet: Store) -> None:
    record_gen1(fleet)  # ends 2027-01-01
    insurance.record_policy(
        fleet,
        ACTOR,
        "GEN-2",
        "Acme Mutual",
        "POL-200",
        90000,
        instant("2026-01-01T00:00:00Z"),
        instant("2026-12-02T00:00:00Z"),
        25000,
    )
    insurance.record_policy(
        fleet,
        ACTOR,
        "DRILL-1",
        "Acme Mutual",
        "POL-300",
        10000,
        instant("2026-01-01T00:00:00Z"),
        instant("2026-11-01T00:00:00Z"),
        5000,
    )
    # At 2026-12-01: DRILL-1 already expired, GEN-2 ends in exactly
    # one day, GEN-1 in exactly 31 days.
    result = insurance.expiring_policies(fleet, instant("2026-12-01T00:00:00Z"), 31)
    assert result["within_days"] == 31
    seen = [
        (p["asset_code"], p["days_remaining"], p["seconds_remaining"]) for p in result["policies"]
    ]
    assert seen == [("GEN-2", 1, 86400), ("GEN-1", 31, 31 * 86400)]

    # One day less of horizon drops GEN-1; zero days catches nothing
    # still in force.
    narrower = insurance.expiring_policies(fleet, instant("2026-12-01T00:00:00Z"), 30)
    assert [p["asset_code"] for p in narrower["policies"]] == ["GEN-2"]
    none = insurance.expiring_policies(fleet, instant("2026-12-01T00:00:00Z"), 0)
    assert none["policies"] == []

    # A policy not yet started is upcoming, not expiring, even when
    # its end falls inside the horizon.
    record_gen1(
        fleet,
        policy_number="POL-101",
        starts_at=instant("2027-01-01T00:00:00Z"),
        ends_at=instant("2027-01-15T00:00:00Z"),
    )
    again = insurance.expiring_policies(fleet, instant("2026-12-01T00:00:00Z"), 60)
    assert [p["policy_number"] for p in again["policies"]] == ["POL-200", "POL-100"]


def test_expiring_partial_day_remaining_is_exact(fleet: Store) -> None:
    record_gen1(fleet)
    result = insurance.expiring_policies(fleet, instant("2026-12-31T12:00:00Z"), 1)
    assert len(result["policies"]) == 1
    assert result["policies"][0]["days_remaining"] == 0
    assert result["policies"][0]["seconds_remaining"] == 43200


def test_unknown_asset_refused_everywhere(fleet: Store) -> None:
    with raises_code(NotFoundError, "asset_not_found"):
        insurance.record_policy(
            fleet,
            ACTOR,
            "NOPE-1",
            "Acme Mutual",
            "POL-1",
            100,
            instant("2026-01-01T00:00:00Z"),
            instant("2027-01-01T00:00:00Z"),
            0,
        )
    with raises_code(NotFoundError, "asset_not_found"):
        insurance.list_policies(fleet, "NOPE-1")
    with raises_code(NotFoundError, "asset_not_found"):
        insurance.coverage_check(fleet, "NOPE-1", instant("2026-06-01T00:00:00Z"))


def test_bad_inputs_refused_and_write_nothing(fleet: Store) -> None:
    before = audit_count(fleet)
    cases: list[tuple[dict[str, Any], str]] = [
        ({"insurer": "  "}, "blank"),
        ({"policy_number": ""}, "blank"),
        ({"premium_cents": -1}, "bad_money"),
        ({"premium_cents": 10**30}, "bad_money"),
        ({"premium_cents": True}, "bad_money"),
        ({"excess_cents": -500}, "bad_money"),
        ({"excess_cents": 12.5}, "bad_money"),
        ({"starts_at": datetime(2026, 1, 1)}, "bad_time"),  # naive
        ({"starts_at": "2026-01-01"}, "bad_time"),  # no offset
        ({"starts_at": instant("2026-01-01T00:00:00Z").replace(microsecond=1)}, "bad_time"),
        ({"ends_at": instant("2026-01-01T00:00:00Z")}, "bad_window"),  # zero length
        ({"ends_at": instant("2025-01-01T00:00:00Z")}, "bad_window"),  # reversed
    ]
    for overrides, code in cases:
        with raises_code(ValidationError, code):
            record_gen1(fleet, **overrides)
    with raises_code(ValidationError, "blank"):
        insurance.record_policy(
            fleet,
            " ",
            "GEN-1",
            "Acme Mutual",
            "POL-100",
            100,
            instant("2026-01-01T00:00:00Z"),
            instant("2027-01-01T00:00:00Z"),
            0,
        )
    assert audit_count(fleet) == before


def test_expiring_bad_horizon_refused(fleet: Store) -> None:
    for bad in (-1, 3651, True, 1.5):
        with raises_code(ValidationError, "bad_int"):
            insurance.expiring_policies(fleet, instant("2026-12-01T00:00:00Z"), bad)  # type: ignore[arg-type]


def test_zero_premium_and_excess_allowed(fleet: Store) -> None:
    result = record_gen1(fleet, premium_cents=0, excess_cents=0)
    assert result["premium_cents"] == 0
    assert result["excess_cents"] == 0


def corrupt_marker(store: Store, asset_id: int, detail: str) -> None:
    with store.transaction():
        store.audit(ACTOR, insurance.POLICY_ACTION, "asset", asset_id, detail)


def test_unreadable_marker_counted_and_refuses_guesses(fleet: Store) -> None:
    record_gen1(fleet)
    corrupt_marker(fleet, 1, "not json at all")
    corrupt_marker(fleet, 2, '{"insurer": "Acme"}')  # missing fields

    listed = insurance.list_policies(fleet, as_of=instant("2026-06-01T00:00:00Z"))
    assert listed["unreadable_records"] == 2
    assert [p["policy_number"] for p in listed["policies"]] == ["POL-100"]

    expiring = insurance.expiring_policies(fleet, instant("2026-12-01T00:00:00Z"), 31)
    assert expiring["unreadable_records"] == 2
    assert [p["asset_code"] for p in expiring["policies"]] == ["GEN-1"]

    # Recording or checking cover for a corrupt asset refuses rather
    # than risk a hidden overlap or a false covered answer; other
    # assets are unaffected.
    with raises_code(StateError, "insurance_record_corrupt"):
        record_gen1(
            fleet,
            policy_number="POL-101",
            starts_at=instant("2027-01-01T00:00:00Z"),
            ends_at=instant("2028-01-01T00:00:00Z"),
        )
    with raises_code(StateError, "insurance_record_corrupt"):
        insurance.coverage_check(fleet, "GEN-1", instant("2026-06-01T00:00:00Z"))
    clean = insurance.coverage_check(fleet, "SAW-1", instant("2026-06-01T00:00:00Z"))
    assert clean["covered"] is False
