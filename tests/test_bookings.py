from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from conftest import (
    START,
    at,
    confirm_ok,
    raises_code,
    seed_fleet,
    set_asset_status,
    set_reservation_status,
)
from kitward import bookings, pricing
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.store import Store


@pytest.fixture()
def seeded(store: Store) -> Store:
    seed_fleet(store, kits=True)
    return store


def draft(
    store: Store,
    actor: str,
    customer: str = "CUST-1",
    starts: datetime = START,
    ends: datetime | None = None,
    assets: list[str] | None = None,
    kits: list[str] | None = None,
    pricing_rule: pricing.PricingRule | None = None,
) -> dict:
    return bookings.create_reservation(
        store,
        actor,
        customer,
        starts,
        ends if ends is not None else at(days=2),
        asset_codes=assets,
        kit_codes=kits,
        pricing_rule=pricing_rule,
    )


# -- pricing ---------------------------------------------------------------


def test_quote_multiplies_rates_by_days_and_sums_deposits() -> None:
    assert pricing.quote(3, [10000, 4000], [50000, 20000]) == {
        "days": 3,
        "rental_cents": 42000,
        "deposit_cents": 70000,
    }


def test_quote_deposit_does_not_grow_with_hire_length() -> None:
    assert pricing.quote(1, [10000], [50000])["deposit_cents"] == 50000
    assert pricing.quote(30, [10000], [50000])["deposit_cents"] == 50000
    assert pricing.quote(30, [10000], [50000])["rental_cents"] == 300000


def test_quote_window_exactly_24_hours_bills_one_day() -> None:
    result = pricing.quote_window(START, at(days=1), [10000], [50000])
    assert result == {"days": 1, "rental_cents": 10000, "deposit_cents": 50000}


def test_quote_window_grace_covers_two_hours_past_the_day() -> None:
    assert timedelta(hours=2) == pricing.GRACE
    assert pricing.quote_window(START, at(days=1, hours=2), [10000], [0])["days"] == 1
    assert pricing.quote_window(START, at(days=2, hours=2), [10000], [0])["days"] == 2


def test_quote_window_one_second_past_grace_bills_another_day() -> None:
    result = pricing.quote_window(START, at(days=1, hours=2, seconds=1), [10000], [0])
    assert result["days"] == 2
    assert result["rental_cents"] == 20000


def test_quote_window_short_hire_bills_the_one_day_minimum() -> None:
    assert pricing.quote_window(START, at(hours=1), [10000], [0])["days"] == 1
    assert pricing.quote_window(START, at(hours=3), [10000], [0])["days"] == 1


def test_late_charge_is_one_day_rate_per_late_day_per_asset() -> None:
    assert pricing.late_charge_cents(0, [10000, 4000]) == 0
    assert pricing.late_charge_cents(1, [10000, 4000]) == 14000
    assert pricing.late_charge_cents(3, [10000, 4000]) == 42000


@pytest.mark.parametrize(
    ("call", "code"),
    [
        (lambda: pricing.quote(0, [10000], [0]), "bad_int"),
        (lambda: pricing.quote(-1, [10000], [0]), "bad_int"),
        (lambda: pricing.quote(True, [10000], [0]), "bad_int"),
        (lambda: pricing.quote(1, [-100], [0]), "bad_money"),
        (lambda: pricing.quote(1, [10000], [-1]), "bad_money"),
        (lambda: pricing.quote(1, [10000, 4000], [0]), "bad_quote"),
        (lambda: pricing.late_charge_cents(-1, [10000]), "bad_int"),
        (lambda: pricing.late_charge_cents(1, [-100]), "bad_money"),
    ],
)
def test_pricing_refuses_bad_inputs(call, code: str) -> None:  # type: ignore[no-untyped-def]
    with raises_code(ValidationError, code):
        call()


# -- creating reservations ---------------------------------------------------


def test_create_drafts_with_snapshotted_lines_and_exact_quote(seeded: Store, actor: str) -> None:
    result = draft(seeded, actor, assets=["GEN-1", "DRILL-1"])
    assert result["status"] == "draft"
    assert result["customer_code"] == "CUST-1"
    assert result["starts_at"] == "2026-02-02T09:00:00Z"
    assert result["ends_at"] == "2026-02-04T09:00:00Z"
    # Two days at (10000 + 4000); deposits 50000 + 20000.
    assert result["quoted_cents"] == 28000
    assert result["deposit_cents"] == 70000
    assert result["lines"] == [
        {"asset_code": "DRILL-1", "daily_rate_cents": 4000, "deposit_cents": 20000},
        {"asset_code": "GEN-1", "daily_rate_cents": 10000, "deposit_cents": 50000},
    ]


def test_create_quote_uses_grace_so_26_hours_is_one_day(seeded: Store, actor: str) -> None:
    result = draft(seeded, actor, ends=at(days=1, hours=2), assets=["GEN-1"])
    assert result["quoted_cents"] == 10000
    past = draft(
        seeded,
        actor,
        customer="CUST-2",
        ends=at(days=1, hours=2, seconds=1),
        assets=["GEN-1"],
    )
    assert past["quoted_cents"] == 20000


def test_create_snapshots_survive_later_price_changes(seeded: Store, actor: str) -> None:
    result = draft(seeded, actor, assets=["GEN-1"])
    with seeded.transaction() as conn:
        conn.execute(
            "UPDATE assets SET daily_rate_cents = 99999, deposit_cents = 1 WHERE code = 'GEN-1'"
        )
    fetched = bookings.get_reservation(seeded, result["id"])
    assert fetched["quoted_cents"] == 20000
    assert fetched["deposit_cents"] == 50000
    assert fetched["lines"][0]["daily_rate_cents"] == 10000


def test_create_expands_kits_to_member_assets(seeded: Store, actor: str) -> None:
    result = draft(seeded, actor, kits=["KIT-A"])
    assert [line["asset_code"] for line in result["lines"]] == ["DRILL-1", "GEN-1"]
    assert result["quoted_cents"] == 28000
    assert result["deposit_cents"] == 70000


def test_create_combines_assets_and_kits(seeded: Store, actor: str) -> None:
    result = draft(seeded, actor, assets=["SAW-1"], kits=["KIT-A"])
    assert [line["asset_code"] for line in result["lines"]] == [
        "DRILL-1",
        "GEN-1",
        "SAW-1",
    ]
    # Two days at (10000 + 4000 + 2500); deposits 50000 + 20000 + 10000.
    assert result["quoted_cents"] == 33000
    assert result["deposit_cents"] == 80000


@pytest.mark.parametrize(
    ("assets", "kits"),
    [
        (["GEN-1", "GEN-1"], None),
        (["DRILL-1"], ["KIT-A"]),
        (None, ["KIT-A", "KIT-B"]),
        (None, ["KIT-A", "KIT-A"]),
    ],
)
def test_create_refuses_duplicate_asset_however_it_arrives(
    seeded: Store,
    actor: str,
    assets,
    kits,  # type: ignore[no-untyped-def]
) -> None:
    with raises_code(ValidationError, "duplicate_asset"):
        draft(seeded, actor, assets=assets, kits=kits)
    assert seeded.fetch_all("SELECT * FROM reservations") == []


@pytest.mark.parametrize(("assets", "kits"), [(None, None), ([], []), ([], None)])
def test_create_refuses_empty_selection(
    seeded: Store,
    actor: str,
    assets,
    kits,  # type: ignore[no-untyped-def]
) -> None:
    with raises_code(ValidationError, "empty_selection"):
        draft(seeded, actor, assets=assets, kits=kits)


def test_create_refuses_empty_kit(seeded: Store, actor: str) -> None:
    with raises_code(ValidationError, "empty_kit"):
        draft(seeded, actor, kits=["KIT-EMPTY"])


@pytest.mark.parametrize(
    ("customer", "assets", "kits", "missing"),
    [
        ("NOPE", ["GEN-1"], None, "NOPE"),
        ("CUST-1", ["NOPE"], None, "NOPE"),
        ("CUST-1", None, ["NOPE"], "NOPE"),
    ],
)
def test_create_unknown_references_are_not_found(
    seeded: Store,
    actor: str,
    customer: str,
    assets,
    kits,
    missing: str,  # type: ignore[no-untyped-def]
) -> None:
    with raises_code(NotFoundError, "not_found") as raised:
        draft(seeded, actor, customer=customer, assets=assets, kits=kits)
    assert missing in raised.value.message


@pytest.mark.parametrize("status", ["retired", "lost"])
def test_create_refuses_retired_and_lost_assets(seeded: Store, actor: str, status: str) -> None:
    set_asset_status(seeded, "GEN-1", status)
    with raises_code(StateError, "asset_unavailable") as raised:
        draft(seeded, actor, assets=["GEN-1"])
    assert "GEN-1" in raised.value.message


def test_create_allows_asset_in_maintenance_as_a_draft(seeded: Store, actor: str) -> None:
    set_asset_status(seeded, "GEN-1", "maintenance")
    assert draft(seeded, actor, assets=["GEN-1"])["status"] == "draft"


def test_create_refuses_backwards_and_zero_length_windows(seeded: Store, actor: str) -> None:
    for ends in (START, at(days=-1)):
        with raises_code(ValidationError, "bad_window"):
            draft(seeded, actor, ends=ends, assets=["GEN-1"])


def test_create_refuses_naive_datetimes_and_blank_actor(seeded: Store, actor: str) -> None:
    with raises_code(ValidationError, "bad_time"):
        bookings.create_reservation(
            seeded,
            actor,
            "CUST-1",
            datetime(2026, 2, 2, 9, 0),
            at(days=1),
            asset_codes=["GEN-1"],
        )
    with raises_code(ValidationError, "blank"):
        draft(seeded, "  ", assets=["GEN-1"])


def test_create_records_an_audit_row(seeded: Store, actor: str) -> None:
    result = draft(seeded, actor, assets=["GEN-1"])
    rows = seeded.fetch_all("SELECT actor, action, entity, entity_id FROM audit_log")
    assert rows == [
        {
            "actor": actor,
            "action": "reservation.created",
            "entity": "reservation",
            "entity_id": result["id"],
        }
    ]


@pytest.mark.parametrize(
    ("action", "status"),
    [("confirm", status) for status in ("confirmed", "cancelled", "fulfilled", "expired")]
    + [("cancel", status) for status in ("cancelled", "fulfilled", "expired")],
)
def test_transitions_refuse_wrong_states(
    seeded: Store, actor: str, action: str, status: str
) -> None:
    result = draft(seeded, actor, assets=["GEN-1"])
    set_reservation_status(seeded, result["id"], status)
    transition = (
        bookings.confirm_reservation if action == "confirm" else bookings.cancel_reservation
    )
    with raises_code(StateError, "bad_transition"):
        transition(seeded, actor, result["id"])


@pytest.mark.parametrize("action", ["confirm", "cancel"])
def test_transition_unknown_reservation(seeded: Store, actor: str, action: str) -> None:
    transition = (
        bookings.confirm_reservation if action == "confirm" else bookings.cancel_reservation
    )
    with pytest.raises(NotFoundError):
        transition(seeded, actor, 9999)


# -- cancelling and expiring -------------------------------------------------


@pytest.mark.parametrize("confirm_first", [False, True])
def test_cancel_from_draft_and_confirmed(seeded: Store, actor: str, confirm_first: bool) -> None:
    result = draft(seeded, actor, assets=["GEN-1"])
    if confirm_first:
        bookings.confirm_reservation(seeded, actor, result["id"])
    cancelled = bookings.cancel_reservation(seeded, actor, result["id"])
    assert cancelled["status"] == "cancelled"


def test_expire_counts_only_stale_drafts_and_confirmed(seeded: Store, actor: str) -> None:
    stale_draft = draft(seeded, actor, ends=at(days=1), assets=["GEN-1"])
    stale_confirmed = draft(seeded, actor, customer="CUST-2", ends=at(days=1), assets=["GEN-2"])
    bookings.confirm_reservation(seeded, actor, stale_confirmed["id"])
    future = draft(seeded, actor, starts=at(days=5), ends=at(days=7), assets=["SAW-1"])
    fulfilled = draft(seeded, actor, ends=at(days=1), assets=["DRILL-1"])
    set_reservation_status(seeded, fulfilled["id"], "fulfilled")
    cancelled = draft(seeded, actor, ends=at(days=1), assets=["SAW-1"])
    bookings.cancel_reservation(seeded, actor, cancelled["id"])

    assert bookings.expire_reservations(seeded, actor, at(days=2)) == 2
    assert bookings.get_reservation(seeded, stale_draft["id"])["status"] == "expired"
    assert bookings.get_reservation(seeded, stale_confirmed["id"])["status"] == "expired"
    assert bookings.get_reservation(seeded, future["id"])["status"] == "draft"
    assert bookings.get_reservation(seeded, fulfilled["id"])["status"] == "fulfilled"
    assert bookings.get_reservation(seeded, cancelled["id"])["status"] == "cancelled"
    # A second sweep finds nothing new.
    assert bookings.expire_reservations(seeded, actor, at(days=2)) == 0


def test_expire_includes_reservation_ending_exactly_now(seeded: Store, actor: str) -> None:
    result = draft(seeded, actor, ends=at(days=2), assets=["GEN-1"])
    assert bookings.expire_reservations(seeded, actor, at(days=2, seconds=-1)) == 0
    assert bookings.expire_reservations(seeded, actor, at(days=2)) == 1
    assert bookings.get_reservation(seeded, result["id"])["status"] == "expired"


# -- reading -----------------------------------------------------------------


def test_get_unknown_reservation(seeded: Store) -> None:
    with raises_code(NotFoundError, "not_found"):
        bookings.get_reservation(seeded, 9999)


def test_list_reservations_filters_and_orders(seeded: Store, actor: str) -> None:
    later = draft(seeded, actor, starts=at(days=5), ends=at(days=6), assets=["GEN-1"])
    earlier = draft(seeded, actor, customer="CUST-2", assets=["GEN-2"])
    bookings.confirm_reservation(seeded, actor, earlier["id"])

    everything = bookings.list_reservations(seeded)
    assert [row["id"] for row in everything] == [earlier["id"], later["id"]]
    assert [row["id"] for row in bookings.list_reservations(seeded, status="draft")] == [
        later["id"]
    ]
    assert [row["id"] for row in bookings.list_reservations(seeded, customer_code="CUST-2")] == [
        earlier["id"]
    ]
    assert bookings.list_reservations(seeded, customer_code="NOPE") == []
    assert everything[0]["lines"][0]["asset_code"] == "GEN-2"


def test_list_reservations_refuses_unknown_status(seeded: Store) -> None:
    with raises_code(ValidationError, "bad_choice"):
        bookings.list_reservations(seeded, status="pending")


# -- reservations with a pricing rule ----------------------------------------


def test_create_with_pricing_rule_quotes_the_breakdown_end_to_end(
    seeded: Store, actor: str
) -> None:
    # START is Monday 2026-02-02, so Friday is four days later. GEN-1
    # and DRILL-1 together are 140.00 a day; Friday to Monday bills
    # three days (blocks starting Friday, Saturday, Sunday), so the
    # base is 420.00, the 25% weekend uplift is 35.00 twice, and the
    # 10% customer discount comes off the 490.00 subtotal.
    friday = at(days=4)
    result = draft(
        seeded,
        actor,
        starts=friday,
        ends=at(days=7),
        assets=["GEN-1", "DRILL-1"],
        pricing_rule=pricing.PricingRule(weekend_uplift_percent=25, customer_discount_percent=10),
    )
    assert result["status"] == "draft"
    assert result["days"] == 3
    assert result["base_cents"] == 42000
    assert result["weekend_uplift_cents"] == 7000
    assert result["discount_cents"] == 4900
    assert result["rental_cents"] == 44100
    assert result["quoted_cents"] == 44100
    assert result["deposit_cents"] == 70000
    # The lines still snapshot the plain daily rates and deposits.
    assert result["lines"] == [
        {"asset_code": "DRILL-1", "daily_rate_cents": 4000, "deposit_cents": 20000},
        {"asset_code": "GEN-1", "daily_rate_cents": 10000, "deposit_cents": 50000},
    ]
    # The stored quote is the ruled total, and confirming keeps it.
    assert bookings.get_reservation(seeded, result["id"])["quoted_cents"] == 44100
    confirmed = confirm_ok(seeded, actor, result["id"])
    assert confirmed["quoted_cents"] == 44100
    assert confirmed["deposit_cents"] == 70000


def test_create_with_pricing_rule_records_the_breakdown_in_the_audit_detail(
    seeded: Store, actor: str
) -> None:
    draft(
        seeded,
        actor,
        assets=["GEN-1"],
        pricing_rule=pricing.PricingRule(customer_discount_percent=10),
    )
    rows = seeded.fetch_all("SELECT detail FROM audit_log WHERE action = 'reservation.created'")
    assert len(rows) == 1
    # Two days at 100.00 is a 200.00 base with 20.00 discounted.
    assert "pricing base 20000 cents" in rows[0]["detail"]
    assert "weekend uplift 0 cents" in rows[0]["detail"]
    assert "discount 2000 cents" in rows[0]["detail"]
    assert "quoted 18000 cents" in rows[0]["detail"]


def test_create_with_long_rental_rule_discounts_at_the_threshold(seeded: Store, actor: str) -> None:
    rule = pricing.PricingRule(long_rental_threshold_days=7, long_rental_discount_percent=10)
    week = draft(seeded, actor, ends=at(days=7), assets=["GEN-1"], pricing_rule=rule)
    assert week["days"] == 7
    assert week["base_cents"] == 70000
    assert week["discount_cents"] == 7000
    assert week["quoted_cents"] == 63000
    short = draft(
        seeded,
        actor,
        customer="CUST-2",
        ends=at(days=6),
        assets=["GEN-1"],
        pricing_rule=rule,
    )
    assert short["discount_cents"] == 0
    assert short["quoted_cents"] == 60000


def test_create_with_a_default_rule_quotes_plainly_but_reports_breakdown(
    seeded: Store, actor: str
) -> None:
    result = draft(seeded, actor, assets=["GEN-1", "DRILL-1"], pricing_rule=pricing.PricingRule())
    assert result["quoted_cents"] == 28000
    assert result["base_cents"] == 28000
    assert result["weekend_uplift_cents"] == 0
    assert result["discount_cents"] == 0
    assert result["rental_cents"] == 28000


def test_create_without_a_rule_has_no_breakdown_keys(seeded: Store, actor: str) -> None:
    result = draft(seeded, actor, assets=["GEN-1"])
    for key in ("days", "base_cents", "weekend_uplift_cents", "discount_cents", "rental_cents"):
        assert key not in result
    assert result["quoted_cents"] == 20000


@pytest.mark.parametrize(
    ("starts", "ends", "kwargs", "code"),
    [
        # A pricing rule that is not a rule.
        (
            START,
            at(days=2),
            {"asset_codes": ["GEN-1"], "pricing_rule": "weekend"},
            "bad_pricing_rule",
        ),
        # Stored instants have second precision; accepting fractional
        # seconds would let two actually-overlapping windows look
        # merely touching, and a window inside one second collapses.
        (
            START + timedelta(milliseconds=100),
            at(days=1) + timedelta(milliseconds=100),
            {"asset_codes": ["GEN-1"]},
            "bad_time",
        ),
        (
            START + timedelta(milliseconds=100),
            START + timedelta(milliseconds=900),
            {"asset_codes": ["GEN-1"]},
            "bad_time",
        ),
        ("2026-02-02T09:00:00Z", at(days=1), {"asset_codes": ["GEN-1"]}, "bad_time"),
        # A bare string selection must not iterate its characters.
        (START, at(days=1), {"asset_codes": "GEN1"}, "bad_code"),
        (START, at(days=1), {"kit_codes": "KIT-1"}, "bad_code"),
    ],
)
def test_create_refuses_malformed_inputs_typed(  # type: ignore[no-untyped-def]
    seeded: Store, actor: str, starts, ends, kwargs, code: str
) -> None:
    with raises_code(ValidationError, code):
        bookings.create_reservation(seeded, actor, "CUST-1", starts, ends, **kwargs)
    assert seeded.fetch_all("SELECT * FROM reservations") == []


def test_expire_refuses_non_datetime_typed(seeded: Store, actor: str) -> None:
    with raises_code(ValidationError, "bad_time"):
        bookings.expire_reservations(seeded, actor, "2026-02-02T09:00:00Z")  # type: ignore[arg-type]


def test_huge_reservation_id_is_refused_typed(seeded: Store, actor: str) -> None:
    for call in (
        lambda: bookings.get_reservation(seeded, 10**30),
        lambda: bookings.confirm_reservation(seeded, actor, 10**30),
        lambda: bookings.cancel_reservation(seeded, actor, 10**30),
    ):
        with raises_code(ValidationError, "bad_int"):
            call()
