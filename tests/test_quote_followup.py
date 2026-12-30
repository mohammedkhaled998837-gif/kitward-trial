"""Quote follow-up log: recording, conversion matching and the chase list."""

from __future__ import annotations

from datetime import timedelta

from conftest import at, confirm_ok, raises_code, seed_fleet, set_asset_status
from kitward import bookings, quote_followup
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.store import Store

ACTOR = "tester"
WINDOW = (at(days=7), at(days=9))


def audit_count(store: Store) -> int:
    row = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert row is not None
    return int(row["n"])


def send(
    store: Store,
    customer: str = "CUST-1",
    assets: list[str] | None = None,
    window: tuple = WINDOW,
    total: int = 20000,
    sent_at=None,
    validity_hours: int | None = 48,
) -> dict:
    # The test shop states a 48-hour validity when it sends; Kitward
    # itself supplies no standard period.
    return quote_followup.record_quote_sent(
        store,
        ACTOR,
        customer,
        assets if assets is not None else ["GEN-1"],
        window,
        total,
        sent_at=at() if sent_at is None else sent_at,
        validity_hours=validity_hours,
    )


def test_record_quote_sent_shape_and_marker(store: Store) -> None:
    seed_fleet(store)
    quote = quote_followup.record_quote_sent(
        store,
        ACTOR,
        "CUST-1",
        ["GEN-1", "DRILL-1"],
        WINDOW,
        28000,
        sent_at=at(),
        note="  emailed  ",
        validity_hours=48,
    )
    assert quote == {
        "id": quote["id"],
        "customer_code": "CUST-1",
        "asset_codes": ["DRILL-1", "GEN-1"],
        "starts_at": "2026-02-09T09:00:00Z",
        "ends_at": "2026-02-11T09:00:00Z",
        "total_cents": 28000,
        "sent_at": "2026-02-02T09:00:00Z",
        "validity_hours": 48,
        "valid_until": "2026-02-04T09:00:00Z",
        "note": "emailed",
        "sent_by": ACTOR,
    }
    row = store.fetch_one("SELECT entity, entity_id FROM audit_log WHERE id = ?", (quote["id"],))
    assert row == {"entity": "customer", "entity_id": 1}
    # A blocked customer may be sent a quote; confirmation is where it bites.
    blocked = send(store, customer="CUST-BAD")
    assert blocked["customer_code"] == "CUST-BAD"


def test_sent_quote_without_entered_validity_reads_not_set(store: Store) -> None:
    seed_fleet(store)
    quote = send(store, validity_hours=None)
    assert quote["validity_hours"] is None
    assert quote["valid_until"] is None
    # No invented period expires it early: it stays open until its
    # window starts, then reads expired.
    entries = quote_followup.list_quotes(store, as_of=at(days=6))["quotes"]
    assert entries[0]["status"] == "open"
    entries = quote_followup.list_quotes(store, as_of=at(days=7))["quotes"]
    assert entries[0]["status"] == "expired"


def test_record_refusals_write_nothing(store: Store) -> None:
    seed_fleet(store)
    set_asset_status(store, "SAW-1", "retired")
    before = audit_count(store)
    cases = [
        (NotFoundError, "not_found", lambda: send(store, customer="NOPE")),
        (NotFoundError, "asset_not_found", lambda: send(store, assets=["NOPE"])),
        (StateError, "asset_unavailable", lambda: send(store, assets=["SAW-1"])),
        (ValidationError, "duplicate_asset", lambda: send(store, assets=["GEN-1", "GEN-1"])),
        (ValidationError, "bad_code", lambda: send(store, assets="GEN-1")),  # type: ignore[arg-type]
        (ValidationError, "empty_selection", lambda: send(store, assets=[])),
        (
            ValidationError,
            "bad_window",
            lambda: send(store, window=(at(days=9), at(days=7))),
        ),
        (
            ValidationError,
            "bad_time",
            lambda: send(store, window=(at(days=7) + timedelta(microseconds=1), at(days=9))),
        ),
        (ValidationError, "bad_money", lambda: send(store, total=-1)),
        (ValidationError, "bad_money", lambda: send(store, total=10**30)),
        (ValidationError, "bad_money", lambda: send(store, total=True)),  # type: ignore[arg-type]
        (ValidationError, "bad_time", lambda: send(store, sent_at=at(days=7))),
        (
            ValidationError,
            "blank",
            lambda: quote_followup.record_quote_sent(
                store, " ", "CUST-1", ["GEN-1"], WINDOW, 20000, sent_at=at()
            ),
        ),
    ]
    for error, code, attempt in cases:
        with raises_code(error, code):
            attempt()
    assert audit_count(store) == before


def test_conversion_on_confirm_and_survives_cancel(store: Store) -> None:
    seed_fleet(store)
    quote = send(store, total=19000)
    reservation = bookings.create_reservation(
        store, ACTOR, "CUST-1", WINDOW[0], WINDOW[1], asset_codes=["GEN-1"]
    )
    # A draft is only someone else's quote: not yet converted.
    listed = quote_followup.list_quotes(store, as_of=at(days=1))
    assert listed["count"] == 1
    assert listed["quotes"][0]["status"] == "open"
    assert listed["quotes"][0]["conversion"] is None

    confirm_ok(store, ACTOR, reservation["id"])
    listed = quote_followup.list_quotes(store, as_of=at(days=30))
    entry = listed["quotes"][0]
    assert entry["id"] == quote["id"]
    assert entry["status"] == "converted"
    conversion = entry["conversion"]
    assert conversion["reservation_id"] == reservation["id"]
    assert conversion["reservation_status"] == "confirmed"
    assert conversion["confirmed_at"].endswith("Z")
    # Booked at the plain 2-day rate; the sent quote was 10.00 under it.
    assert conversion["booked_cents"] == 20000
    assert conversion["difference_cents"] == 1000

    bookings.cancel_reservation(store, ACTOR, reservation["id"])
    entry = quote_followup.list_quotes(store, as_of=at(days=30))["quotes"][0]
    assert entry["status"] == "converted"
    assert entry["conversion"]["reservation_status"] == "cancelled"


def test_non_matching_bookings_do_not_convert(store: Store) -> None:
    seed_fleet(store)
    send(store)
    # Different window, different assets, different customer: none match.
    for customer, assets, window in [
        ("CUST-1", ["GEN-1"], (at(days=10), at(days=12))),
        ("CUST-1", ["GEN-2"], WINDOW),
        ("CUST-2", ["GEN-1"], WINDOW),
    ]:
        reservation = bookings.create_reservation(
            store, ACTOR, customer, window[0], window[1], asset_codes=assets
        )
        confirm_ok(store, ACTOR, reservation["id"])
    entry = quote_followup.list_quotes(store, as_of=at(days=1))["quotes"][0]
    assert entry["status"] == "open"
    assert entry["conversion"] is None


def test_one_booking_converts_only_the_earliest_identical_quote(store: Store) -> None:
    seed_fleet(store)
    first = send(store)
    second = send(store, sent_at=at(hours=6))
    reservation = bookings.create_reservation(
        store, ACTOR, "CUST-1", WINDOW[0], WINDOW[1], asset_codes=["GEN-1"]
    )
    confirm_ok(store, ACTOR, reservation["id"])
    entries = quote_followup.list_quotes(store, as_of=at(days=1))["quotes"]
    assert [(entry["id"], entry["status"]) for entry in entries] == [
        (first["id"], "converted"),
        (second["id"], "open"),
    ]
    summary = quote_followup.conversion_summary(store, as_of=at(days=1))
    assert summary["conversion_rate_percent"] == 50.0
    assert summary["converted_count"] == 1


def test_expiry_is_the_earlier_of_validity_and_window_start(store: Store) -> None:
    seed_fleet(store)
    send(store)  # validity ends at(days=2), window starts at(days=7)
    send(store, assets=["GEN-2"], sent_at=at(days=6))  # window starts first
    entries = quote_followup.list_quotes(store, as_of=at(days=2))["quotes"]
    assert entries[0]["status"] == "expired"
    entries = quote_followup.list_quotes(store, as_of=at(days=7))["quotes"]
    assert [entry["status"] for entry in entries] == ["expired", "expired"]
    entries = quote_followup.list_quotes(store, as_of=at(days=6, hours=23))["quotes"]
    assert entries[1]["status"] == "open"


def test_followup_list_exact_order_ages_and_exclusions(store: Store) -> None:
    seed_fleet(store)
    slow = send(store, total=20000)  # expiry at(days=2)
    urgent = send(
        store,
        assets=["GEN-2"],
        window=(at(days=1, hours=18), at(days=3)),
        total=30000,
        sent_at=at(hours=6),
    )  # expiry is its window start, at(days=1, hours=18)
    send(store, assets=["DRILL-1"], total=8000, sent_at=at(days=1))  # 12h old, not due
    lost = send(store, assets=["SAW-1"], total=5000)
    quote_followup.mark_quote_lost(store, ACTOR, lost["id"], "went elsewhere", at=at(days=1))

    result = quote_followup.followup_list(store, as_of=at(days=1, hours=12))
    assert result["count"] == 2
    assert result["total_cents"] == 50000
    assert result["due_after_hours"] == 24
    first, second = result["quotes"]
    assert first["id"] == urgent["id"]
    assert first["age_seconds"] == 30 * 3600
    assert first["seconds_to_expiry"] == 6 * 3600
    assert second["id"] == slow["id"]
    assert second["age_seconds"] == 36 * 3600
    assert second["seconds_to_expiry"] == 12 * 3600

    # A zero threshold chases everything open; a bad one is refused.
    assert (
        quote_followup.followup_list(store, as_of=at(days=1, hours=12), due_after_hours=0)["count"]
        == 3
    )
    with raises_code(ValidationError, "bad_int"):
        quote_followup.followup_list(store, due_after_hours=-1)
    with raises_code(ValidationError, "bad_int"):
        quote_followup.followup_list(store, due_after_hours=True)  # type: ignore[arg-type]


def test_mark_lost_terminal_and_refusals(store: Store) -> None:
    seed_fleet(store)
    quote = send(store)
    before = audit_count(store)
    with raises_code(ValidationError, "bad_int"):
        quote_followup.mark_quote_lost(store, ACTOR, 10**30, "x")
    with raises_code(NotFoundError, "quote_not_found"):
        quote_followup.mark_quote_lost(store, ACTOR, 999999, "x")
    with raises_code(ValidationError, "blank"):
        quote_followup.mark_quote_lost(store, ACTOR, quote["id"], "  ")
    with raises_code(ValidationError, "bad_time"):
        quote_followup.mark_quote_lost(store, ACTOR, quote["id"], "x", at=at(hours=-1))
    assert audit_count(store) == before

    lost = quote_followup.mark_quote_lost(
        store, ACTOR, quote["id"], "price too high", at=at(days=1)
    )
    assert lost["status"] == "lost"
    assert lost["lost_at"] == "2026-02-03T09:00:00Z"
    assert lost["lost_reason"] == "price too high"
    assert lost["lost_by"] == ACTOR
    with raises_code(StateError, "quote_already_lost"):
        quote_followup.mark_quote_lost(store, ACTOR, quote["id"], "again")

    converted = send(store, assets=["GEN-2"], total=30000)
    reservation = bookings.create_reservation(
        store, ACTOR, "CUST-1", WINDOW[0], WINDOW[1], asset_codes=["GEN-2"]
    )
    confirm_ok(store, ACTOR, reservation["id"])
    with raises_code(StateError, "quote_converted"):
        quote_followup.mark_quote_lost(store, ACTOR, converted["id"], "x")


def test_summary_exact_by_status_and_customer(store: Store) -> None:
    seed_fleet(store)
    send(store, total=19000)
    reservation = bookings.create_reservation(
        store, ACTOR, "CUST-1", WINDOW[0], WINDOW[1], asset_codes=["GEN-1"]
    )
    confirm_ok(store, ACTOR, reservation["id"])
    lost = send(store, assets=["GEN-2"], total=30000)
    quote_followup.mark_quote_lost(store, ACTOR, lost["id"], "no budget", at=at(days=1))
    send(store, assets=["DRILL-1"], total=8000)  # expired by as_of
    send(store, customer="CUST-2", assets=["SAW-1"], total=5000, sent_at=at(days=2, hours=12))

    summary = quote_followup.conversion_summary(store, as_of=at(days=3))
    assert summary["quote_count"] == 4
    assert summary["quoted_cents"] == 62000
    assert summary["by_status"] == {
        "open": {"count": 1, "total_cents": 5000},
        "converted": {"count": 1, "total_cents": 19000},
        "lost": {"count": 1, "total_cents": 30000},
        "expired": {"count": 1, "total_cents": 8000},
    }
    assert summary["booked_cents"] == 20000
    assert summary["difference_cents"] == 1000
    assert summary["conversion_rate_percent"] == 25.0
    assert summary["unreadable_records"] == 0

    only = quote_followup.conversion_summary(store, customer_code="CUST-2", as_of=at(days=3))
    assert only["quote_count"] == 1
    assert only["conversion_rate_percent"] == 0.0
    with raises_code(NotFoundError, "not_found"):
        quote_followup.conversion_summary(store, customer_code="NOPE")
    with raises_code(ValidationError, "bad_choice"):
        quote_followup.list_quotes(store, status="pending")


def test_empty_log_and_read_only_proof(store: Store) -> None:
    seed_fleet(store)
    summary = quote_followup.conversion_summary(store, as_of=at())
    assert summary["quote_count"] == 0
    assert summary["conversion_rate_percent"] is None
    send(store)
    before = audit_count(store)
    quote_followup.list_quotes(store, as_of=at(days=1))
    quote_followup.followup_list(store, as_of=at(days=1, hours=12))
    quote_followup.conversion_summary(store, as_of=at(days=1))
    assert audit_count(store) == before


def test_corrupt_marker_counted_and_refused(store: Store) -> None:
    seed_fleet(store)
    send(store)
    with store.transaction() as conn:
        cursor = conn.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES (?, 'quote.sent', 'customer', 1, 'not json', '2026-02-02T09:00:00Z')",
            (ACTOR,),
        )
        corrupt_id = int(cursor.lastrowid or 0)
    listed = quote_followup.list_quotes(store, as_of=at(days=1))
    assert listed["count"] == 1
    assert listed["unreadable_records"] == 1
    with raises_code(StateError, "quote_record_corrupt"):
        quote_followup.mark_quote_lost(store, ACTOR, corrupt_id, "x")
