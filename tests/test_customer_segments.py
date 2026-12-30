"""RFM customer segments, exact scores and segment boundaries."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from conftest import audit_count, insert_customer, raises_code
from kitward.customer_segments import customer_segment, segment_report, segment_rows
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

AS_OF = "2026-07-01T09:00:00Z"
_MOMENT = datetime(2026, 7, 1, 9, tzinfo=timezone.utc)


def _stamp(days_before: int) -> str:
    return (_MOMENT - timedelta(days=days_before)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _hire(
    store: Store,
    customer_id: int,
    *,
    last_return_days_ago: int,
    frequency: int,
    monetary_cents: int,
) -> None:
    """Completed rentals weekly apart, all value on the first charge."""
    for index in range(frequency):
        returned = _stamp(last_return_days_ago + 7 * index)
        checked_out = _stamp(last_return_days_ago + 7 * index + 2)
        cursor = store.connection.execute(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, "
            "deposit_cents, created_at) VALUES (?, ?, ?, 'fulfilled', ?, 0, ?)",
            (customer_id, checked_out, returned, monetary_cents, checked_out),
        )
        reservation_id = int(cursor.lastrowid or 0)
        cursor = store.connection.execute(
            "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
            "deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)",
            (reservation_id, checked_out, returned, returned, checked_out),
        )
        if index == 0 and monetary_cents:
            store.connection.execute(
                "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
                "VALUES (?, 'rental', ?, '', ?)",
                (int(cursor.lastrowid or 0), monetary_cents, checked_out),
            )


def _seed_ladder(store: Store) -> None:
    # Ten rated customers stepping down together on every axis, so the
    # exact scores are 5,4,4,3,3,2,2,1,1,1 from strongest to weakest.
    ladder = [
        ("ALPHA", 5, 10, 100_000),
        ("BRAVO", 15, 9, 90_000),
        ("CHARLIE", 25, 8, 80_000),
        ("DELTA", 35, 7, 70_000),
        ("ECHO", 45, 6, 60_000),
        ("FOXTROT", 55, 5, 50_000),
        ("GOLF", 65, 4, 40_000),
        ("HOTEL", 75, 3, 30_000),
        ("INDIA", 85, 2, 20_000),
        ("JULIET", 95, 1, 10_000),
    ]
    for code, recency, frequency, monetary in ladder:
        _hire(
            store,
            insert_customer(store, code),
            last_return_days_ago=recency,
            frequency=frequency,
            monetary_cents=monetary,
        )
    insert_customer(store, "NEVER-1")
    out = insert_customer(store, "OUT-1")
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, "
        "deposit_cents, created_at) VALUES (?, '2026-06-29T09:00:00Z', "
        "'2026-07-06T09:00:00Z', 'fulfilled', 7000, 0, '2026-06-29T09:00:00Z')",
        (out,),
    )
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
        "deposit_held_cents, created_at) VALUES (?, '2026-06-29T09:00:00Z', "
        "'2026-07-06T09:00:00Z', NULL, 'out', 0, '2026-06-29T09:00:00Z')",
        (int(cursor.lastrowid or 0),),
    )
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
        "VALUES (?, 'rental', 7000, '', '2026-06-29T09:00:00Z')",
        (int(cursor.lastrowid or 0),),
    )


def _by_code(report: dict[str, object]) -> dict[str, dict[str, object]]:
    customers = report["customers"]
    assert isinstance(customers, list)
    return {str(row["customer_code"]): row for row in customers}


def _segments(report: dict[str, object]) -> dict[str, dict[str, object]]:
    segments = report["segments"]
    assert isinstance(segments, list)
    return {str(row["segment"]): row for row in segments}


def test_ladder_scores_segments_and_totals(store: Store) -> None:
    _seed_ladder(store)
    before = audit_count(store)
    report = segment_report(store, as_of=AS_OF)
    assert audit_count(store) == before  # read-only
    rows = _by_code(report)

    alpha = rows["ALPHA"]
    assert (alpha["recency_days"], alpha["completed_rentals"]) == (5, 10)
    assert (alpha["recency_score"], alpha["frequency_score"], alpha["monetary_score"]) == (5, 5, 5)
    assert alpha["rfm_cell"] == "555"
    assert alpha["rfm_total"] == 15
    assert alpha["segment"] == "champions"
    assert alpha["high_value"] is True
    assert alpha["average_rental_cents"] == 10_000.0
    assert alpha["rank"] == 1

    bravo = rows["BRAVO"]
    assert (bravo["recency_score"], bravo["frequency_score"], bravo["monetary_score"]) == (4, 4, 4)
    assert bravo["segment"] == "champions"
    assert bravo["rank"] == 2  # tied total with CHARLIE, more monetary
    assert rows["CHARLIE"]["rank"] == 3
    assert rows["DELTA"]["segment"] == "need_attention"
    assert rows["ECHO"]["rfm_cell"] == "333"
    assert rows["FOXTROT"]["segment"] == "about_to_sleep"
    assert rows["GOLF"]["rfm_cell"] == "222"
    assert rows["HOTEL"]["segment"] == "lost"
    assert rows["JULIET"]["rfm_cell"] == "111"
    assert rows["JULIET"]["rank"] == 10

    never = rows["NEVER-1"]
    assert never["segment"] == "never_rented"
    assert never["recency_score"] is None
    assert never["rfm_total"] is None
    assert never["rank"] is None
    out = rows["OUT-1"]
    assert out["segment"] == "never_rented"  # nothing completed yet
    assert out["monetary_cents"] == 7_000

    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["customer_count"] == 12
    assert totals["rated_customer_count"] == 10
    assert totals["never_rented_count"] == 2
    assert totals["completed_rentals"] == 55
    assert totals["rated_monetary_cents"] == 550_000
    assert totals["monetary_cents"] == 557_000
    assert totals["champions_count"] == 3
    assert totals["high_value_count"] == 3
    counts = totals["segment_counts"]
    assert isinstance(counts, dict)
    assert counts["champions"] == 3
    assert counts["need_attention"] == 2
    assert counts["about_to_sleep"] == 2
    assert counts["lost"] == 3
    assert counts["loyal"] == 0

    segments = _segments(report)
    champions = segments["champions"]
    assert champions["customer_count"] == 3
    assert champions["customer_share_percent"] == 30.0
    assert champions["monetary_cents"] == 270_000
    assert champions["monetary_share_percent"] == 49.09
    assert champions["average_recency_days"] == 15.0
    assert champions["average_frequency"] == 9.0
    assert champions["customer_codes"] == ["ALPHA", "BRAVO", "CHARLIE"]
    assert segments["lost"]["monetary_cents"] == 60_000
    assert segments["lost"]["monetary_share_percent"] == 10.91
    assert segments["never_rented"]["monetary_cents"] == 7_000
    assert segments["never_rented"]["monetary_share_percent"] is None
    assert segments["loyal"]["customer_count"] == 0
    assert segments["loyal"]["average_recency_days"] is None
    # Segment money reconciles with the totals exactly.
    assert sum(int(row["monetary_cents"]) for row in segments.values()) == 557_000


def test_crossed_axes_name_every_segment(store: Store) -> None:
    # Five rated customers, distinct on every axis, crossed so each
    # lands in a different segment.
    world = [
        # code, recency days, frequency, monetary, segment, cell
        ("VICTOR", 5, 1, 30_000, "new_customers", "513"),
        ("WILLOW", 15, 2, 10_000, "potential_loyalists", "421"),
        ("XRAY", 25, 5, 40_000, "loyal", "354"),
        ("YANKEE", 35, 3, 20_000, "at_risk", "232"),
        ("ZULU", 45, 4, 50_000, "cant_lose", "145"),
    ]
    for code, recency, frequency, monetary, _segment, _cell in world:
        _hire(
            store,
            insert_customer(store, code),
            last_return_days_ago=recency,
            frequency=frequency,
            monetary_cents=monetary,
        )
    report = segment_report(store, as_of=AS_OF)
    rows = _by_code(report)
    for code, _recency, _frequency, _monetary, segment, cell in world:
        assert rows[code]["segment"] == segment, code
        assert rows[code]["rfm_cell"] == cell, code
    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["cant_lose_count"] == 1
    assert totals["at_risk_count"] == 1
    assert rows["ZULU"]["high_value"] is True
    assert rows["YANKEE"]["high_value"] is False


def test_promising_and_at_risk_boundaries(store: Store) -> None:
    world = [
        ("S1", 5, 5, 50_000, "champions"),
        ("S2", 15, 4, 40_000, "champions"),
        ("S3", 25, 2, 20_000, "promising"),
        ("S4", 35, 1, 10_000, "about_to_sleep"),
        ("S5", 45, 3, 30_000, "at_risk"),
    ]
    for code, recency, frequency, monetary, _segment in world:
        _hire(
            store,
            insert_customer(store, code),
            last_return_days_ago=recency,
            frequency=frequency,
            monetary_cents=monetary,
        )
    rows = _by_code(segment_report(store, as_of=AS_OF))
    for code, _recency, _frequency, _monetary, segment in world:
        assert rows[code]["segment"] == segment, code


def test_identical_customers_score_three_and_lone_customer(store: Store) -> None:
    for code in ("T1", "T2", "T3", "T4"):
        _hire(
            store,
            insert_customer(store, code),
            last_return_days_ago=30,
            frequency=2,
            monetary_cents=20_000,
        )
    rows = _by_code(segment_report(store, as_of=AS_OF))
    for row in rows.values():
        assert row["rfm_cell"] == "333"
        assert row["segment"] == "need_attention"


def test_single_rated_customer_scores_three(store: Store) -> None:
    _hire(
        store,
        insert_customer(store, "ONLY-1"),
        last_return_days_ago=10,
        frequency=1,
        monetary_cents=5_000,
    )
    insert_customer(store, "NEVER-1")
    rows = _by_code(segment_report(store, as_of=AS_OF))
    assert rows["ONLY-1"]["rfm_cell"] == "333"
    assert rows["ONLY-1"]["segment"] == "need_attention"
    assert rows["ONLY-1"]["rank"] == 1


def test_limit_single_rows_and_offset(store: Store) -> None:
    _seed_ladder(store)
    limited = segment_report(store, as_of=AS_OF, limit=2)
    customers = limited["customers"]
    assert isinstance(customers, list)
    assert [row["customer_code"] for row in customers] == ["ALPHA", "BRAVO"]
    totals = limited["totals"]
    assert isinstance(totals, dict)
    assert totals["customer_count"] == 12  # limit caps the list only

    single = customer_segment(store, "CHARLIE", as_of=AS_OF)
    assert single["segment"] == "champions"
    assert single["rank"] == 3
    assert single["as_of"] == AS_OF
    with raises_code(NotFoundError, "customer_not_found"):
        customer_segment(store, "NOPE-1", as_of=AS_OF)

    rows = segment_rows(segment_report(store, as_of=AS_OF))
    assert rows[0]["customer_code"] == "ALPHA"
    assert rows[0]["rfm_cell"] == "555"
    assert rows[-1]["segment"] == "never_rented"
    with raises_code(ValidationError, "bad_report"):
        segment_rows({"customers": "nope"})
    with raises_code(ValidationError, "bad_report"):
        segment_rows({})

    offset = segment_report(store, as_of="2026-07-01T11:00:00+02:00")
    assert offset["as_of"] == AS_OF
    assert _by_code(offset)["ALPHA"]["rfm_cell"] == "555"
    aware = segment_report(store, as_of=_MOMENT)
    assert _by_code(aware)["ALPHA"]["segment"] == "champions"


def test_past_instant_reproduces_that_day(store: Store) -> None:
    _seed_ladder(store)
    # A month earlier the ladder had fewer completed rentals and
    # every recency was thirty days shorter.
    report = segment_report(store, as_of="2026-06-01T09:00:00Z")
    rows = _by_code(report)
    assert rows["JULIET"]["recency_days"] == 65
    assert rows["ALPHA"]["completed_rentals"] == 6
    assert rows["ALPHA"]["recency_days"] == 3
    assert rows["OUT-1"]["segment"] == "never_rented"
    assert rows["OUT-1"]["monetary_cents"] == 0  # charge not yet recorded


def test_empty_store(store: Store) -> None:
    report = segment_report(store, as_of=AS_OF)
    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["customer_count"] == 0
    assert totals["rated_monetary_cents"] == 0
    assert report["customers"] == []
    segments = _segments(report)
    assert segments["champions"]["customer_share_percent"] is None
    assert segment_rows(report) == []


def test_validation_matrix(store: Store) -> None:
    insert_customer(store, "CUST-1")
    for bad_limit in (0, 1001, True, "3"):
        with raises_code(ValidationError, "bad_int"):
            segment_report(store, as_of=AS_OF, limit=bad_limit)  # type: ignore[arg-type]
    # Absurd digit counts are refused without rendering the value.
    with raises_code(ValidationError, "bad_int"):
        segment_report(store, as_of=AS_OF, limit=10**5000)
    with raises_code(ValidationError, "bad_time"):
        segment_report(store, as_of="2026-07-01T09:00:00.500Z")
    with raises_code(ValidationError, "bad_time"):
        segment_report(store, as_of=datetime(2026, 7, 1, 9))  # naive
    with raises_code(ValidationError, "bad_time"):
        segment_report(store, as_of="2026-07-01T09:00:00")  # no offset
    with pytest.raises(ValidationError):
        customer_segment(store, "bad code!", as_of=AS_OF)
