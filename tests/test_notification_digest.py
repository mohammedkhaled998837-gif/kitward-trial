"""Notification digest: grouping, text rendering and batch mark-read."""

from __future__ import annotations

import pytest

from conftest import audit_actions, raises_code, seed_fleet
from kitward import notification_digest
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store


def seed_notifications(store: Store) -> None:
    """Five notifications over two customers; id 4 is already read.

    CUST-1 unread: 1 promoted, 3 expired. CUST-2 unread: 2 promoted,
    5 unavailable. Id 4 (CUST-1, promoted) was read on 2026-02-03.
    """
    seed_fleet(store)
    rows = [
        (1, 1, "waitlist_promoted", "GEN-1 is ready to confirm.", "2026-02-02T09:00:00Z", None),
        (2, 2, "waitlist_promoted", "GEN-2 is ready to confirm.", "2026-02-02T10:00:00Z", None),
        (3, 1, "waitlist_expired", "Your SAW-1 window expired.", "2026-02-02T11:00:00Z", None),
        (
            4,
            1,
            "waitlist_promoted",
            "DRILL-1 was ready earlier.",
            "2026-02-02T08:00:00Z",
            "2026-02-03T08:00:00Z",
        ),
        (
            5,
            2,
            "waitlist_unavailable",
            "SAW-1 has been retired.",
            "2026-02-02T12:00:00Z",
            None,
        ),
    ]
    with store.transaction() as conn:
        conn.executemany(
            "INSERT INTO notifications(id, customer_id, kind, message, created_at, read_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )


@pytest.fixture()
def seeded(store: Store) -> Store:
    seed_notifications(store)
    return store


def unread_ids(store: Store) -> list[int]:
    rows = store.fetch_all(
        "SELECT id FROM notifications WHERE read_at IS NULL ORDER BY created_at, id"
    )
    return [int(row["id"]) for row in rows]


# -- digest -------------------------------------------------------------------


def test_digest_groups_unread_by_customer_and_kind(seeded: Store) -> None:
    digest = notification_digest.unread_digest(seeded)
    assert digest["customer_code"] is None
    assert digest["kind"] is None
    assert digest["total_unread"] == 4
    assert digest["customer_count"] == 2
    assert digest["kind_count"] == 3
    assert digest["ids"] == [1, 2, 3, 5]
    assert digest["oldest_at"] == "2026-02-02T09:00:00Z"
    assert digest["newest_at"] == "2026-02-02T12:00:00Z"

    cust1, cust2 = digest["by_customer"]
    assert cust1["customer_code"] == "CUST-1"
    assert cust1["customer_name"] == "Alpha Builders"
    assert cust1["count"] == 2
    assert cust1["ids"] == [1, 3]
    assert cust1["oldest_at"] == "2026-02-02T09:00:00Z"
    assert cust1["newest_at"] == "2026-02-02T11:00:00Z"
    assert cust1["kinds"] == [
        {"kind": "waitlist_expired", "count": 1, "ids": [3]},
        {"kind": "waitlist_promoted", "count": 1, "ids": [1]},
    ]
    assert [row["id"] for row in cust1["notifications"]] == [1, 3]
    assert cust1["notifications"][0] == {
        "id": 1,
        "customer_code": "CUST-1",
        "customer_name": "Alpha Builders",
        "kind": "waitlist_promoted",
        "message": "GEN-1 is ready to confirm.",
        "created_at": "2026-02-02T09:00:00Z",
        "read_at": None,
    }
    assert cust2["customer_code"] == "CUST-2"
    assert cust2["count"] == 2
    assert cust2["ids"] == [2, 5]

    assert digest["by_kind"] == [
        {
            "kind": "waitlist_expired",
            "count": 1,
            "ids": [3],
            "customer_codes": ["CUST-1"],
            "oldest_at": "2026-02-02T11:00:00Z",
            "newest_at": "2026-02-02T11:00:00Z",
        },
        {
            "kind": "waitlist_promoted",
            "count": 2,
            "ids": [1, 2],
            "customer_codes": ["CUST-1", "CUST-2"],
            "oldest_at": "2026-02-02T09:00:00Z",
            "newest_at": "2026-02-02T10:00:00Z",
        },
        {
            "kind": "waitlist_unavailable",
            "count": 1,
            "ids": [5],
            "customer_codes": ["CUST-2"],
            "oldest_at": "2026-02-02T12:00:00Z",
            "newest_at": "2026-02-02T12:00:00Z",
        },
    ]
    # The three views agree with each other.
    assert sum(group["count"] for group in digest["by_customer"]) == 4
    assert sum(group["count"] for group in digest["by_kind"]) == 4


def test_digest_is_read_only(seeded: Store) -> None:
    before = seeded.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    notification_digest.unread_digest(seeded)
    assert seeded.fetch_one("SELECT COUNT(*) AS n FROM audit_log") == before
    assert unread_ids(seeded) == [1, 2, 3, 5]


def test_digest_customer_filter(seeded: Store) -> None:
    digest = notification_digest.unread_digest(seeded, customer_code="CUST-2")
    assert digest["customer_code"] == "CUST-2"
    assert digest["total_unread"] == 2
    assert digest["ids"] == [2, 5]
    assert [group["customer_code"] for group in digest["by_customer"]] == ["CUST-2"]
    assert digest["kind_count"] == 2


def test_digest_kind_filter(seeded: Store) -> None:
    digest = notification_digest.unread_digest(seeded, kind="waitlist_promoted")
    assert digest["kind"] == "waitlist_promoted"
    assert digest["total_unread"] == 2
    assert digest["ids"] == [1, 2]
    assert digest["customer_count"] == 2
    assert [group["kind"] for group in digest["by_kind"]] == ["waitlist_promoted"]


def test_digest_combined_filters(seeded: Store) -> None:
    digest = notification_digest.unread_digest(
        seeded, customer_code="CUST-1", kind="waitlist_promoted"
    )
    assert digest["total_unread"] == 1
    assert digest["ids"] == [1]


def test_digest_unknown_kind_matches_nothing(seeded: Store) -> None:
    digest = notification_digest.unread_digest(seeded, kind="invoice_ready")
    assert digest["total_unread"] == 0
    assert digest["ids"] == []
    assert digest["by_customer"] == []
    assert digest["by_kind"] == []
    assert digest["oldest_at"] is None
    assert digest["newest_at"] is None


def test_digest_empty_inbox(store: Store) -> None:
    seed_fleet(store)
    digest = notification_digest.unread_digest(store)
    assert digest["total_unread"] == 0
    assert digest["customer_count"] == 0
    assert digest["kind_count"] == 0


def test_digest_unknown_customer_is_not_found(seeded: Store) -> None:
    with raises_code(NotFoundError, "not_found"):
        notification_digest.unread_digest(seeded, customer_code="CUST-404")


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"customer_code": "  "}, "blank"),
        ({"customer_code": "bad code!"}, "bad_code"),
        ({"kind": "  "}, "blank"),
        ({"kind": "x" * 65}, "too_long"),
    ],
)
def test_digest_bad_filters_refused(seeded: Store, kwargs: dict[str, str], code: str) -> None:
    with raises_code(ValidationError, code):
        notification_digest.unread_digest(seeded, **kwargs)


# -- text rendering -------------------------------------------------------------


def test_render_digest_text_exact(seeded: Store) -> None:
    text = notification_digest.render_digest_text(notification_digest.unread_digest(seeded))
    assert text == (
        "Unread notifications: 4 across 2 customers (3 kinds)\n"
        "Oldest: 2026-02-02T09:00:00Z  Newest: 2026-02-02T12:00:00Z\n"
        "\n"
        "CUST-1 (Alpha Builders): 2 unread\n"
        "  waitlist_expired: 1\n"
        "    #3 2026-02-02T11:00:00Z Your SAW-1 window expired.\n"
        "  waitlist_promoted: 1\n"
        "    #1 2026-02-02T09:00:00Z GEN-1 is ready to confirm.\n"
        "\n"
        "CUST-2 (Beta Sites): 2 unread\n"
        "  waitlist_promoted: 1\n"
        "    #2 2026-02-02T10:00:00Z GEN-2 is ready to confirm.\n"
        "  waitlist_unavailable: 1\n"
        "    #5 2026-02-02T12:00:00Z SAW-1 has been retired.\n"
        "\n"
        "By kind:\n"
        "  waitlist_expired: 1 (CUST-1)\n"
        "  waitlist_promoted: 2 (CUST-1, CUST-2)\n"
        "  waitlist_unavailable: 1 (CUST-2)\n"
    )


def test_render_empty_digest_text(store: Store) -> None:
    seed_fleet(store)
    text = notification_digest.render_digest_text(notification_digest.unread_digest(store))
    assert text == "Unread notifications: 0\nNo unread notifications.\n"


def test_render_single_notification_singular(seeded: Store) -> None:
    digest = notification_digest.unread_digest(
        seeded, customer_code="CUST-1", kind="waitlist_expired"
    )
    text = notification_digest.render_digest_text(digest)
    assert text.startswith("Unread notifications: 1 across 1 customer (1 kind)\n")


def test_render_multiline_message_stays_indented(seeded: Store) -> None:
    with seeded.transaction() as conn:
        conn.execute(
            "UPDATE notifications SET message = ? WHERE id = 1",
            ("GEN-1 is ready.\nConfirm by Friday.",),
        )
    text = notification_digest.render_digest_text(
        notification_digest.unread_digest(seeded, customer_code="CUST-1")
    )
    assert "    #1 2026-02-02T09:00:00Z GEN-1 is ready.\n      Confirm by Friday.\n" in text


def test_render_foreign_mapping_refused() -> None:
    with raises_code(ValidationError, "bad_digest"):
        notification_digest.render_digest_text({"total_unread": 1})


# -- mark_digest_read -----------------------------------------------------------


def test_mark_digest_read_marks_exactly_the_named_ids(seeded: Store, actor: str) -> None:
    result = notification_digest.mark_digest_read(seeded, actor, [3, 1])
    assert result["requested_ids"] == [3, 1]
    assert result["marked_read_ids"] == [3, 1]
    assert result["already_read_ids"] == []
    assert result["marked_count"] == 2
    assert result["already_read_count"] == 0
    assert result["read_at"] is not None
    assert unread_ids(seeded) == [2, 5]
    rows = seeded.fetch_all("SELECT id, read_at FROM notifications WHERE id IN (1, 3) ORDER BY id")
    assert [row["read_at"] for row in rows] == [result["read_at"]] * 2
    assert audit_actions(seeded, "notification", 1) == ["notification.read"]
    assert audit_actions(seeded, "notification", 3) == ["notification.read"]
    detail = seeded.fetch_one(
        "SELECT detail FROM audit_log WHERE entity = 'notification' AND entity_id = 1"
    )
    assert detail == {"detail": f"read at {result['read_at']} via digest"}


def test_mark_digest_read_reports_already_read_and_keeps_first_time(
    seeded: Store, actor: str
) -> None:
    result = notification_digest.mark_digest_read(seeded, actor, [4, 2])
    assert result["marked_read_ids"] == [2]
    assert result["already_read_ids"] == [4]
    row = seeded.fetch_one("SELECT read_at FROM notifications WHERE id = 4")
    assert row == {"read_at": "2026-02-03T08:00:00Z"}
    assert audit_actions(seeded, "notification", 4) == []
    assert unread_ids(seeded) == [1, 3, 5]


def test_mark_digest_read_all_already_read_is_a_no_op(seeded: Store, actor: str) -> None:
    result = notification_digest.mark_digest_read(seeded, actor, [4])
    assert result["marked_read_ids"] == []
    assert result["already_read_ids"] == [4]
    assert result["read_at"] is None
    assert unread_ids(seeded) == [1, 2, 3, 5]


def test_mark_digest_read_unknown_id_marks_nothing(seeded: Store, actor: str) -> None:
    with raises_code(NotFoundError, "not_found") as caught:
        notification_digest.mark_digest_read(seeded, actor, [1, 9999, 8888])
    assert "9999" in caught.value.message
    assert "8888" in caught.value.message
    assert unread_ids(seeded) == [1, 2, 3, 5]
    assert audit_actions(seeded, "notification", 1) == []


def test_mark_digest_read_clears_a_whole_digest(seeded: Store, actor: str) -> None:
    digest = notification_digest.unread_digest(seeded)
    result = notification_digest.mark_digest_read(seeded, actor, digest["ids"])
    assert result["marked_read_ids"] == [1, 2, 3, 5]
    assert notification_digest.unread_digest(seeded)["total_unread"] == 0


@pytest.mark.parametrize(
    ("ids", "code"),
    [
        ([], "bad_ids"),
        ("12", "bad_ids"),
        (b"12", "bad_ids"),
        (12, "bad_ids"),
        ([1, 1], "duplicate_notification"),
        ([1, 2, 1], "duplicate_notification"),
        ([0], "bad_int"),
        ([-3], "bad_int"),
        ([True], "bad_int"),
        (["1"], "bad_int"),
        ([10**30], "bad_int"),
        (list(range(1, 1002)), "too_many_ids"),
    ],
)
def test_mark_digest_read_bad_ids_refused(
    seeded: Store, actor: str, ids: object, code: str
) -> None:
    with raises_code(ValidationError, code):
        notification_digest.mark_digest_read(seeded, actor, ids)  # type: ignore[arg-type]
    assert unread_ids(seeded) == [1, 2, 3, 5]


def test_mark_digest_read_blank_actor_refused(seeded: Store) -> None:
    with raises_code(ValidationError, "blank"):
        notification_digest.mark_digest_read(seeded, "  ", [1])
    assert unread_ids(seeded) == [1, 2, 3, 5]
