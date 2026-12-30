from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from conftest import START, UTC, seed_registry_fleet
from kitward import bookings, recurring, registry
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

# A Monday, so weekly occurrences stay on Mondays.
FIRST = START


@pytest.fixture()
def seeded(store: Store, actor: str) -> Store:
    seed_registry_fleet(store, actor, ["GEN-1", "DRILL-1", "SAW-1"], ["KIT-A"])
    return store


def expand(
    store: Store,
    actor: str,
    customer: str = "CUST-1",
    assets: list[str] | None = None,
    kits: list[str] | None = None,
    first: datetime = FIRST,
    duration_hours: int = 48,
    occurrences: int = 4,
    interval_days: int = 7,
    note: str = "",
) -> list[dict]:
    return recurring.expand_series(
        store,
        actor,
        customer,
        assets,
        kits,
        first,
        duration_hours,
        occurrences,
        interval_days=interval_days,
        note=note,
    )


def reservation_count(store: Store) -> int:
    return len(store.fetch_all("SELECT id FROM reservations"))


def audit_actions(store: Store, action: str) -> list[dict]:
    return store.fetch_all(
        "SELECT actor, entity, entity_id, detail FROM audit_log WHERE action = ? ORDER BY id",
        (action,),
    )


# -- preview ---------------------------------------------------------------


def test_preview_weekly_windows_are_exact() -> None:
    windows = recurring.series_preview(FIRST, 48, 4, 7)
    assert windows == [
        (datetime(2026, 2, 2, 9, 0, tzinfo=UTC), datetime(2026, 2, 4, 9, 0, tzinfo=UTC)),
        (datetime(2026, 2, 9, 9, 0, tzinfo=UTC), datetime(2026, 2, 11, 9, 0, tzinfo=UTC)),
        (datetime(2026, 2, 16, 9, 0, tzinfo=UTC), datetime(2026, 2, 18, 9, 0, tzinfo=UTC)),
        (datetime(2026, 2, 23, 9, 0, tzinfo=UTC), datetime(2026, 2, 25, 9, 0, tzinfo=UTC)),
    ]


def test_preview_crosses_month_boundary() -> None:
    # 72-hour hires starting 30 January: the first window ends in
    # February and later starts land a week apart inside February.
    windows = recurring.series_preview(datetime(2026, 1, 30, 9, 0, tzinfo=UTC), 72, 3, 7)
    assert windows == [
        (datetime(2026, 1, 30, 9, 0, tzinfo=UTC), datetime(2026, 2, 2, 9, 0, tzinfo=UTC)),
        (datetime(2026, 2, 6, 9, 0, tzinfo=UTC), datetime(2026, 2, 9, 9, 0, tzinfo=UTC)),
        (datetime(2026, 2, 13, 9, 0, tzinfo=UTC), datetime(2026, 2, 16, 9, 0, tzinfo=UTC)),
    ]


def test_preview_crosses_leap_day_and_year_boundary() -> None:
    # 2028 is a leap year: 26 February plus seven days is 4 March.
    leap = recurring.series_preview(datetime(2028, 2, 26, 9, 0, tzinfo=UTC), 24, 2, 7)
    assert leap[1][0] == datetime(2028, 3, 4, 9, 0, tzinfo=UTC)
    # The same shift in non-leap 2026 lands on 5 March.
    plain = recurring.series_preview(datetime(2026, 2, 26, 9, 0, tzinfo=UTC), 24, 2, 7)
    assert plain[1][0] == datetime(2026, 3, 5, 9, 0, tzinfo=UTC)
    year = recurring.series_preview(datetime(2026, 12, 29, 9, 0, tzinfo=UTC), 24, 2, 7)
    assert year[1] == (
        datetime(2027, 1, 5, 9, 0, tzinfo=UTC),
        datetime(2027, 1, 6, 9, 0, tzinfo=UTC),
    )


def test_preview_normalises_offsets_to_utc() -> None:
    plus_two = timezone(timedelta(hours=2))
    windows = recurring.series_preview(datetime(2026, 2, 2, 11, 0, tzinfo=plus_two), 24, 2, 7)
    assert windows[0] == (
        datetime(2026, 2, 2, 9, 0, tzinfo=UTC),
        datetime(2026, 2, 3, 9, 0, tzinfo=UTC),
    )
    assert windows[1][0] == datetime(2026, 2, 9, 9, 0, tzinfo=UTC)


def test_preview_at_the_bounds() -> None:
    windows = recurring.series_preview(FIRST, 1, 52, 366)
    assert len(windows) == 52
    assert windows[0] == (FIRST, FIRST + timedelta(hours=1))
    assert windows[-1][0] == FIRST + timedelta(days=51 * 366)
    single = recurring.series_preview(FIRST, 24, 1, 1)
    assert single == [(FIRST, FIRST + timedelta(days=1))]


@pytest.mark.parametrize(
    ("duration_hours", "occurrences", "interval_days"),
    [
        (0, 4, 7),
        (-24, 4, 7),
        (True, 4, 7),
        (48, 0, 7),
        (48, 53, 7),
        (48, -1, 7),
        (48, True, 7),
        (48, 4, 0),
        (48, 4, 367),
        (48, 4, -7),
    ],
)
def test_preview_refuses_bad_shape(
    duration_hours: int, occurrences: int, interval_days: int
) -> None:
    with pytest.raises(ValidationError) as raised:
        recurring.series_preview(FIRST, duration_hours, occurrences, interval_days)
    assert raised.value.code == "bad_int"


def test_preview_refuses_naive_and_non_datetime_starts() -> None:
    with pytest.raises(ValidationError) as raised:
        recurring.series_preview(datetime(2026, 2, 2, 9, 0), 24, 2, 7)
    assert raised.value.code == "bad_time"
    with pytest.raises(ValidationError) as raised:
        recurring.series_preview("2026-02-02T09:00:00Z", 24, 2, 7)  # type: ignore[arg-type]
    assert raised.value.code == "bad_time"


def test_preview_refuses_series_past_last_instant() -> None:
    with pytest.raises(ValidationError) as raised:
        recurring.series_preview(datetime(9999, 12, 25, 9, 0, tzinfo=UTC), 24, 4, 7)
    assert raised.value.code == "bad_window"


# -- expanding -------------------------------------------------------------


def test_expand_weekly_kit_series_windows_quotes_and_notes(seeded: Store, actor: str) -> None:
    series = expand(seeded, actor, kits=["KIT-A"], note="Site generator")
    assert [row["occurrence"] for row in series] == [0, 1, 2, 3]
    assert [(row["starts_at"], row["ends_at"]) for row in series] == [
        ("2026-02-02T09:00:00Z", "2026-02-04T09:00:00Z"),
        ("2026-02-09T09:00:00Z", "2026-02-11T09:00:00Z"),
        ("2026-02-16T09:00:00Z", "2026-02-18T09:00:00Z"),
        ("2026-02-23T09:00:00Z", "2026-02-25T09:00:00Z"),
    ]
    for row in series:
        assert row["status"] == "draft"
        assert row["customer_code"] == "CUST-1"
        # Two days at (10000 + 4000) per occurrence; deposits 50000 + 20000.
        assert row["quoted_cents"] == 28000
        assert row["deposit_cents"] == 70000
        assert [line["asset_code"] for line in row["lines"]] == ["DRILL-1", "GEN-1"]
    assert [row["note"] for row in series] == [
        "Site generator (series occurrence 1 of 4)",
        "Site generator (series occurrence 2 of 4)",
        "Site generator (series occurrence 3 of 4)",
        "Site generator (series occurrence 4 of 4)",
    ]
    assert len({row["id"] for row in series}) == 4
    assert reservation_count(seeded) == 4


def test_expand_matches_preview_windows(seeded: Store, actor: str) -> None:
    first = datetime(2026, 1, 30, 9, 0, tzinfo=UTC)
    preview = recurring.series_preview(first, 72, 3, 7)
    series = expand(seeded, actor, assets=["GEN-1"], first=first, duration_hours=72, occurrences=3)
    for row, (starts_at, ends_at) in zip(series, preview, strict=True):
        assert row["starts_at"] == starts_at.strftime("%Y-%m-%dT%H:%M:%SZ")
        assert row["ends_at"] == ends_at.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_expand_combines_assets_and_kits_and_defaults_note(seeded: Store, actor: str) -> None:
    series = expand(seeded, actor, assets=["SAW-1"], kits=["KIT-A"], occurrences=2)
    for row in series:
        assert [line["asset_code"] for line in row["lines"]] == [
            "DRILL-1",
            "GEN-1",
            "SAW-1",
        ]
        # Two days at (10000 + 4000 + 2500); deposits 50000 + 20000 + 10000.
        assert row["quoted_cents"] == 33000
        assert row["deposit_cents"] == 80000
    assert series[0]["note"] == "Series occurrence 1 of 2"
    assert series[1]["note"] == "Series occurrence 2 of 2"


def test_expand_quote_uses_grace_per_occurrence(seeded: Store, actor: str) -> None:
    # 26 hours is one billable day under the two-hour grace; 27 is two.
    within = expand(seeded, actor, assets=["GEN-1"], duration_hours=26, occurrences=3)
    assert [row["quoted_cents"] for row in within] == [10000, 10000, 10000]
    assert within[0]["ends_at"] == "2026-02-03T11:00:00Z"
    past = expand(seeded, actor, assets=["GEN-1"], duration_hours=27, occurrences=2)
    assert [row["quoted_cents"] for row in past] == [20000, 20000]


def test_expand_single_occurrence_is_one_draft(seeded: Store, actor: str) -> None:
    series = expand(seeded, actor, assets=["GEN-1"], occurrences=1)
    assert len(series) == 1
    assert series[0]["occurrence"] == 0
    assert series[0]["note"] == "Series occurrence 1 of 1"


def test_expand_daily_interval_back_to_back(seeded: Store, actor: str) -> None:
    # A 24-hour hire repeated daily touches but never overlaps, so every
    # occurrence can confirm.
    series = expand(
        seeded, actor, assets=["GEN-1"], duration_hours=24, occurrences=3, interval_days=1
    )
    for row in series:
        assert bookings.confirm_reservation(seeded, actor, row["id"])["status"] == ("confirmed")


def test_expand_records_per_occurrence_and_series_audit(seeded: Store, actor: str) -> None:
    series = expand(seeded, actor, assets=["GEN-1"], occurrences=3)
    created = audit_actions(seeded, "reservation.created")
    assert [row["entity_id"] for row in created] == [row["id"] for row in series]
    series_rows = audit_actions(seeded, "reservation.series_created")
    assert len(series_rows) == 1
    assert series_rows[0]["actor"] == actor
    assert series_rows[0]["entity_id"] == series[0]["id"]
    assert "3 occurrence(s) every 7 day(s)" in series_rows[0]["detail"]


def test_expand_blocked_customer_drafts_but_cannot_confirm(seeded: Store, actor: str) -> None:
    series = expand(seeded, actor, customer="CUST-BAD", assets=["GEN-1"], occurrences=2)
    assert [row["status"] for row in series] == ["draft", "draft"]
    with pytest.raises(StateError) as raised:
        bookings.confirm_reservation(seeded, actor, series[0]["id"])
    assert raised.value.code == "customer_blocked"


def test_expand_hire_longer_than_interval_overlaps_and_conflicts_at_confirm(
    seeded: Store, actor: str
) -> None:
    # Ten-day hires starting weekly overlap by three days. Drafting the
    # series is allowed; confirming both occurrences is not.
    series = expand(
        seeded, actor, assets=["GEN-1"], duration_hours=240, occurrences=2, interval_days=7
    )
    assert series[0]["ends_at"] == "2026-02-12T09:00:00Z"
    assert series[1]["starts_at"] == "2026-02-09T09:00:00Z"
    bookings.confirm_reservation(seeded, actor, series[0]["id"])
    with pytest.raises(ConflictError) as raised:
        bookings.confirm_reservation(seeded, actor, series[1]["id"])
    assert raised.value.code == "booking_conflict"


# -- atomicity -------------------------------------------------------------


@pytest.mark.parametrize(
    ("customer", "assets", "kits", "error", "code"),
    [
        ("NOPE", ["GEN-1"], None, NotFoundError, "not_found"),
        ("CUST-1", ["NOPE"], None, NotFoundError, "not_found"),
        ("CUST-1", None, ["NOPE"], NotFoundError, "not_found"),
        ("CUST-1", ["DRILL-1"], ["KIT-A"], ValidationError, "duplicate_asset"),
        ("CUST-1", ["GEN-1", "GEN-1"], None, ValidationError, "duplicate_asset"),
        ("CUST-1", None, None, ValidationError, "empty_selection"),
        ("CUST-1", [], [], ValidationError, "empty_selection"),
    ],
)
def test_expand_refusal_creates_nothing(
    seeded: Store,
    actor: str,
    customer: str,
    assets: list[str] | None,
    kits: list[str] | None,
    error: type[Exception],
    code: str,
) -> None:
    with pytest.raises(error) as raised:
        expand(seeded, actor, customer=customer, assets=assets, kits=kits)
    assert raised.value.code == code  # type: ignore[attr-defined]
    assert reservation_count(seeded) == 0
    assert seeded.fetch_all("SELECT * FROM reservation_lines") == []
    assert audit_actions(seeded, "reservation.created") == []
    assert audit_actions(seeded, "reservation.series_created") == []


def test_expand_refusal_names_the_occurrence(seeded: Store, actor: str) -> None:
    with pytest.raises(NotFoundError) as raised:
        expand(seeded, actor, assets=["NOPE"], occurrences=4)
    assert raised.value.code == "not_found"
    assert "occurrence 1 of 4" in raised.value.message
    assert "2026-02-02T09:00:00Z" in raised.value.message
    assert "NOPE" in raised.value.message


def test_expand_retired_asset_refuses_whole_series(seeded: Store, actor: str) -> None:
    registry.set_asset_status(seeded, actor, "GEN-1", "retired")
    with pytest.raises(StateError) as raised:
        expand(seeded, actor, kits=["KIT-A"])
    assert raised.value.code == "asset_unavailable"
    assert reservation_count(seeded) == 0


def test_expand_rolls_back_earlier_occurrences_on_mid_series_failure(
    seeded: Store, actor: str
) -> None:
    # Every occurrence shares the same customer and assets, so ordinary
    # validation fails on the first occurrence or not at all. A trigger
    # that aborts the third insert stands in for a failure that only
    # surfaces mid-series: the first two drafts, their lines and their
    # audit rows must roll back with it, proving the nested per-
    # occurrence transactions join the outer one instead of committing.
    with seeded.transaction() as conn:
        conn.execute(
            "CREATE TRIGGER fail_third_occurrence BEFORE INSERT ON reservations "
            "WHEN NEW.starts_at = '2026-02-16T09:00:00Z' "
            "BEGIN SELECT RAISE(ABORT, 'simulated mid-series failure'); END"
        )
    with pytest.raises(sqlite3.Error):
        expand(seeded, actor, assets=["GEN-1"], occurrences=4)
    assert reservation_count(seeded) == 0
    assert seeded.fetch_all("SELECT * FROM reservation_lines") == []
    assert audit_actions(seeded, "reservation.created") == []
    assert audit_actions(seeded, "reservation.series_created") == []

    # The store is left usable and no partial state blocks a retry.
    with seeded.transaction() as conn:
        conn.execute("DROP TRIGGER fail_third_occurrence")
    series = expand(seeded, actor, assets=["GEN-1"], occurrences=4)
    assert len(series) == 4
    assert reservation_count(seeded) == 4


@pytest.mark.parametrize(
    ("duration_hours", "occurrences", "interval_days"),
    [(0, 4, 7), (48, 0, 7), (48, 53, 7), (48, 4, 0), (48, 4, 367)],
)
def test_expand_bad_shape_creates_nothing(
    seeded: Store, actor: str, duration_hours: int, occurrences: int, interval_days: int
) -> None:
    with pytest.raises(ValidationError) as raised:
        expand(
            seeded,
            actor,
            assets=["GEN-1"],
            duration_hours=duration_hours,
            occurrences=occurrences,
            interval_days=interval_days,
        )
    assert raised.value.code == "bad_int"
    assert reservation_count(seeded) == 0


def test_expand_refuses_bare_string_codes_and_blank_actor(seeded: Store, actor: str) -> None:
    with pytest.raises(ValidationError) as raised:
        recurring.expand_series(
            seeded,
            actor,
            "CUST-1",
            "GEN-1",
            None,
            FIRST,
            48,
            4,  # type: ignore[arg-type]
        )
    assert raised.value.code == "bad_code"
    with pytest.raises(ValidationError) as raised:
        expand(seeded, "  ", assets=["GEN-1"])
    assert raised.value.code == "blank"
    assert reservation_count(seeded) == 0


def test_expand_refuses_note_too_long_for_suffix(seeded: Store, actor: str) -> None:
    # 480 characters plus " (series occurrence 1 of 4)" exceeds the
    # 500-character note limit; the series is refused, not truncated.
    with pytest.raises(ValidationError) as raised:
        expand(seeded, actor, assets=["GEN-1"], note="x" * 480)
    assert raised.value.code == "too_long"
    assert reservation_count(seeded) == 0
    fits = expand(seeded, actor, assets=["GEN-1"], occurrences=1, note="x" * 470)
    assert len(fits[0]["note"]) <= 500


# -- cancelling ------------------------------------------------------------


def test_cancel_series_partial_outcomes(seeded: Store, actor: str) -> None:
    series = expand(seeded, actor, assets=["GEN-1"], occurrences=4)
    draft_id, confirmed_id, cancelled_id, fulfilled_id = (row["id"] for row in series)
    bookings.confirm_reservation(seeded, actor, confirmed_id)
    bookings.cancel_reservation(seeded, actor, cancelled_id)
    # Fulfilment normally arrives through a rental checkout; setting the
    # status directly is the shortest way to a terminal occurrence.
    with seeded.transaction() as conn:
        conn.execute("UPDATE reservations SET status = 'fulfilled' WHERE id = ?", (fulfilled_id,))

    outcomes = recurring.cancel_series(
        seeded, actor, [draft_id, confirmed_id, cancelled_id, fulfilled_id, 9999]
    )
    assert [(row["reservation_id"], row["outcome"]) for row in outcomes] == [
        (draft_id, "cancelled"),
        (confirmed_id, "cancelled"),
        (cancelled_id, "skipped"),
        (fulfilled_id, "skipped"),
        (9999, "skipped"),
    ]
    assert outcomes[0]["status"] == "cancelled"
    assert outcomes[0]["reason"] == ""
    assert outcomes[2]["status"] == "cancelled"
    assert "cannot be cancelled" in outcomes[2]["reason"]
    assert outcomes[3]["status"] == "fulfilled"
    assert "fulfilled" in outcomes[3]["reason"]
    assert outcomes[4]["status"] is None
    assert "9999" in outcomes[4]["reason"]

    # The cancellable occurrences really cancelled; the rest are untouched.
    assert bookings.get_reservation(seeded, draft_id)["status"] == "cancelled"
    assert bookings.get_reservation(seeded, confirmed_id)["status"] == "cancelled"
    assert bookings.get_reservation(seeded, fulfilled_id)["status"] == "fulfilled"


def test_cancel_series_duplicate_id_reports_each_position(seeded: Store, actor: str) -> None:
    series = expand(seeded, actor, assets=["GEN-1"], occurrences=1)
    reservation_id = series[0]["id"]
    outcomes = recurring.cancel_series(seeded, actor, [reservation_id, reservation_id])
    assert [row["outcome"] for row in outcomes] == ["cancelled", "skipped"]
    assert outcomes[1]["status"] == "cancelled"


def test_cancel_series_empty_list_is_a_noop(seeded: Store, actor: str) -> None:
    assert recurring.cancel_series(seeded, actor, []) == []


@pytest.mark.parametrize("bad_ids", [[0], [-1], [True], ["3"], [1.5]])
def test_cancel_series_malformed_ids_cancel_nothing(
    seeded: Store, actor: str, bad_ids: list
) -> None:
    series = expand(seeded, actor, assets=["GEN-1"], occurrences=1)
    with pytest.raises(ValidationError) as raised:
        recurring.cancel_series(seeded, actor, [series[0]["id"], *bad_ids])
    assert raised.value.code == "bad_int"
    assert bookings.get_reservation(seeded, series[0]["id"])["status"] == "draft"


def test_cancel_series_refuses_bare_string_and_blank_actor(seeded: Store, actor: str) -> None:
    series = expand(seeded, actor, assets=["GEN-1"], occurrences=1)
    with pytest.raises(ValidationError) as raised:
        recurring.cancel_series(seeded, actor, str(series[0]["id"]))  # type: ignore[arg-type]
    assert raised.value.code == "bad_int"
    with pytest.raises(ValidationError) as raised:
        recurring.cancel_series(seeded, "  ", [series[0]["id"]])
    assert raised.value.code == "blank"
    assert bookings.get_reservation(seeded, series[0]["id"])["status"] == "draft"


def test_cancel_series_rerun_after_partial_is_safe(seeded: Store, actor: str) -> None:
    # Re-running a batch whose first run partly succeeded reports the
    # already-cancelled ids as skipped instead of failing.
    series = expand(seeded, actor, assets=["GEN-1"], occurrences=3)
    ids = [row["id"] for row in series]
    first = recurring.cancel_series(seeded, actor, ids)
    assert [row["outcome"] for row in first] == ["cancelled"] * 3
    second = recurring.cancel_series(seeded, actor, ids)
    assert [row["outcome"] for row in second] == ["skipped"] * 3
    assert all(row["status"] == "cancelled" for row in second)


def test_preview_huge_duration_is_typed() -> None:
    with pytest.raises(ValidationError) as caught:
        recurring.series_preview(FIRST, 10**30, 2, 7)
    assert caught.value.code == "bad_int"


def test_cancel_series_huge_id_cancels_nothing(seeded: Store, actor: str) -> None:
    series = expand(seeded, actor, assets=["GEN-1"], occurrences=1)
    with pytest.raises(ValidationError) as caught:
        recurring.cancel_series(seeded, actor, [series[0]["id"], 10**30])
    assert caught.value.code == "bad_int"
    assert bookings.get_reservation(seeded, series[0]["id"])["status"] == "draft"


def test_cancel_series_unbounded_batch_refused(seeded: Store, actor: str) -> None:
    with pytest.raises(ValidationError) as caught:
        recurring.cancel_series(seeded, actor, list(range(1, 1002)))
    assert caught.value.code == "too_many_ids"
