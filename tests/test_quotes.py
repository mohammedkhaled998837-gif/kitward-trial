from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from conftest import START, UTC, at, seed_registry_fleet
from kitward import bookings, maintenance, pricing, quotes, registry, transfers
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.store import Store
from kitward.timeparse import parse_instant

# START is Monday 2026-02-02 09:00 UTC; that week's Friday is 2026-02-06.
FRIDAY = datetime(2026, 2, 6, 9, 0, tzinfo=UTC)
NOW = datetime(2026, 1, 20, 12, 0, tzinfo=UTC)


@pytest.fixture()
def seeded(store: Store, actor: str) -> Store:
    seed_registry_fleet(
        store,
        actor,
        ["GEN-1", "GEN-2", "DRILL-1", "SAW-1", "PUMP-1"],
        ["KIT-A", "KIT-B"],
    )
    return store


def quote(store: Store, **overrides: Any) -> dict[str, Any]:
    request: dict[str, Any] = {
        "customer_code": "CUST-1",
        "starts_at": START,
        "ends_at": at(days=2),
        "asset_codes": ["GEN-1"],
        "now": NOW,
    }
    request.update(overrides)
    return quotes.quote_reservation(store, **request)


def row_counts(store: Store) -> dict[str, int]:
    return {
        table: int(store.fetch_one(f"SELECT COUNT(*) AS n FROM {table}")["n"])  # noqa: S608
        for table in ("reservations", "reservation_lines", "audit_log")
    }


def confirm_booking(
    store: Store, actor: str, asset: str, starts: datetime, ends: datetime
) -> dict[str, Any]:
    draft = bookings.create_reservation(store, actor, "CUST-1", starts, ends, asset_codes=[asset])
    return bookings.confirm_reservation(store, actor, int(draft["id"]))


# ---------------------------------------------------------------------------
# Pricing
# ---------------------------------------------------------------------------


def test_plain_quote_prices_days_rates_and_deposit(seeded: Store) -> None:
    result = quote(seeded, asset_codes=["GEN-1", "DRILL-1"])
    assert result["customer_code"] == "CUST-1"
    assert result["customer_blocked"] is False
    assert result["starts_at"] == "2026-02-02T09:00:00Z"
    assert result["ends_at"] == "2026-02-04T09:00:00Z"
    assert result["days"] == 2
    # (100.00 + 40.00) a day for two days; deposits 500.00 + 200.00.
    assert result["base_cents"] == 28000
    assert result["weekend_uplift_cents"] == 0
    assert result["discount_cents"] == 0
    assert result["quoted_cents"] == 28000
    assert result["rental_cents"] == 28000
    assert result["deposit_cents"] == 70000
    assert result["upfront_cents"] == 98000
    assert result["available"] is True
    assert result["bookable"] is True
    assert result["unavailable_asset_codes"] == []
    assert result["lines"] == [
        {
            "asset_code": "DRILL-1",
            "name": "Rotary drill",
            "daily_rate_cents": 4000,
            "deposit_cents": 20000,
            "available": True,
            "blocking": None,
        },
        {
            "asset_code": "GEN-1",
            "name": "Generator 5kW",
            "daily_rate_cents": 10000,
            "deposit_cents": 50000,
            "available": True,
            "blocking": None,
        },
    ]


def test_quote_validity_is_the_period_the_shop_enters(seeded: Store) -> None:
    result = quote(seeded, validity_hours=48)
    assert result["quoted_at"] == "2026-01-20T12:00:00Z"
    assert result["valid_until"] == "2026-01-22T12:00:00Z"


def test_quote_without_entered_validity_reads_not_set(seeded: Store) -> None:
    result = quote(seeded)
    assert result["valid_until"] is None
    entered = quotes.quote_reservation(
        seeded, "CUST-1", START, at(days=1), asset_codes=["GEN-1"], validity_hours=72
    )
    span = parse_instant(entered["valid_until"]) - parse_instant(entered["quoted_at"])
    assert span == timedelta(hours=72)


@pytest.mark.parametrize("validity_hours", [0, -1, 24 * 365 + 1, True, "48"])
def test_quote_refuses_an_unusable_validity_period(seeded: Store, validity_hours: object) -> None:
    with pytest.raises(ValidationError) as raised:
        quote(seeded, validity_hours=validity_hours)
    assert raised.value.code == "bad_int"


def test_grace_period_matches_reservation_billing(seeded: Store) -> None:
    within_grace = quote(seeded, ends_at=at(hours=26))
    assert within_grace["days"] == 1
    assert within_grace["quoted_cents"] == 10000
    past_grace = quote(seeded, ends_at=at(hours=26, seconds=1))
    assert past_grace["days"] == 2
    assert past_grace["quoted_cents"] == 20000


def test_kit_expands_and_pricing_rule_breaks_down(seeded: Store) -> None:
    # Friday 09:00 to Monday 09:00 bills Fri, Sat and Sun blocks for
    # KIT-A at 140.00/day: base 420.00, 25% uplift on the two weekend
    # days adds 70.00, then 10% customer discount takes 49.00 off.
    result = quote(
        seeded,
        starts_at=FRIDAY,
        ends_at=FRIDAY + timedelta(days=3),
        asset_codes=None,
        kit_codes=["KIT-A"],
        pricing_rule=pricing.PricingRule(weekend_uplift_percent=25, customer_discount_percent=10),
    )
    assert [line["asset_code"] for line in result["lines"]] == ["DRILL-1", "GEN-1"]
    assert result["days"] == 3
    assert result["base_cents"] == 42000
    assert result["weekend_uplift_cents"] == 7000
    assert result["discount_cents"] == 4900
    assert result["quoted_cents"] == 44100
    assert result["deposit_cents"] == 70000
    assert result["upfront_cents"] == 114100


def test_quote_agrees_with_the_reservation_it_previews(seeded: Store, actor: str) -> None:
    rule = pricing.PricingRule(weekend_uplift_percent=25, customer_discount_percent=10)
    result = quote(
        seeded,
        starts_at=FRIDAY,
        ends_at=FRIDAY + timedelta(days=3),
        asset_codes=None,
        kit_codes=["KIT-A"],
        pricing_rule=rule,
    )
    draft = bookings.create_reservation(
        seeded,
        actor,
        "CUST-1",
        FRIDAY,
        FRIDAY + timedelta(days=3),
        kit_codes=["KIT-A"],
        pricing_rule=rule,
    )
    assert draft["quoted_cents"] == result["quoted_cents"] == 44100
    assert draft["deposit_cents"] == result["deposit_cents"]
    assert [
        (line["asset_code"], line["daily_rate_cents"], line["deposit_cents"])
        for line in draft["lines"]
    ] == [
        (line["asset_code"], line["daily_rate_cents"], line["deposit_cents"])
        for line in result["lines"]
    ]


# ---------------------------------------------------------------------------
# Nothing is written
# ---------------------------------------------------------------------------


def test_quoting_writes_nothing(seeded: Store, actor: str) -> None:
    confirm_booking(seeded, actor, "GEN-2", START, at(days=2))
    before = row_counts(seeded)
    quote(seeded, asset_codes=["GEN-1", "DRILL-1"])
    quote(seeded, asset_codes=["GEN-2"])  # blocked window: still no write
    quotes.compare_quotes(
        seeded,
        [
            {
                "customer_code": "CUST-1",
                "starts_at": START,
                "ends_at": at(days=1),
                "asset_codes": ["SAW-1"],
            },
            {
                "customer_code": "CUST-1",
                "starts_at": START,
                "ends_at": at(days=1),
                "asset_codes": ["NOPE-1"],
            },
        ],
        now=NOW,
    )
    with pytest.raises(NotFoundError):
        quote(seeded, asset_codes=["NOPE-1"])
    assert row_counts(seeded) == before


# ---------------------------------------------------------------------------
# Validation matches drafting a reservation
# ---------------------------------------------------------------------------


def test_unknown_customer_asset_and_kit_are_refused(seeded: Store) -> None:
    with pytest.raises(NotFoundError):
        quote(seeded, customer_code="CUST-9")
    with pytest.raises(NotFoundError):
        quote(seeded, asset_codes=["NOPE-1"])
    with pytest.raises(NotFoundError):
        quote(seeded, asset_codes=None, kit_codes=["KIT-Z"])


def test_duplicate_selection_is_refused_however_it_arrives(seeded: Store) -> None:
    with pytest.raises(ValidationError) as direct:
        quote(seeded, asset_codes=["GEN-1", "GEN-1"])
    assert direct.value.code == "duplicate_asset"
    with pytest.raises(ValidationError) as via_kit:
        quote(seeded, asset_codes=["DRILL-1"], kit_codes=["KIT-A"])
    assert via_kit.value.code == "duplicate_asset"
    with pytest.raises(ValidationError) as two_kits:
        quote(seeded, asset_codes=None, kit_codes=["KIT-A", "KIT-B"])
    assert two_kits.value.code == "duplicate_asset"


def test_empty_selection_is_refused(seeded: Store) -> None:
    with pytest.raises(ValidationError) as error:
        quote(seeded, asset_codes=None, kit_codes=None)
    assert error.value.code == "empty_selection"
    with pytest.raises(ValidationError):
        quote(seeded, asset_codes=[], kit_codes=[])


def test_retired_and_lost_assets_cannot_be_quoted(seeded: Store, actor: str) -> None:
    registry.set_asset_status(seeded, actor, "SAW-1", "retired")
    registry.set_asset_status(seeded, actor, "PUMP-1", "lost")
    for code in ("SAW-1", "PUMP-1"):
        with pytest.raises(StateError) as error:
            quote(seeded, asset_codes=[code])
        assert error.value.code == "asset_unavailable"


def test_bad_window_and_naive_times_are_refused(seeded: Store) -> None:
    with pytest.raises(ValidationError) as backwards:
        quote(seeded, ends_at=START)
    assert backwards.value.code == "bad_window"
    with pytest.raises(ValidationError) as naive:
        quote(seeded, starts_at=datetime(2026, 2, 2, 9, 0))
    assert naive.value.code == "bad_time"
    with pytest.raises(ValidationError) as naive_now:
        quote(seeded, now=datetime(2026, 1, 20, 12, 0))
    assert naive_now.value.code == "bad_time"


def test_bare_string_codes_and_bad_rule_are_refused(seeded: Store) -> None:
    with pytest.raises(ValidationError) as bare:
        quote(seeded, asset_codes="GEN-1")
    assert bare.value.code == "bad_code"
    with pytest.raises(ValidationError) as rule:
        quote(seeded, pricing_rule="weekend")
    assert rule.value.code == "bad_pricing_rule"


def test_fractional_or_overflowing_now_is_refused(seeded: Store) -> None:
    with pytest.raises(ValidationError) as fractional:
        quote(seeded, now=NOW.replace(microsecond=500000))
    assert fractional.value.code == "bad_time"
    with pytest.raises(ValidationError) as overflow:
        quote(seeded, now=datetime(9999, 12, 31, 12, 0, tzinfo=UTC), validity_hours=48)
    assert overflow.value.code == "bad_time"


def test_quote_selection_is_capped_like_a_reservation(seeded: Store) -> None:
    with pytest.raises(ValidationError) as error:
        quote(seeded, asset_codes=[f"ASSET-{i}" for i in range(1001)])
    assert error.value.code == "selection_too_large"


def test_compare_request_with_a_non_string_key_is_captured(seeded: Store) -> None:
    results = quotes.compare_quotes(
        seeded,
        [
            {
                1: "typo",
                "customer_code": "CUST-1",
                "starts_at": START,
                "ends_at": at(days=1),
                "asset_codes": ["GEN-1"],
            }
        ],
        now=NOW,
    )
    assert results[0]["ok"] is False
    assert results[0]["error"] == "unknown_field"


def test_blocked_customer_is_quoted_but_not_bookable(seeded: Store) -> None:
    result = quote(seeded, customer_code="CUST-BAD")
    assert result["quoted_cents"] == 20000
    assert result["customer_blocked"] is True
    assert result["available"] is True
    assert result["bookable"] is False


# ---------------------------------------------------------------------------
# Availability assessment
# ---------------------------------------------------------------------------


def test_asset_in_maintenance_quotes_but_reports_status(seeded: Store, actor: str) -> None:
    registry.set_asset_status(seeded, actor, "GEN-1", "maintenance")
    result = quote(seeded, asset_codes=["GEN-1", "SAW-1"])
    assert result["quoted_cents"] == 25000
    assert result["available"] is False
    assert result["bookable"] is False
    assert result["unavailable_asset_codes"] == ["GEN-1"]
    gen_line, saw_line = result["lines"]
    assert gen_line["available"] is False
    assert gen_line["blocking"]["kind"] == "status"
    assert gen_line["blocking"]["status"] == "maintenance"
    assert gen_line["blocking"]["id"] is None
    assert saw_line["available"] is True
    assert saw_line["blocking"] is None


def test_confirmed_booking_blocks_but_draft_and_touching_do_not(seeded: Store, actor: str) -> None:
    confirmed = confirm_booking(seeded, actor, "GEN-1", START, at(days=2))
    bookings.create_reservation(seeded, actor, "CUST-1", START, at(days=2), asset_codes=["DRILL-1"])
    result = quote(seeded, asset_codes=["GEN-1", "DRILL-1"])
    assert result["unavailable_asset_codes"] == ["GEN-1"]
    blocking = result["lines"][1]["blocking"]
    assert blocking["kind"] == "booking"
    assert blocking["id"] == confirmed["id"]
    assert blocking["status"] == "confirmed"
    assert blocking["starts_at"] == "2026-02-02T09:00:00Z"
    assert blocking["ends_at"] == "2026-02-04T09:00:00Z"
    # The half-open window starting exactly when the booking ends is free.
    touching = quote(seeded, starts_at=at(days=2), ends_at=at(days=3))
    assert touching["available"] is True
    assert touching["lines"][0]["blocking"] is None


def test_maintenance_order_blocks_the_window(seeded: Store, actor: str) -> None:
    order = maintenance.schedule_maintenance(
        seeded, actor, "SAW-1", "blade service", at(days=1), at(days=3)
    )
    result = quote(seeded, asset_codes=["SAW-1"])
    assert result["available"] is False
    blocking = result["lines"][0]["blocking"]
    assert blocking["kind"] == "maintenance"
    assert blocking["id"] == order["id"]
    assert blocking["status"] == "scheduled"
    assert "maintenance" in blocking["reason"]


def test_planned_transfer_blocks_the_window(seeded: Store, actor: str) -> None:
    transfer = transfers.plan_transfer(seeded, actor, "DRILL-1", "NORTH", at(days=1), at(days=2))
    result = quote(seeded, asset_codes=["DRILL-1"])
    assert result["available"] is False
    blocking = result["lines"][0]["blocking"]
    assert blocking["kind"] == "transfer"
    assert blocking["id"] == transfer["id"]
    assert blocking["status"] == "planned"
    assert "transfer" in blocking["reason"]


def test_status_outranks_booking_as_the_reported_reason(seeded: Store, actor: str) -> None:
    confirm_booking(seeded, actor, "GEN-1", START, at(days=2))
    registry.set_asset_status(seeded, actor, "GEN-1", "maintenance")
    result = quote(seeded)
    assert result["lines"][0]["blocking"]["kind"] == "status"


# ---------------------------------------------------------------------------
# Comparing quotes
# ---------------------------------------------------------------------------


def request(label: str, asset: str, days: int = 1) -> dict[str, Any]:
    return {
        "label": label,
        "customer_code": "CUST-1",
        "starts_at": START,
        "ends_at": at(days=days),
        "asset_codes": [asset],
    }


def test_compare_sorts_cheapest_first_and_keeps_labels(seeded: Store) -> None:
    results = quotes.compare_quotes(
        seeded,
        [
            request("big generator, two days", "GEN-2", days=2),
            request("saw, one day", "SAW-1"),
            request("generator, one day", "GEN-1"),
        ],
        now=NOW,
    )
    assert [entry["label"] for entry in results] == [
        "saw, one day",
        "generator, one day",
        "big generator, two days",
    ]
    assert [entry["index"] for entry in results] == [1, 2, 0]
    assert [entry["quote"]["quoted_cents"] for entry in results] == [2500, 10000, 30000]
    assert all(entry["ok"] for entry in results)
    assert all(entry["quote"]["valid_until"] is None for entry in results)


def test_compare_ties_break_on_deposit_then_input_order(seeded: Store) -> None:
    results = quotes.compare_quotes(
        seeded,
        [
            request("generator first", "GEN-1"),
            request("pump", "PUMP-1"),
            request("generator again", "GEN-1"),
        ],
        now=NOW,
    )
    # All three quote 100.00 for the day; the pump's 100.00 deposit
    # beats the generator's 500.00, and the two generator requests keep
    # their input order.
    assert [entry["label"] for entry in results] == [
        "pump",
        "generator first",
        "generator again",
    ]


def test_compare_captures_each_bad_request_and_still_answers(seeded: Store) -> None:
    results = quotes.compare_quotes(
        seeded,
        [
            {
                "label": "unknown asset",
                "customer_code": "CUST-1",
                "starts_at": START,
                "ends_at": at(days=1),
                "asset_codes": ["NOPE-1"],
            },
            request("saw", "SAW-1"),
            {"label": "missing window", "customer_code": "CUST-1", "asset_codes": ["GEN-1"]},
            {
                "label": "typo field",
                "customer_code": "CUST-1",
                "starts_at": START,
                "ends_at": at(days=1),
                "assets": ["GEN-1"],
            },
            {
                "label": "bare codes",
                "customer_code": "CUST-1",
                "starts_at": START,
                "ends_at": at(days=1),
                "asset_codes": "GEN-1",
            },
            "not a request",
            request("generator", "GEN-1"),
        ],
        now=NOW,
    )
    successes = [entry for entry in results if entry["ok"]]
    failures = [entry for entry in results if not entry["ok"]]
    assert [entry["label"] for entry in successes] == ["saw", "generator"]
    assert [entry["index"] for entry in failures] == [0, 2, 3, 4, 5]
    by_index = {entry["index"]: entry for entry in failures}
    assert by_index[0]["error"] == "not_found"
    assert by_index[0]["exit_status"] == 1
    assert by_index[2]["error"] == "missing_field"
    assert by_index[2]["exit_status"] == 2
    assert by_index[3]["error"] == "unknown_field"
    assert by_index[4]["error"] == "bad_code"
    assert by_index[5]["error"] == "bad_request"
    assert all(entry["message"] for entry in failures)


def test_compare_of_nothing_is_empty_and_huge_comparisons_are_refused(
    seeded: Store,
) -> None:
    assert quotes.compare_quotes(seeded, [], now=NOW) == []
    with pytest.raises(ValidationError) as error:
        quotes.compare_quotes(seeded, [request(f"r{i}", "SAW-1") for i in range(101)], now=NOW)
    assert error.value.code == "too_many_requests"


def test_compare_absurd_request_value_is_typed_failure(seeded: Store) -> None:
    results = quotes.compare_quotes(seeded, [10**5000], now=NOW)  # type: ignore[list-item]
    assert results[0]["ok"] is False
    assert results[0]["error"] == "bad_request"
