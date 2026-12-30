"""Rate-change history: exact timelines reconstructed from audit markers."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest

from conftest import raises_code, seed_registry_fleet, set_asset_status
from kitward import price_history, registry
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.store import Store

UTC = timezone.utc
REGISTERED = "2026-01-01T00:00:00Z"
MARCH = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)
JUNE = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


@pytest.fixture()
def fleet(store: Store, actor: str) -> Store:
    """GEN-1 at 100.00/day, registered 2026-01-01 for a fixed timeline."""
    seed_registry_fleet(store, actor, ["GEN-1", "GEN-2"])
    with store.transaction() as conn:
        conn.execute("UPDATE assets SET created_at = ?", (REGISTERED,))
    return store


def audit_count(store: Store) -> int:
    row = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert row is not None
    return int(row["n"])


def two_changes(store: Store, actor: str) -> None:
    price_history.record_rate_change(store, actor, "GEN-1", 12000, "spring uplift", at=MARCH)
    price_history.record_rate_change(store, actor, "GEN-1", 9000, "quiet season", at=JUNE)


def test_record_change_updates_register_and_marker_together(fleet: Store, actor: str) -> None:
    result = price_history.record_rate_change(
        fleet, actor, "GEN-1", 12000, "spring uplift", at=MARCH
    )
    assert result["asset_code"] == "GEN-1"
    assert result["old_daily_rate_cents"] == 10000
    assert result["new_daily_rate_cents"] == 12000
    assert result["delta_cents"] == 2000
    assert result["reason"] == "spring uplift"
    assert result["changed_at"] == "2026-03-01T09:00:00Z"
    assert result["current_daily_rate_cents"] == 12000
    assert registry.get_asset(fleet, "GEN-1")["daily_rate_cents"] == 12000
    marker = fleet.fetch_one(
        "SELECT actor, action, entity FROM audit_log WHERE id = ?", (result["id"],)
    )
    assert marker == {"actor": actor, "action": "asset.rate_change", "entity": "asset"}


def test_history_tiles_the_whole_life_exactly(fleet: Store, actor: str) -> None:
    two_changes(fleet, actor)
    history = price_history.rate_history(fleet, "GEN-1")
    assert history["registered_at"] == REGISTERED
    assert history["initial_daily_rate_cents"] == 10000
    assert history["current_daily_rate_cents"] == 9000
    assert history["consistent"] is True
    assert history["change_count"] == 2
    assert [
        (c["old_daily_rate_cents"], c["new_daily_rate_cents"], c["delta_cents"], c["reason"])
        for c in history["changes"]
    ] == [(10000, 12000, 2000, "spring uplift"), (12000, 9000, -3000, "quiet season")]
    assert [
        (p["daily_rate_cents"], p["effective_from"], p["effective_until"], p["source"])
        for p in history["periods"]
    ] == [
        (10000, REGISTERED, "2026-03-01T09:00:00Z", "initial"),
        (12000, "2026-03-01T09:00:00Z", "2026-06-01T09:00:00Z", "rate_change"),
        (9000, "2026-06-01T09:00:00Z", None, "rate_change"),
    ]


def test_history_without_changes_is_the_initial_rate(fleet: Store) -> None:
    history = price_history.rate_history(fleet, "GEN-2")
    assert history["initial_daily_rate_cents"] == 15000
    assert history["current_daily_rate_cents"] == 15000
    assert history["consistent"] is True
    assert history["changes"] == []
    assert history["periods"] == [
        {
            "daily_rate_cents": 15000,
            "effective_from": REGISTERED,
            "effective_until": None,
            "source": "initial",
            "change_id": None,
        }
    ]


@pytest.mark.parametrize(
    ("at", "expected_cents", "expected_source"),
    [
        (REGISTERED, 10000, "initial"),
        ("2026-03-01T08:59:59Z", 10000, "initial"),
        ("2026-03-01T09:00:00Z", 12000, "rate_change"),
        ("2026-05-31T23:59:59Z", 12000, "rate_change"),
        ("2026-06-01T09:00:00Z", 9000, "rate_change"),
        ("2027-01-01T00:00:00Z", 9000, "rate_change"),
    ],
)
def test_rate_at_boundaries_are_exact(
    fleet: Store, actor: str, at: str, expected_cents: int, expected_source: str
) -> None:
    two_changes(fleet, actor)
    answer = price_history.rate_at(fleet, "GEN-1", at)
    assert answer["daily_rate_cents"] == expected_cents
    assert answer["source"] == expected_source
    assert answer["at"] == at


def test_rate_at_accepts_offset_datetimes(fleet: Store, actor: str) -> None:
    two_changes(fleet, actor)
    # 11:00 at +02:00 is the March change instant, 09:00 UTC.
    answer = price_history.rate_at(fleet, "GEN-1", "2026-03-01T11:00:00+02:00")
    assert answer["daily_rate_cents"] == 12000
    assert answer["at"] == "2026-03-01T09:00:00Z"


def test_two_changes_at_one_instant_resolve_to_the_later(fleet: Store, actor: str) -> None:
    price_history.record_rate_change(fleet, actor, "GEN-1", 12000, "first", at=MARCH)
    price_history.record_rate_change(fleet, actor, "GEN-1", 11000, "correction", at=MARCH)
    assert price_history.rate_at(fleet, "GEN-1", MARCH)["daily_rate_cents"] == 11000
    assert price_history.rate_history(fleet, "GEN-1")["consistent"] is True


def test_zero_rate_is_a_real_change(fleet: Store, actor: str) -> None:
    result = price_history.record_rate_change(
        fleet, actor, "GEN-1", 0, "free loan to the depot", at=MARCH
    )
    assert result["delta_cents"] == -10000
    assert price_history.rate_at(fleet, "GEN-1", JUNE)["daily_rate_cents"] == 0


def test_reads_write_nothing(fleet: Store, actor: str) -> None:
    two_changes(fleet, actor)
    before = audit_count(fleet)
    price_history.rate_history(fleet, "GEN-1")
    price_history.rate_at(fleet, "GEN-1", MARCH)
    assert audit_count(fleet) == before
    assert registry.get_asset(fleet, "GEN-1")["daily_rate_cents"] == 9000


def test_unchanged_rate_is_refused_and_writes_nothing(fleet: Store, actor: str) -> None:
    before = audit_count(fleet)
    with raises_code(StateError, "rate_unchanged"):
        price_history.record_rate_change(fleet, actor, "GEN-1", 10000, "same again", at=MARCH)
    assert audit_count(fleet) == before


@pytest.mark.parametrize("status", ["retired", "lost"])
def test_retired_and_lost_assets_refuse_changes(fleet: Store, actor: str, status: str) -> None:
    set_asset_status(fleet, "GEN-1", status)
    with raises_code(StateError, f"asset_{status}"):
        price_history.record_rate_change(fleet, actor, "GEN-1", 12000, "too late", at=MARCH)
    assert registry.get_asset(fleet, "GEN-1")["daily_rate_cents"] == 10000


def test_change_instants_must_be_monotonic_and_not_future(fleet: Store, actor: str) -> None:
    two_changes(fleet, actor)
    with raises_code(ValidationError, "bad_time"):
        price_history.record_rate_change(fleet, actor, "GEN-1", 9500, "backdated", at=MARCH)
    with raises_code(ValidationError, "bad_time"):
        price_history.record_rate_change(
            fleet, actor, "GEN-1", 9500, "before registration", at="2025-12-31T23:59:59Z"
        )
    with raises_code(ValidationError, "bad_time"):
        price_history.record_rate_change(
            fleet, actor, "GEN-1", 9500, "scheduled", at="2999-01-01T00:00:00Z"
        )
    assert registry.get_asset(fleet, "GEN-1")["daily_rate_cents"] == 9000


@pytest.mark.parametrize(
    "at",
    [datetime(2026, 3, 1, 9, 0), "2026-03-01 09:00", "2026-03-01T09:00:00.500Z", 42],
)
def test_malformed_change_instants_are_refused(fleet: Store, actor: str, at: object) -> None:
    with raises_code(ValidationError, "bad_time"):
        price_history.record_rate_change(
            fleet,
            actor,
            "GEN-1",
            12000,
            "whenever",
            at=at,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("rate", [-1, 10**30, True, 12.5, "12000"])
def test_bad_rates_are_refused(fleet: Store, actor: str, rate: object) -> None:
    with raises_code(ValidationError, "bad_money"):
        price_history.record_rate_change(
            fleet,
            actor,
            "GEN-1",
            rate,
            "repricing",
            at=MARCH,  # type: ignore[arg-type]
        )
    assert registry.get_asset(fleet, "GEN-1")["daily_rate_cents"] == 10000


def test_blank_actor_reason_and_unknown_asset(fleet: Store, actor: str) -> None:
    with raises_code(ValidationError, "blank"):
        price_history.record_rate_change(fleet, " ", "GEN-1", 12000, "repricing", at=MARCH)
    with raises_code(ValidationError, "blank"):
        price_history.record_rate_change(fleet, actor, "GEN-1", 12000, "  ", at=MARCH)
    with raises_code(NotFoundError, "asset_not_found"):
        price_history.record_rate_change(fleet, actor, "NOPE-1", 12000, "repricing", at=MARCH)
    with raises_code(NotFoundError, "asset_not_found"):
        price_history.rate_history(fleet, "NOPE-1")
    with raises_code(NotFoundError, "asset_not_found"):
        price_history.rate_at(fleet, "NOPE-1", MARCH)


def test_rate_at_before_registration_is_refused(fleet: Store) -> None:
    with raises_code(StateError, "before_registration"):
        price_history.rate_at(fleet, "GEN-1", "2025-12-31T23:59:59Z")


def test_unrecorded_edit_is_drift_not_history(fleet: Store, actor: str) -> None:
    two_changes(fleet, actor)
    with fleet.transaction() as conn:
        conn.execute("UPDATE assets SET daily_rate_cents = 7777 WHERE code = 'GEN-1'")
    history = price_history.rate_history(fleet, "GEN-1")
    assert history["consistent"] is False
    assert history["current_daily_rate_cents"] == 7777
    # Recorded periods still answer exactly; after the last change the
    # drifted current rate is reported as unrecorded, never backdated.
    assert price_history.rate_at(fleet, "GEN-1", MARCH)["daily_rate_cents"] == 12000
    drifted = price_history.rate_at(fleet, "GEN-1", JUNE)
    assert drifted["daily_rate_cents"] == 7777
    assert drifted["source"] == "current_unrecorded"
    assert drifted["effective_from"] is None
    with raises_code(StateError, "rate_history_drift"):
        price_history.record_rate_change(fleet, actor, "GEN-1", 8000, "on top", at=JUNE)


def test_corrupt_marker_refuses_recording_and_reconstruction(fleet: Store, actor: str) -> None:
    two_changes(fleet, actor)
    with fleet.transaction() as conn:
        conn.execute(
            "UPDATE audit_log SET detail = 'not json' WHERE action = 'asset.rate_change' "
            "AND id = (SELECT MAX(id) FROM audit_log WHERE action = 'asset.rate_change')"
        )
    history = price_history.rate_history(fleet, "GEN-1")
    assert history["consistent"] is False
    assert history["changes"][1]["parsed"] is False
    assert history["periods"] == []
    with raises_code(StateError, "rate_history_corrupt"):
        price_history.rate_at(fleet, "GEN-1", MARCH)
    with raises_code(StateError, "rate_history_corrupt"):
        price_history.record_rate_change(fleet, actor, "GEN-1", 8000, "on top", at=JUNE)


def test_failed_marker_write_rolls_back_the_rate(fleet: Store, actor: str) -> None:
    with fleet.transaction() as conn:
        conn.execute(
            "CREATE TRIGGER fail_rate_marker BEFORE INSERT ON audit_log "
            "WHEN NEW.action = 'asset.rate_change' "
            "BEGIN SELECT RAISE(ABORT, 'injected failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        price_history.record_rate_change(fleet, actor, "GEN-1", 12000, "spring uplift", at=MARCH)
    assert registry.get_asset(fleet, "GEN-1")["daily_rate_cents"] == 10000
    assert price_history.rate_history(fleet, "GEN-1")["change_count"] == 0
