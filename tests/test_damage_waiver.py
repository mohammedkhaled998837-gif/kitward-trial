from __future__ import annotations

import pytest

from conftest import START, at, raises_code, run_cli_json, seed_cli, seed_fleet
from kitward import bookings, invoices, ledger, rentals
from kitward.errors import EnvironmentError_, ValidationError
from kitward.store import Store


@pytest.fixture()
def seeded(store: Store) -> Store:
    seed_fleet(store)
    return store


def draft_waiver(store: Store, actor: str, percent: int | None = 10) -> dict:
    # GEN-1: 100.00/day, 500.00 deposit; two days quote 200.00.
    return bookings.create_reservation(
        store,
        actor,
        "CUST-1",
        START,
        at(days=2),
        asset_codes=["GEN-1"],
        damage_waiver_percent=percent,
    )


def checked_out(store: Store, actor: str, percent: int | None = 10) -> dict:
    reservation = draft_waiver(store, actor, percent)
    bookings.confirm_reservation(store, actor, reservation["id"])
    return rentals.checkout(store, actor, reservation["id"], START, deposit_held_cents=50000)


def test_waiver_snapshots_fee_cap_and_terms_on_the_quote(seeded: Store, actor: str) -> None:
    result = draft_waiver(seeded, actor)
    assert result["quoted_cents"] == 20000
    assert result["damage_waiver_percent"] == 10
    assert result["damage_waiver_cents"] == 2000
    assert result["damage_waiver_cap_cents"] == 50000
    assert result["quoted_total_cents"] == 22000
    assert "10% of quoted rental = 20.00" in result["damage_waiver_terms"]
    assert "capped at 500.00" in result["damage_waiver_terms"]
    fetched = bookings.get_reservation(seeded, result["id"])
    assert fetched["damage_waiver_cents"] == 2000


def test_no_waiver_by_default_changes_nothing(seeded: Store, actor: str) -> None:
    result = draft_waiver(seeded, actor, percent=None)
    assert result["damage_waiver_percent"] == 0
    assert result["damage_waiver_cents"] == 0
    assert result["damage_waiver_cap_cents"] == 0
    assert result["quoted_total_cents"] == result["quoted_cents"] == 20000
    assert result["damage_waiver_terms"] == ""


def test_waiver_fee_rounds_half_away_from_zero(seeded: Store, actor: str) -> None:
    with seeded.transaction() as conn:
        conn.execute("UPDATE assets SET daily_rate_cents = 3755 WHERE code = 'GEN-1'")
    result = bookings.create_reservation(
        seeded,
        actor,
        "CUST-1",
        START,
        at(days=1),
        asset_codes=["GEN-1"],
        damage_waiver_percent=10,
    )
    # 10% of 37.55 is 3.755, rounded half away from zero to 3.76.
    assert result["quoted_cents"] == 3755
    assert result["damage_waiver_cents"] == 376


@pytest.mark.parametrize("percent", [0, 101, -5, True])
def test_bad_waiver_percent_refused(seeded: Store, actor: str, percent: object) -> None:
    with raises_code(ValidationError, "bad_percent"):
        draft_waiver(seeded, actor, percent=percent)  # type: ignore[arg-type]


def test_waiver_needs_a_positive_deposit_to_cap_at(seeded: Store, actor: str) -> None:
    with seeded.transaction() as conn:
        conn.execute("UPDATE assets SET deposit_cents = 0 WHERE code = 'GEN-1'")
    with raises_code(ValidationError, "bad_waiver"):
        draft_waiver(seeded, actor)


def test_checkout_charges_fee_and_invoice_shows_it(seeded: Store, actor: str) -> None:
    rental = checked_out(seeded, actor)
    statement = ledger.rental_statement(seeded, rental["id"])
    kinds = [(c["kind"], c["amount_cents"]) for c in statement["charges"]]
    assert kinds == [("rental", 20000), ("other", 2000)]
    assert "damage waiver (LDW)" in statement["charges"][1]["note"]
    invoice = invoices.build_invoice(seeded, rental["id"])
    assert invoice["subtotal_cents"] == 22000
    other = [line for line in invoice["lines"] if line["kind"] == "other"]
    assert other[0]["amount_cents"] == 2000
    assert "capped at 500.00" in other[0]["notes"][0]


def test_return_damage_capped_at_deposit_cleaning_not_waived(seeded: Store, actor: str) -> None:
    rental = checked_out(seeded, actor)
    result = rentals.return_rental(
        seeded, actor, rental["id"], at(days=2), damage_cents=80000, cleaning_cents=1500
    )
    assert result["damage_assessed_cents"] == 80000
    assert result["damage_charged_cents"] == 50000
    assert result["damage_waived_cents"] == 30000
    charges = {(c["kind"], c["amount_cents"]) for c in result["charges_added"]}
    assert charges == {("damage", 50000), ("cleaning", 1500)}
    statement = ledger.rental_statement(seeded, rental["id"])
    # 200.00 rental + 20.00 waiver + 500.00 capped damage + 15.00 cleaning.
    assert statement["charges_cents"] == 73500


def test_return_damage_below_cap_charged_in_full(seeded: Store, actor: str) -> None:
    rental = checked_out(seeded, actor)
    result = rentals.return_rental(seeded, actor, rental["id"], at(days=2), damage_cents=12345)
    assert result["damage_charged_cents"] == 12345
    assert result["damage_waived_cents"] == 0


def test_return_damage_without_waiver_unchanged(seeded: Store, actor: str) -> None:
    rental = checked_out(seeded, actor, percent=None)
    result = rentals.return_rental(seeded, actor, rental["id"], at(days=2), damage_cents=80000)
    assert result["damage_charged_cents"] == 80000
    assert result["damage_waived_cents"] == 0


def test_corrupt_stored_waiver_is_a_read_error_not_no_waiver(seeded: Store, actor: str) -> None:
    rental = checked_out(seeded, actor)
    with seeded.transaction() as conn:
        conn.execute("UPDATE reservations SET damage_waiver_cents = 0")
    with raises_code(EnvironmentError_, "damage_waiver_read_failed"):
        rentals.return_rental(seeded, actor, rental["id"], at(days=2), damage_cents=100)
    # The refusal rolled back: the rental is still out, nothing charged.
    assert ledger.rental_statement(seeded, rental["id"])["status"] == "out"


def test_cli_reservation_create_with_waiver(tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    code, document = run_cli_json(
        db,
        capsys,
        "reservation",
        "create",
        "--customer",
        "CUST-1",
        "--from",
        "2026-02-02T09:00:00Z",
        "--to",
        "2026-02-04T09:00:00Z",
        "--asset",
        "DRILL-1",
        "--damage-waiver-percent",
        "10",
    )
    assert code == 0
    # DRILL-1 is 25.00/day with a 100.00 deposit: quote 50.00, fee 5.00.
    assert document["quoted_cents"] == 5000
    assert document["damage_waiver_cents"] == 500
    assert document["damage_waiver_cap_cents"] == 10000
    assert document["quoted_total_cents"] == 5500
