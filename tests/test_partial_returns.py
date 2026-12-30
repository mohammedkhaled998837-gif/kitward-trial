from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import balance_cents, charge_pairs, cli_ok, hire_cli, raises_code, run_cli, seed_cli
from kitward import bookings, extensions, ledger, partial_returns, rentals, turnaround
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store
from test_rentals import END, START, seed_customer, two_asset_reservation

UTC = timezone.utc


def checked_out_with_line_deposits(
    store: Store, actor: str, deposit_held_cents: int = 30_000
) -> dict:
    """EXC-1 (150.00/day, 300.00 deposit) + BRK-1 (50.00/day, 100.00)."""
    reservation_id = two_asset_reservation(store)
    store.connection.execute(
        "UPDATE reservation_lines SET deposit_cents = CASE asset_id "
        "WHEN (SELECT id FROM assets WHERE code = 'EXC-1') THEN 30000 ELSE 10000 END "
        "WHERE reservation_id = ?",
        (reservation_id,),
    )
    return rentals.checkout(store, actor, reservation_id, START, deposit_held_cents)


def test_partial_return_on_time_releases_proportional_deposit(store: Store, actor: str) -> None:
    rental = checked_out_with_line_deposits(store, actor)
    result = partial_returns.partial_return(store, actor, rental["id"], ["BRK-1"], END)
    assert result["status"] == "out"
    assert result["returned_assets"] == ["BRK-1"]
    assert result["remaining_assets"] == ["EXC-1"]
    assert result["charges_added"] == []
    # BRK-1 carries 100.00 of the 400.00 line deposits: a quarter of
    # the 300.00 actually held.
    assert result["deposit_releasable_cents"] == 7_500
    assert result["deposit_not_yet_releasable_cents"] == 22_500
    rows = partial_returns.list_partial_returns(store, rental["id"])
    assert [row["asset_code"] for row in rows] == ["BRK-1"]
    assert rows[0]["deposit_releasable_cents"] == 7_500
    # The released share can be handed back while the rest is still out,
    # and not a cent more.
    refund = ledger.refund_deposit(store, actor, rental["id"], 7_500, method="cash")
    assert refund["deposit_remaining_cents"] == 22_500
    with raises_code(ConflictError, "deposit_exceeded"):
        ledger.refund_deposit(store, actor, rental["id"], 1)


def test_partial_late_charges_returned_lines_only_and_never_twice(store: Store, actor: str) -> None:
    rental = checked_out_with_line_deposits(store, actor)
    # BRK-1 one late day: 1 x 50.00, not the summed 200.00.
    result = partial_returns.partial_return(
        store,
        actor,
        rental["id"],
        ["BRK-1"],
        END + timedelta(days=1),
        damage_cents=1_000,
        cleaning_cents=500,
    )
    assert result["late_days"] == 1
    assert charge_pairs(result["charges_added"]) == [
        ("late", 5_000),
        ("damage", 1_000),
        ("cleaning", 500),
    ]
    # EXC-1 two late days at the final return: 2 x 150.00. BRK-1's
    # rate is not charged again.
    final = rentals.return_rental(store, actor, rental["id"], END + timedelta(days=2))
    assert final["status"] == "returned"
    assert charge_pairs(final["charges_added"]) == [("late", 30_000)]
    assert balance_cents(store) == 40_000 + 5_000 + 1_000 + 500 + 30_000


def test_last_partial_return_closes_rental_and_releases_exactly_held(
    store: Store, actor: str
) -> None:
    # Odd held amount: cumulative rounding must still release it all,
    # exactly, across the two shares.
    rental = checked_out_with_line_deposits(store, actor, deposit_held_cents=10_001)
    first = partial_returns.partial_return(store, actor, rental["id"], ["BRK-1"], END)
    assert first["deposit_releasable_cents"] == 2_500
    last = partial_returns.partial_return(store, actor, rental["id"], ["EXC-1"], END)
    assert last["status"] == "returned"
    assert last["remaining_assets"] == []
    assert last["deposit_releasable_total_cents"] == 10_001
    assert last["deposit_not_yet_releasable_cents"] == 0
    row = store.fetch_one("SELECT status, returned_at FROM rentals WHERE id = ?", (rental["id"],))
    assert row is not None and row["status"] == "returned"
    assert row["returned_at"] == "2026-01-07T09:00:00Z"
    refund = ledger.refund_deposit(store, actor, rental["id"], 10_001)
    assert refund["deposit_remaining_cents"] == 0


def test_partial_return_refusals(store: Store, actor: str) -> None:
    rental = checked_out_with_line_deposits(store, actor)
    with raises_code(ValidationError, "empty_selection"):
        partial_returns.partial_return(store, actor, rental["id"], [], END)
    with raises_code(ValidationError, "duplicate_asset"):
        partial_returns.partial_return(store, actor, rental["id"], ["BRK-1", "BRK-1"], END)
    with raises_code(NotFoundError, "not_found"):
        partial_returns.partial_return(store, actor, rental["id"], ["NOPE-1"], END)
    with raises_code(ValidationError, "return_before_checkout"):
        partial_returns.partial_return(
            store, actor, rental["id"], ["BRK-1"], START - timedelta(seconds=1)
        )
    partial_returns.partial_return(store, actor, rental["id"], ["BRK-1"], END)
    with raises_code(StateError, "already_returned"):
        partial_returns.partial_return(store, actor, rental["id"], ["BRK-1"], END)
    # An asset that exists but is not on this rental is named as such.
    with raises_code(ValidationError, "asset_not_on_rental"):
        _not_on_rental(store, actor)


def _not_on_rental(store: Store, actor: str) -> None:
    from test_rentals import seed_asset, seed_reservation

    customer_id = seed_customer(store, "CUST-2")
    asset = seed_asset(store, "GEN-9", 8_000)
    reservation_id = seed_reservation(store, customer_id, [(asset, 8_000)], quoted_cents=16_000)
    rental = rentals.checkout(store, actor, reservation_id, START)
    partial_returns.partial_return(store, actor, rental["id"], ["EXC-1"], END)


def test_list_partial_returns_unknown_rental_is_not_empty(store: Store, actor: str) -> None:
    with raises_code(NotFoundError, "not_found"):
        partial_returns.list_partial_returns(store, 999)
    rental = checked_out_with_line_deposits(store, actor)
    assert partial_returns.list_partial_returns(store, rental["id"]) == []


def test_returned_line_can_check_out_while_rest_still_out(store: Store, actor: str) -> None:
    from conftest import insert_reservation

    rental = checked_out_with_line_deposits(store, actor)
    # BRK-1 comes back two days late; EXC-1 is still out overdue.
    partial_returns.partial_return(store, actor, rental["id"], ["BRK-1"], END + timedelta(days=2))
    # A returned line enters turnaround like any return; the operator
    # marks it ready before it can go out again.
    turnaround.mark_ready(store, actor, "BRK-1", at=END + timedelta(days=2))
    customer_id = seed_customer(store, "CUST-2")
    breaker = store.fetch_one("SELECT id FROM assets WHERE code = 'BRK-1'")
    excavator = store.fetch_one("SELECT id FROM assets WHERE code = 'EXC-1'")
    assert breaker is not None and excavator is not None
    window = {
        "starts_at": "2026-01-09T09:00:00Z",
        "ends_at": "2026-01-10T09:00:00Z",
        "quoted_cents": 5_000,
    }
    next_reservation = insert_reservation(
        store, customer_id, [(int(breaker["id"]), 5_000)], **window
    )
    again = rentals.checkout(store, actor, next_reservation, datetime(2026, 1, 9, 9, 0, tzinfo=UTC))
    assert again["status"] == "out"
    blocked = insert_reservation(store, customer_id, [(int(excavator["id"]), 15_000)], **window)
    with raises_code(StateError, "asset_unavailable"):
        rentals.checkout(store, actor, blocked, datetime(2026, 1, 9, 9, 0, tzinfo=UTC))


def test_partial_return_cli_shows_local_time_and_decimal_money(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(
        db,
        capsys,
        assets=(
            ("EXC-1", "Excavator", "150.00", "300.00", "9000.00"),
            ("BRK-1", "Breaker", "50.00", "100.00", "2000.00"),
        ),
    )
    _reservation, rental_id = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2026-01-05T09:00:00Z",
        "2026-01-07T09:00:00Z",
        "EXC-1",
        "BRK-1",
        deposit="300.00",
    )
    result = cli_ok(
        db,
        capsys,
        "rental",
        "return-partial",
        str(rental_id),
        "--asset",
        "BRK-1",
        "--at",
        "2026-01-07T11:00:00+02:00",
        "--timezone",
        "Africa/Cairo",
    )
    assert result["status"] == "out"
    assert result["remaining_assets"] == ["EXC-1"]
    assert result["deposit_releasable_cents"] == 7_500
    assert result["returned_at"] == "2026-01-07T09:00:00Z"
    assert result["returned_at_local"] == "2026-01-07T11:00:00+02:00"
    rows = cli_ok(
        db, capsys, "rental", "partial-returns", str(rental_id), "--timezone", "Africa/Cairo"
    )
    assert [row["asset_code"] for row in rows] == ["BRK-1"]
    # Text output renders the 75.00 share as a decimal, never bare cents.
    assert run_cli(db, "rental", "partial-returns", str(rental_id)) == 0
    assert "75.00" in capsys.readouterr().out


def test_extension_after_partial_return_charges_lines_still_out_only(
    store: Store, actor: str
) -> None:
    from conftest import insert_reservation

    rental = checked_out_with_line_deposits(store, actor)
    partial_returns.partial_return(store, actor, rental["id"], ["BRK-1"], END)
    # BRK-1 is booked by someone else across the extension window; a
    # returned line must neither be priced nor block the extension.
    breaker = store.fetch_one("SELECT id FROM assets WHERE code = 'BRK-1'")
    assert breaker is not None
    insert_reservation(
        store,
        seed_customer(store, "CUST-2"),
        [(int(breaker["id"]), 5_000)],
        starts_at="2026-01-07T09:00:00Z",
        ends_at="2026-01-09T09:00:00Z",
        quoted_cents=10_000,
    )
    quote = extensions.quote_extension(store, rental["id"], END + timedelta(days=1))
    assert quote["available"] is True
    assert quote["extra_days"] == 1
    # EXC-1 alone at 150.00/day, not the summed 200.00.
    assert quote["daily_rate_cents"] == 15_000
    assert quote["charge_cents"] == 15_000
    assert [line["asset_code"] for line in quote["lines"]] == ["EXC-1"]
    result = extensions.extend_rental(store, actor, rental["id"], END + timedelta(days=1))
    assert result["extension"]["charge_cents"] == 15_000
    assert balance_cents(store) == 40_000 + 15_000


def test_returned_line_can_be_rebooked_inside_original_window(store: Store, actor: str) -> None:
    from conftest import insert_reservation

    rental = checked_out_with_line_deposits(store, actor)
    # BRK-1 back a day early; the original window runs to END.
    partial_returns.partial_return(store, actor, rental["id"], ["BRK-1"], START + timedelta(days=1))
    # Back means turnaround first; ready at the return instant, so the
    # rebooking window below is about the rental, not the inspection.
    turnaround.mark_ready(store, actor, "BRK-1", at=START + timedelta(days=1))
    breaker = store.fetch_one("SELECT id FROM assets WHERE code = 'BRK-1'")
    assert breaker is not None
    customer_id = seed_customer(store, "CUST-2")
    # Starting before the return instant still clashes: it was out then.
    too_early = insert_reservation(
        store,
        customer_id,
        [(int(breaker["id"]), 5_000)],
        starts_at="2026-01-06T08:00:00Z",
        ends_at="2026-01-07T09:00:00Z",
        status="draft",
        quoted_cents=5_000,
    )
    with raises_code(ConflictError, "booking_conflict"):
        bookings.confirm_reservation(store, actor, too_early)
    # Starting exactly at the return instant confirms, inside the
    # original reservation window.
    on_shelf = insert_reservation(
        store,
        customer_id,
        [(int(breaker["id"]), 5_000)],
        starts_at="2026-01-06T09:00:00Z",
        ends_at="2026-01-07T09:00:00Z",
        status="draft",
        quoted_cents=5_000,
    )
    confirmed = bookings.confirm_reservation(store, actor, on_shelf)
    assert confirmed["status"] == "confirmed"


def test_migration_11_upgrades_a_version_10_database(tmp_path: Path) -> None:
    path = tmp_path / "kitward.db"
    with Store.open(path) as opened:
        opened.connection.execute("DROP TABLE rental_line_returns")
        # Main has renumbered branch migrations past 11 since; rewind
        # to version 10 the same way, dropping only 11's table.
        opened.connection.execute("DELETE FROM schema_migrations WHERE version >= 11")
    with Store.open(path) as reopened:
        table = reopened.fetch_one(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'rental_line_returns'"
        )
        assert table is not None
        version = reopened.fetch_one("SELECT MAX(version) AS v FROM schema_migrations")
        from kitward.store import MIGRATIONS

        assert version is not None and int(version["v"]) == MIGRATIONS[-1][0]
