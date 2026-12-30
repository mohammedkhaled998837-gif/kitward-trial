"""Property laws for quotes: pricing, blockers, comparison, no writes."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from conftest import START, UTC, OffsetlessTz, raises_code, seed_fleet
from kitward import bookings, pricing, quotes
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.store import Store
from seeders import (
    insert_asset,
    insert_maintenance,
    insert_reservation,
    insert_transfer,
    set_asset_status,
)

NOW = datetime(2026, 1, 20, 12, 0, tzinfo=UTC)
RATES = {
    "GEN-1": (10000, 50000),
    "GEN-2": (15000, 75000),
    "DRILL-1": (4000, 20000),
    "SAW-1": (2500, 10000),
}
TABLES = [
    "customers",
    "assets",
    "kits",
    "kit_items",
    "reservations",
    "reservation_lines",
    "maintenance_orders",
    "transfers",
    "audit_log",
]


@pytest.fixture()
def seeded(store: Store) -> Store:
    seed_fleet(store, kits=True)
    return store


def snapshot(store: Store) -> tuple[int, ...]:
    count = "SELECT COUNT(*) AS n FROM {}"
    return tuple(int(store.fetch_one(count.format(t))["n"]) for t in TABLES)


def quote(store: Store, **overrides: Any) -> dict[str, Any]:
    request: dict[str, Any] = {
        "customer_code": "CUST-1",
        "starts_at": START,
        "ends_at": START + timedelta(days=2),
        "asset_codes": ["GEN-1"],
        "now": NOW,
    }
    request.update(overrides)
    return quotes.quote_reservation(store, **request)


percent = lambda cents, value: (cents * value + 50) // 100  # noqa: E731


def modelled(
    starts: datetime, ends: datetime, codes: list[str], rule: pricing.PricingRule | None
) -> dict[str, int]:
    elapsed = int((ends - starts).total_seconds())
    days = max(1, (elapsed - 7200 + 86399) // 86400)
    daily = sum(RATES[code][0] for code in codes)
    base = days * daily
    uplift = discount = 0
    if rule is not None:
        weekend = sum(
            1
            for index in range(days)
            if (starts.astimezone(UTC) + timedelta(days=index)).weekday() >= 5
        )
        uplift = weekend * percent(daily, rule.weekend_uplift_percent)
        subtotal = base + uplift
        threshold = rule.long_rental_threshold_days
        long_discount = (
            percent(subtotal, rule.long_rental_discount_percent)
            if threshold is not None and days >= threshold
            else 0
        )
        customer_discount = percent(subtotal - long_discount, rule.customer_discount_percent)
        discount = long_discount + customer_discount
    quoted = base + uplift - discount
    deposit = sum(RATES[code][1] for code in codes)
    return {
        "days": days,
        "base_cents": base,
        "weekend_uplift_cents": uplift,
        "discount_cents": discount,
        "quoted_cents": quoted,
        "rental_cents": quoted,
        "deposit_cents": deposit,
        "upfront_cents": quoted + deposit,
    }


def test_random_quotes_match_the_first_principles_model(seeded: Store) -> None:
    rng = random.Random(20260202)
    before = snapshot(seeded)
    codes = sorted(RATES)
    for case in range(300):
        selected = rng.sample(codes, rng.randint(1, len(codes)))
        starts = START + timedelta(days=rng.randint(-20, 40), hours=rng.randint(0, 23))
        seconds = rng.choice(
            [1, 3600, 86399, 86400, 93600, 93601, 172800, rng.randint(1, 12 * 86400)]
        )
        ends = starts + timedelta(seconds=seconds)
        rule = (
            None
            if case % 4 == 0
            else pricing.PricingRule(
                weekend_uplift_percent=rng.randint(0, 200),
                long_rental_threshold_days=rng.choice([None, 2, 3, 5, 10]),
                long_rental_discount_percent=rng.randint(0, 90),
                customer_discount_percent=rng.randint(0, 90),
            )
        )
        blocked = case % 5 == 0
        result = quote(
            seeded,
            customer_code="CUST-BAD" if blocked else "CUST-1",
            starts_at=starts,
            ends_at=ends,
            asset_codes=selected,
            pricing_rule=rule,
        )
        expected = modelled(starts, ends, selected, rule)
        assert {field: result[field] for field in expected} == expected
        assert [line["asset_code"] for line in result["lines"]] == sorted(selected)
        assert [(line["daily_rate_cents"], line["deposit_cents"]) for line in result["lines"]] == [
            RATES[code] for code in sorted(selected)
        ]
        assert result["customer_blocked"] is blocked
        assert result["available"] is True
        assert result["bookable"] is not blocked
        assert result["unavailable_asset_codes"] == []
        assert result["quoted_at"] == "2026-01-20T12:00:00Z"
        assert result["valid_until"] is None
    assert snapshot(seeded) == before


def test_selection_representations_quote_identically(seeded: Store) -> None:
    before = snapshot(seeded)
    whole = quote(seeded, asset_codes=["SAW-1", "GEN-1", "DRILL-1"])
    assert whole == quote(seeded, asset_codes=("DRILL-1", "SAW-1", "GEN-1"))
    assert whole == quote(seeded, asset_codes=["SAW-1"], kit_codes=["KIT-A"])
    assert quote(seeded, asset_codes=None, kit_codes=["KIT-B"]) == quote(
        seeded, asset_codes=["DRILL-1", "GEN-2"]
    )
    # Surrounding whitespace is stripped from every code, customer too.
    assert quote(seeded, customer_code=" CUST-1 ", asset_codes=[" GEN-1 "]) == quote(seeded)
    for overrides, code in (
        ({"asset_codes": ["GEN-1", "GEN-1"]}, "duplicate_asset"),
        ({"asset_codes": ["DRILL-1"], "kit_codes": ["KIT-B"]}, "duplicate_asset"),
        ({"asset_codes": None, "kit_codes": ["KIT-A", "KIT-B"]}, "duplicate_asset"),
        ({"asset_codes": None, "kit_codes": ["KIT-EMPTY"]}, "empty_kit"),
        ({"asset_codes": [], "kit_codes": []}, "empty_selection"),
    ):
        with raises_code(ValidationError, code):
            quote(seeded, **overrides)
    assert snapshot(seeded) == before


def test_every_blocker_kind_status_and_position(seeded: Store) -> None:
    blocker_start = START + timedelta(days=8)
    blocker_end = blocker_start + timedelta(days=2)
    positions = [(-2, 0), (-1, 1), (0, 1), (1, 3), (2, 4), (-1, 3)]
    kinds = {
        "booking": ("draft confirmed fulfilled cancelled expired", {"confirmed", "fulfilled"}),
        "maintenance": ("scheduled in_progress done cancelled", {"scheduled", "in_progress"}),
        "transfer": ("planned in_transit received cancelled", {"planned", "in_transit"}),
    }
    cases = blocked_cases = serial = 0
    for kind, (statuses, live) in kinds.items():
        for status in statuses.split():
            for position, (from_day, to_day) in enumerate(positions):
                serial += 1
                code = f"A-{serial:03d}"
                asset_id = insert_asset(seeded, code, 1, 1)
                if kind == "booking":
                    blocker_id = insert_reservation(
                        seeded,
                        1,
                        [(asset_id, 10000)],
                        starts_at="2026-02-10T09:00:00Z",
                        ends_at="2026-02-12T09:00:00Z",
                        status=status,
                        quoted_cents=20000,
                    )
                elif kind == "maintenance":
                    insert_maintenance(seeded, asset_id, blocker_start, blocker_end, status)
                    blocker_id = int(
                        seeded.fetch_one("SELECT MAX(id) AS id FROM maintenance_orders")["id"]
                    )
                else:
                    insert_transfer(seeded, asset_id, blocker_start, blocker_end, status)
                    blocker_id = int(seeded.fetch_one("SELECT MAX(id) AS id FROM transfers")["id"])
                starts = blocker_start + timedelta(days=from_day, hours=12 if position == 2 else 0)
                result = quote(
                    seeded,
                    starts_at=starts,
                    ends_at=blocker_start + timedelta(days=to_day),
                    asset_codes=[code],
                )
                expected = status in live and position in {1, 2, 3, 5}
                cases += 1
                blocked_cases += expected
                assert result["available"] is not expected, (kind, status, position)
                assert result["bookable"] is not expected
                assert result["unavailable_asset_codes"] == ([code] if expected else [])
                blocking = result["lines"][0]["blocking"]
                if expected:
                    assert blocking["kind"] == kind
                    assert blocking["id"] == blocker_id
                    assert blocking["status"] == status
                    assert blocking["starts_at"] == "2026-02-10T09:00:00Z"
                    assert blocking["ends_at"] == "2026-02-12T09:00:00Z"
                    assert code in blocking["reason"]
                else:
                    assert blocking is None
    assert (cases, blocked_cases) == (78, 24)


def test_blocker_priority_and_earliest_booking_win(seeded: Store) -> None:
    def book(asset: int, start: str, end: str) -> int:
        return insert_reservation(
            seeded, 1, [(asset, 10000)], starts_at=start, ends_at=end, quoted_cents=20000
        )

    book(1, "2026-02-03T09:00:00Z", "2026-02-05T09:00:00Z")
    earliest = book(1, "2026-02-02T09:00:00Z", "2026-02-04T09:00:00Z")
    book(1, "2026-02-02T09:00:00Z", "2026-02-03T09:00:00Z")
    insert_maintenance(seeded, 1, START, START + timedelta(days=2), "scheduled")
    insert_transfer(seeded, 1, START, START + timedelta(days=2), "planned")
    book(4, "2026-02-02T09:00:00Z", "2026-02-04T09:00:00Z")  # other asset
    set_asset_status(seeded, "GEN-1", "maintenance")
    assert quote(seeded)["lines"][0]["blocking"]["kind"] == "status"
    set_asset_status(seeded, "GEN-1", "available")
    blocking = quote(seeded)["lines"][0]["blocking"]
    assert (blocking["kind"], blocking["id"]) == ("booking", earliest)
    with seeded.transaction() as conn:
        conn.execute("UPDATE reservations SET status = 'cancelled' WHERE id != 4")
    assert quote(seeded)["lines"][0]["blocking"]["kind"] == "maintenance"
    with seeded.transaction() as conn:
        conn.execute("UPDATE maintenance_orders SET status = 'done'")
    assert quote(seeded)["lines"][0]["blocking"]["kind"] == "transfer"
    with seeded.transaction() as conn:
        conn.execute("UPDATE transfers SET status = 'cancelled'")
    result = quote(seeded)
    assert result["available"] is True and result["lines"][0]["blocking"] is None


def test_quote_agrees_with_draft_and_draft_does_not_block(seeded: Store, actor: str) -> None:
    selections: list[dict[str, Any]] = [
        {"asset_codes": ["GEN-1"]},
        {"asset_codes": ["SAW-1", "DRILL-1"]},
        {"asset_codes": None, "kit_codes": ["KIT-A"]},
        {"asset_codes": ["SAW-1"], "kit_codes": ["KIT-B"]},
    ]
    rules = [
        None,
        pricing.PricingRule(weekend_uplift_percent=25, customer_discount_percent=10),
        pricing.PricingRule(
            weekend_uplift_percent=33,
            long_rental_threshold_days=3,
            long_rental_discount_percent=15,
            customer_discount_percent=7,
        ),
    ]
    checked = 0
    for selection in selections:
        for rule in rules:
            for days in (1, 3, 7):
                starts = START + timedelta(days=checked)
                ends = starts + timedelta(days=days, hours=2)
                result = quote(
                    seeded, starts_at=starts, ends_at=ends, pricing_rule=rule, **selection
                )
                draft = bookings.create_reservation(
                    seeded, actor, "CUST-1", starts, ends, pricing_rule=rule, **selection
                )
                assert draft["status"] == "draft"
                for field in ("quoted_cents", "deposit_cents", "starts_at", "ends_at"):
                    assert draft[field] == result[field]
                lines = lambda rows: [  # noqa: E731
                    (r["asset_code"], r["daily_rate_cents"], r["deposit_cents"]) for r in rows
                ]
                assert lines(draft["lines"]) == lines(result["lines"])
                if rule is not None:
                    for field in ("days", "base_cents", "weekend_uplift_cents", "discount_cents"):
                        assert draft[field] == result[field]
                assert (
                    quote(seeded, starts_at=starts, ends_at=ends, pricing_rule=rule, **selection)
                    == result
                )
                checked += 1
    assert checked == 36


def test_compare_orders_successes_then_failures_exactly(seeded: Store) -> None:
    rng = random.Random(48)
    requests: list[Any] = []
    expected_quotes: dict[int, dict[str, Any]] = {}
    for index in range(40):
        codes = rng.sample(sorted(RATES), rng.randint(1, 3))
        starts = START + timedelta(days=rng.randint(0, 20))
        request: dict[str, Any] = {
            "customer_code": rng.choice(["CUST-1", "CUST-2", "CUST-BAD"]),
            "starts_at": starts,
            "ends_at": starts + timedelta(days=rng.randint(1, 6)),
            "asset_codes": codes,
        }
        expected_quotes[index] = quotes.quote_reservation(seeded, now=NOW, **request)
        if index % 4:
            request["label"] = [f"r{index}", 0, False, ""][index % 4]
        requests.append(request)
    base = {
        "customer_code": "CUST-1",
        "starts_at": START,
        "ends_at": START + timedelta(days=1),
        "asset_codes": ["GEN-1"],
    }
    failures = [
        ({**base, "ends_at": START}, "bad_window", 2),
        ({**base, "label": "unknown", "asset_codes": ["NOPE-1"]}, "not_found", 1),
        ({"customer_code": "CUST-1", "asset_codes": ["GEN-1"]}, "missing_field", 2),
        ({**base, "assets": ["GEN-1"]}, "unknown_field", 2),
        ("not a request", "bad_request", 2),
        ({**base, "asset_codes": ["GEN-1", "GEN-1"]}, "duplicate_asset", 2),
    ]
    for offset, (request, _code, _exit) in enumerate(failures):
        requests.insert(3 + offset * 7, request)
    before = snapshot(seeded)
    results = quotes.compare_quotes(seeded, requests, now=NOW)
    assert snapshot(seeded) == before
    assert len(results) == 46
    successes, failed = results[:40], results[40:]
    assert all(entry["ok"] for entry in successes)
    keys = [
        (e["quote"]["quoted_cents"], e["quote"]["deposit_cents"], e["quote"]["days"], e["index"])
        for e in successes
    ]
    assert keys == sorted(keys)
    original = {i + sum(3 + o * 7 <= i + o for o in range(6)): i for i in range(40)}
    for entry in successes:
        assert entry["quote"] == expected_quotes[original[entry["index"]]]
        label = requests[entry["index"]].get("label")
        assert ("label" in entry) is (label is not None)
        if label is not None:
            assert entry["label"] == label
    assert [entry["index"] for entry in failed] == [3, 10, 17, 24, 31, 38]
    assert [(entry["error"], entry["exit_status"]) for entry in failed] == [
        (code, exit_status) for _request, code, exit_status in failures
    ]
    assert all(entry["message"] and "quote" not in entry for entry in failed)


def test_compare_caps_labels_and_request_precedence(seeded: Store) -> None:
    request = {
        "customer_code": "CUST-1",
        "starts_at": START,
        "ends_at": START + timedelta(days=1),
        "asset_codes": ["SAW-1"],
    }
    hundred = quotes.compare_quotes(
        seeded, [{**request, "label": index} for index in range(100)], now=NOW
    )
    assert [entry["index"] for entry in hundred] == list(range(100))
    assert quotes.compare_quotes(seeded, (request,), now=NOW)[0]["ok"] is True
    before = snapshot(seeded)
    with raises_code(ValidationError, "too_many_requests"):
        quotes.compare_quotes(seeded, [request] * 101, now=NOW)
    for bad in ("request", b"request", {"customer_code": "CUST-1"}, 42, None):
        with raises_code(ValidationError, "bad_request"):
            quotes.compare_quotes(seeded, bad, now=NOW)  # type: ignore[arg-type]
    precedence = [
        ({1: "x", "bogus": 1}, "unknown_field"),
        ({"bogus": 1}, "unknown_field"),
        ({}, "missing_field"),
        ({"customer_code": "CUST-1"}, "missing_field"),
        ({"customer_code": "CUST-1", "starts_at": START}, "missing_field"),
    ]
    results = quotes.compare_quotes(seeded, [item for item, _ in precedence], now=NOW)
    assert [entry["error"] for entry in results] == [code for _item, code in precedence]
    assert "customer_code" in results[2]["message"]
    assert "starts_at" in results[3]["message"]
    assert "ends_at" in results[4]["message"]
    assert snapshot(seeded) == before


def test_validation_precedence_and_hostile_inputs(seeded: Store) -> None:
    set_asset_status(seeded, "SAW-1", "retired")
    naive = datetime(2026, 2, 2, 9, 0)
    V, N, S = ValidationError, NotFoundError, StateError
    cases: list[tuple[dict[str, Any], type[Exception], str]] = [
        ({"customer_code": " ", "starts_at": naive}, V, "blank"),
        ({"customer_code": "bad code!", "starts_at": naive}, V, "bad_code"),
        ({"customer_code": 10**5000}, V, "blank"),
        ({"starts_at": naive, "ends_at": naive}, V, "bad_time"),
        ({"starts_at": START.replace(microsecond=1), "ends_at": START}, V, "bad_time"),
        ({"ends_at": START, "pricing_rule": "weekend"}, V, "bad_window"),
        ({"pricing_rule": "weekend", "asset_codes": "GEN-1"}, V, "bad_pricing_rule"),
        ({"asset_codes": "GEN-1", "kit_codes": "KIT-A"}, V, "bad_code"),
        ({"asset_codes": [" "], "kit_codes": []}, V, "blank"),
        ({"asset_codes": [], "kit_codes": None, "now": naive}, V, "empty_selection"),
        ({"now": naive, "customer_code": "CUST-9"}, V, "bad_time"),
        ({"customer_code": "CUST-9", "asset_codes": ["NOPE-1"]}, N, "not_found"),
        ({"asset_codes": ["NOPE-1"], "kit_codes": ["KIT-Z"]}, N, "not_found"),
        ({"asset_codes": ["GEN-1", "GEN-1"], "kit_codes": ["KIT-Z"]}, V, "duplicate_asset"),
        ({"asset_codes": ["SAW-1", "SAW-1"]}, S, "asset_unavailable"),
        ({"asset_codes": ["GEN-1", "SAW-1", "GEN-1"]}, S, "asset_unavailable"),
        ({"asset_codes": None, "kit_codes": ["KIT-EMPTY", "KIT-Z"]}, V, "empty_kit"),
        ({"asset_codes": [f"A-{i}" for i in range(1001)]}, V, "selection_too_large"),
        ({"asset_codes": [f"A-{i}" for i in range(1000)]}, N, "not_found"),
        ({"asset_codes": ["A" * 65]}, V, "too_long"),
        ({"asset_codes": ["A" * 64]}, N, "not_found"),
        ({"asset_codes": {"GEN-1": 1}}, V, "bad_code"),
        ({"asset_codes": 42}, V, "bad_code"),
        ({"starts_at": naive.replace(tzinfo=OffsetlessTz())}, V, "bad_time"),
        ({"now": NOW.replace(microsecond=1)}, V, "bad_time"),
    ]
    before = snapshot(seeded)
    for overrides, error, code in cases:
        with raises_code(error, code) as caught:
            quote(seeded, **overrides)
        assert len(caught.value.message) < 300
    assert snapshot(seeded) == before


def test_offsets_weekend_boundary_and_validity(seeded: Store) -> None:
    rule = pricing.PricingRule(weekend_uplift_percent=25)
    plain = quote(seeded, pricing_rule=rule)
    for offset in (14, -12, 5.5, -3.5):
        zone = timezone(timedelta(hours=offset))
        shifted = quote(
            seeded,
            starts_at=START.astimezone(zone),
            ends_at=(START + timedelta(days=2)).astimezone(zone),
            now=NOW.astimezone(zone),
            pricing_rule=rule,
        )
        assert shifted == plain
    friday_late = datetime(2026, 2, 6, 23, 30, tzinfo=UTC)
    saturday = datetime(2026, 2, 7, 0, 30, tzinfo=UTC)
    before_weekend = quote(
        seeded,
        starts_at=friday_late,
        ends_at=friday_late + timedelta(hours=2),
        pricing_rule=rule,
    )
    on_weekend = quote(
        seeded,
        starts_at=saturday,
        ends_at=saturday + timedelta(hours=2),
        pricing_rule=rule,
    )
    assert before_weekend["weekend_uplift_cents"] == 0
    assert on_weekend["weekend_uplift_cents"] == 2500
    for now, until in (
        (datetime(2028, 2, 28, 12, tzinfo=UTC), "2028-03-01T12:00:00Z"),
        (datetime(2026, 12, 31, 12, tzinfo=UTC), "2027-01-02T12:00:00Z"),
    ):
        assert quote(seeded, now=now, validity_hours=48)["valid_until"] == until


def test_quote_holds_nothing_and_tracks_current_prices(seeded: Store, actor: str) -> None:
    original = quote(seeded)
    assert quote(seeded) == original
    draft = bookings.create_reservation(
        seeded, actor, "CUST-1", START, START + timedelta(days=2), asset_codes=["GEN-1"]
    )
    bookings.confirm_reservation(seeded, actor, int(draft["id"]))
    blocked = quote(seeded)
    assert blocked["available"] is False
    assert blocked["lines"][0]["blocking"]["id"] == draft["id"]
    bookings.cancel_reservation(seeded, actor, int(draft["id"]))
    assert quote(seeded) == original
    with seeded.transaction() as conn:
        conn.execute(
            "UPDATE assets SET daily_rate_cents = 12345, deposit_cents = 54321 WHERE code = 'GEN-1'"
        )
    repriced = quote(seeded)
    money = ("quoted_cents", "deposit_cents", "upfront_cents")
    assert tuple(repriced[field] for field in money) == (24690, 54321, 79011)
    stored = bookings.get_reservation(seeded, int(draft["id"]))
    assert stored["quoted_cents"] == original["quoted_cents"]
    assert stored["lines"][0]["daily_rate_cents"] == 10000
