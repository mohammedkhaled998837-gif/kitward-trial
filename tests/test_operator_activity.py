"""Operator activity: exact audit-log counts by actor, action and day."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import raises_code
from kitward import operator_activity
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc


def _operator(store: Store, code: str, name: str, role: str, active: int) -> None:
    store.connection.execute(
        "INSERT INTO operators(code, name, role, active, created_at) VALUES (?, ?, ?, ?, ?)",
        (code, name, role, active, "2026-01-01T00:00:00Z"),
    )


def _audit(
    store: Store,
    actor: str,
    action: str,
    entity: str,
    entity_id: int | str | None,
    created_at: str,
) -> None:
    store.connection.execute(
        "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
        "VALUES (?, ?, ?, ?, '', ?)",
        (actor, action, entity, entity_id, created_at),
    )


def _world(store: Store) -> None:
    """Ten events: alice 6, bob 3, unregistered carol 1, over three days."""
    _operator(store, "alice", "Alice A", "admin", 1)
    _operator(store, "bob", "Bob B", "operator", 0)
    _operator(store, "dave", "Dave D", "viewer", 1)
    _audit(store, "alice", "depot.create", "depot", 1, "2026-03-02T09:00:00Z")
    _audit(store, "alice", "asset.create", "asset", 10, "2026-03-02T09:05:00Z")
    _audit(store, "alice", "asset.create", "asset", 11, "2026-03-02T09:06:00Z")
    _audit(store, "bob", "reservation.confirmed", "reservation", 5, "2026-03-02T10:00:00Z")
    _audit(store, "alice", "reservation.confirmed", "reservation", 6, "2026-03-03T08:00:00Z")
    _audit(store, "bob", "reservation.confirmed", "reservation", 7, "2026-03-03T08:30:00Z")
    _audit(store, "bob", "rental.checkout", "rental", 3, "2026-03-03T09:00:00Z")
    _audit(store, "carol", "rental.checkout", "rental", 4, "2026-03-03T09:15:00Z")
    _audit(store, "alice", "rental.return", "rental", 3, "2026-03-05T12:00:00Z")
    _audit(store, "alice", "export.run", "export", None, "2026-03-05T12:30:00Z")


def test_counts_by_actor_action_entity_and_day(store: Store) -> None:
    _world(store)
    report = operator_activity.operator_activity(store)
    assert report["starts_at"] is None
    assert report["ends_at"] is None
    assert report["filters"] == {"actor": None, "action": None, "entity": None}
    assert report["days_zero_filled"] is False
    assert report["unreadable_records"] == 0
    assert report["totals"] == {
        "event_count": 10,
        "actor_count": 3,
        "registered_actor_count": 2,
        "unregistered_actor_count": 1,
        "action_count": 6,
        "entity_count": 5,
        "day_count": 3,
        "first_at": "2026-03-02T09:00:00Z",
        "last_at": "2026-03-05T12:30:00Z",
    }
    assert report["by_actor"] == [
        {
            "actor": "alice",
            "registered": True,
            "operator": {"code": "alice", "name": "Alice A", "role": "admin", "active": True},
            "event_count": 6,
            "share_percent": 60.0,
            "action_count": 5,
            "entity_count": 5,
            "day_count": 3,
            "first_at": "2026-03-02T09:00:00Z",
            "last_at": "2026-03-05T12:30:00Z",
            "busiest_day": {"date": "2026-03-02", "event_count": 3},
            "top_action": {"action": "asset.create", "event_count": 2},
        },
        {
            "actor": "bob",
            "registered": True,
            "operator": {"code": "bob", "name": "Bob B", "role": "operator", "active": False},
            "event_count": 3,
            "share_percent": 30.0,
            "action_count": 2,
            "entity_count": 2,
            "day_count": 2,
            "first_at": "2026-03-02T10:00:00Z",
            "last_at": "2026-03-03T09:00:00Z",
            "busiest_day": {"date": "2026-03-03", "event_count": 2},
            "top_action": {"action": "reservation.confirmed", "event_count": 2},
        },
        {
            "actor": "carol",
            "registered": False,
            "operator": None,
            "event_count": 1,
            "share_percent": 10.0,
            "action_count": 1,
            "entity_count": 1,
            "day_count": 1,
            "first_at": "2026-03-03T09:15:00Z",
            "last_at": "2026-03-03T09:15:00Z",
            "busiest_day": {"date": "2026-03-03", "event_count": 1},
            "top_action": {"action": "rental.checkout", "event_count": 1},
        },
    ]
    assert [
        (row["action"], row["event_count"], row["actor_count"]) for row in report["by_action"]
    ] == [
        ("reservation.confirmed", 3, 2),
        ("asset.create", 2, 1),
        ("rental.checkout", 2, 2),
        ("depot.create", 1, 1),
        ("export.run", 1, 1),
        ("rental.return", 1, 1),
    ]
    assert {
        row["entity"]: (
            row["event_count"],
            row["distinct_entity_id_count"],
            row["null_entity_id_count"],
        )
        for row in report["by_entity"]
    } == {
        "asset": (2, 2, 0),
        "depot": (1, 1, 0),
        "export": (1, 0, 1),
        "rental": (3, 2, 0),
        "reservation": (3, 3, 0),
    }
    assert report["by_day"] == [
        {
            "date": "2026-03-02",
            "event_count": 4,
            "actor_count": 2,
            "action_count": 3,
            "entity_count": 3,
        },
        {
            "date": "2026-03-03",
            "event_count": 4,
            "actor_count": 3,
            "action_count": 2,
            "entity_count": 2,
        },
        {
            "date": "2026-03-05",
            "event_count": 2,
            "actor_count": 1,
            "action_count": 2,
            "entity_count": 2,
        },
    ]
    assert report["by_actor_day"] == [
        {"actor": "alice", "date": "2026-03-02", "event_count": 3},
        {"actor": "alice", "date": "2026-03-03", "event_count": 1},
        {"actor": "alice", "date": "2026-03-05", "event_count": 2},
        {"actor": "bob", "date": "2026-03-02", "event_count": 1},
        {"actor": "bob", "date": "2026-03-03", "event_count": 2},
        {"actor": "carol", "date": "2026-03-03", "event_count": 1},
    ]
    assert [
        (row["actor"], row["action"], row["event_count"]) for row in report["by_actor_action"]
    ] == [
        ("alice", "asset.create", 2),
        ("alice", "depot.create", 1),
        ("alice", "export.run", 1),
        ("alice", "rental.return", 1),
        ("alice", "reservation.confirmed", 1),
        ("bob", "reservation.confirmed", 2),
        ("bob", "rental.checkout", 1),
        ("carol", "rental.checkout", 1),
    ]
    # Every breakdown reconciles with the headline total.
    for key in ("by_actor", "by_action", "by_entity", "by_day", "by_actor_action", "by_actor_day"):
        assert sum(row["event_count"] for row in report[key]) == 10


def test_window_is_half_open_and_days_zero_filled(store: Store) -> None:
    _world(store)
    report = operator_activity.operator_activity(
        store, "2026-03-02T00:00:00Z", "2026-03-06T00:00:00Z"
    )
    assert report["days_zero_filled"] is True
    assert report["totals"]["event_count"] == 10
    assert [(row["date"], row["event_count"]) for row in report["by_day"]] == [
        ("2026-03-02", 4),
        ("2026-03-03", 4),
        ("2026-03-04", 0),
        ("2026-03-05", 2),
    ]
    # Start inclusive, end exclusive, to the second; offset text is the
    # same instant as its UTC spelling.
    report = operator_activity.operator_activity(
        store, "2026-03-03T10:00:00+02:00", datetime(2026, 3, 3, 9, 0, tzinfo=UTC)
    )
    assert report["starts_at"] == "2026-03-03T08:00:00Z"
    assert report["totals"]["event_count"] == 2
    assert report["by_day"] == [
        {
            "date": "2026-03-03",
            "event_count": 2,
            "actor_count": 2,
            "action_count": 1,
            "entity_count": 1,
        }
    ]
    # One bound only: no zero-fill, days with activity only.
    report = operator_activity.operator_activity(store, ends_at="2026-03-03T00:00:00Z")
    assert report["days_zero_filled"] is False
    assert report["totals"]["event_count"] == 4
    assert [row["date"] for row in report["by_day"]] == ["2026-03-02"]


def test_filters_narrow_before_counting(store: Store) -> None:
    _world(store)
    report = operator_activity.operator_activity(store, actor="bob")
    assert report["totals"]["event_count"] == 3
    assert [row["actor"] for row in report["by_actor"]] == ["bob"]
    assert report["by_actor"][0]["share_percent"] == 100.0
    report = operator_activity.operator_activity(store, action="rental.checkout")
    assert report["totals"]["event_count"] == 2
    assert [row["actor"] for row in report["by_actor"]] == ["bob", "carol"]
    report = operator_activity.operator_activity(store, entity="asset")
    assert report["totals"]["event_count"] == 2
    assert report["by_entity"][0]["distinct_entity_id_count"] == 2
    # An unmatched action is an empty answer, not an error.
    report = operator_activity.operator_activity(store, action="no.such.action")
    assert report["totals"]["event_count"] == 0
    assert report["by_actor"] == []
    # A registered operator with no activity answers with exact zeros.
    report = operator_activity.operator_activity(store, actor="dave")
    assert report["totals"] == {
        "event_count": 0,
        "actor_count": 0,
        "registered_actor_count": 0,
        "unregistered_actor_count": 0,
        "action_count": 0,
        "entity_count": 0,
        "day_count": 0,
        "first_at": None,
        "last_at": None,
    }
    with raises_code(NotFoundError, "actor_not_found"):
        operator_activity.operator_activity(store, actor="nobody")


def test_share_percent_rounds_half_up_from_exact_fraction(store: Store) -> None:
    _audit(store, "amy", "asset.create", "asset", 1, "2026-03-02T09:00:00Z")
    _audit(store, "amy", "asset.create", "asset", 2, "2026-03-02T09:01:00Z")
    _audit(store, "ben", "asset.create", "asset", 3, "2026-03-02T09:02:00Z")
    report = operator_activity.operator_activity(store)
    assert [(row["actor"], row["share_percent"]) for row in report["by_actor"]] == [
        ("amy", 66.67),
        ("ben", 33.33),
    ]


def test_unreadable_rows_counted_and_excluded(store: Store) -> None:
    _world(store)
    _audit(store, "", "asset.create", "asset", 99, "2026-03-03T10:00:00Z")
    _audit(store, "alice", "", "asset", 99, "2026-03-03T10:00:00Z")
    _audit(store, "alice", "asset.create", "asset", 99, "2026-03-03 10:00:00")
    _audit(store, "alice", "asset.create", "asset", 99, "2026-03-03T10:00:00.500Z")
    _audit(store, "bob", "asset.create", "asset", 99, "2026-03-03T10:00:00+00:00")
    _audit(store, "bob", "asset.create", "asset", "x", "2026-03-03T10:00:00Z")
    report = operator_activity.operator_activity(store)
    assert report["unreadable_records"] == 6
    assert report["totals"]["event_count"] == 10
    # Unreadable rows follow the filters: alice has three of them.
    report = operator_activity.operator_activity(store, actor="alice")
    assert report["unreadable_records"] == 3
    assert report["totals"]["event_count"] == 6


def test_empty_store_and_zero_filled_empty_window(store: Store) -> None:
    report = operator_activity.operator_activity(store)
    assert report["totals"]["event_count"] == 0
    assert report["by_day"] == []
    report = operator_activity.operator_activity(
        store, "2026-03-02T00:00:00Z", "2026-03-05T00:00:00Z"
    )
    assert report["days_zero_filled"] is True
    assert [(row["date"], row["event_count"]) for row in report["by_day"]] == [
        ("2026-03-02", 0),
        ("2026-03-03", 0),
        ("2026-03-04", 0),
    ]


def test_rows_flatten_and_refuse_foreign_report(store: Store) -> None:
    _world(store)
    report = operator_activity.operator_activity(store)
    assert operator_activity.operator_activity_rows(report) == report["by_actor_day"]
    with raises_code(ValidationError, "bad_report"):
        operator_activity.operator_activity_rows({"by_actor_day": [{"actor": "alice"}]})
    with raises_code(ValidationError, "bad_report"):
        operator_activity.operator_activity_rows({})


def test_read_only(store: Store) -> None:
    _world(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    operator_activity.operator_activity(store, "2026-03-02T00:00:00Z", "2026-03-06T00:00:00Z")
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before == after == {"n": 10}


@pytest.mark.parametrize(
    ("starts_at", "ends_at", "code"),
    [
        ("2026-03-03T00:00:00.500Z", None, "bad_time"),
        (datetime(2026, 3, 3, 0, 0), None, "bad_time"),
        ("not-a-time", None, "bad_time"),
        ("2026-03-05T00:00:00Z", "2026-03-02T00:00:00Z", "bad_window"),
        ("2026-03-02T00:00:00Z", "2026-03-02T00:00:00Z", "bad_window"),
    ],
)
def test_bad_windows_refused(store: Store, starts_at: object, ends_at: object, code: str) -> None:
    with raises_code(ValidationError, code):
        operator_activity.operator_activity(
            store,
            starts_at,
            ends_at,  # type: ignore[arg-type]
        )


def test_blank_filters_refused(store: Store) -> None:
    _world(store)
    with raises_code(ValidationError, "blank"):
        operator_activity.operator_activity(store, actor="  ")
    with raises_code(ValidationError, "blank"):
        operator_activity.operator_activity(store, action="")
