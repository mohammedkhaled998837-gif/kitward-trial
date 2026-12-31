"""Claim settlement states whether the credit carries tax.

Hand numbers, at a 10% rate: rent 200.00 taxable and damage
compensation 100.00 untaxed. The insurer settles the 100.00 damage.

- Settled ``--taxed no`` (mirroring the untaxed damage): charges
  200 + 100 - 100 = 200.00, taxable base 200.00, tax 20.00,
  invoice total 220.00.
- Settled ``--taxed yes`` against that untaxed damage is refused:
  it would shrink the taxable base to 100.00, tax 10.00, total
  210.00. Taxed damage settled ``--taxed no`` is refused the other
  way (230.00). The matching answer gives 220.00 both ways.
- Mixed damage, 60.00 taxed and 40.00 untaxed, under one 100.00
  claim is refused either way; one claim per type (60.00 taxed,
  40.00 untaxed) settles to the same 220.00.
"""

from __future__ import annotations

import pytest

from cli_drivers import (
    Capsys,
    checkout_cli,
    cli_ok,
    confirm_reservation_cli,
    create_reservation_cli,
    run_cli_json,
    seed_cli,
)
from conftest import charges_for, raises_code
from kitward.claims import approve_claim, assess_claim, get_claim, open_claim, settle_claim
from kitward.errors import ConflictError, ValidationError
from kitward.invoices import build_invoice
from kitward.ledger import add_charge
from kitward.store import Store
from test_claims import seed_rental


def approved_damage_claim(
    store: Store,
    actor: str,
    rental_id: int,
    damage: list[tuple[int, bool]] | None = None,
    assessed: int = 10_000,
) -> int:
    """Rent 200.00 taxed, the given damage lines, one approved claim."""
    add_charge(store, actor, rental_id, "rental", 20_000, taxable=True)
    for amount, taxable in damage if damage is not None else [(10_000, False)]:
        add_charge(store, actor, rental_id, "damage", amount, taxable=taxable)
    claim = open_claim(store, actor, rental_id, "GEN-1", assessed, insurer="Acme Mutual")
    assess_claim(store, actor, int(claim["id"]), assessed)
    approve_claim(store, actor, int(claim["id"]))
    return int(claim["id"])


def test_untaxed_settlement_keeps_tax_on_the_rent(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "A", ("GEN-1",))
    claim_id = approved_damage_claim(store, actor, rental_id)
    settled = settle_claim(store, actor, claim_id, taxable=False)
    assert settled["settlement_charge"]["amount_cents"] == -10_000
    assert settled["settlement_charge"]["taxable"] == 0
    invoice = build_invoice(store, rental_id, tax_percent=10)
    assert invoice["subtotal_cents"] == 20_000
    assert invoice["tax_cents"] == 2_000
    assert invoice["total_cents"] == 22_000
    detail = store.fetch_one(
        "SELECT detail FROM audit_log WHERE action = 'claim.settle' AND entity_id = ?",
        (claim_id,),
    )
    assert detail is not None and "taxed no" in str(detail["detail"])


def test_opposite_answer_refused_untaxed_damage(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "A", ("GEN-1",))
    claim_id = approved_damage_claim(store, actor, rental_id)
    with raises_code(ConflictError, "claim_tax_mismatch") as caught:
        settle_claim(store, actor, claim_id, taxable=True)
    assert "--taxed no" in str(caught.value)
    assert get_claim(store, claim_id)["status"] == "approved"
    assert len(charges_for(store, rental_id)) == 2
    settle_claim(store, actor, claim_id, taxable=False)
    assert build_invoice(store, rental_id, tax_percent=10)["total_cents"] == 22_000


def test_opposite_answer_refused_taxed_damage(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "A", ("GEN-1",))
    claim_id = approved_damage_claim(store, actor, rental_id, damage=[(10_000, True)])
    with raises_code(ConflictError, "claim_tax_mismatch") as caught:
        settle_claim(store, actor, claim_id, taxable=False)
    assert "--taxed yes" in str(caught.value)
    assert get_claim(store, claim_id)["status"] == "approved"
    assert len(charges_for(store, rental_id)) == 2
    settled = settle_claim(store, actor, claim_id, taxable=True)
    assert settled["settlement_charge"]["taxable"] == 1
    invoice = build_invoice(store, rental_id, tax_percent=10)
    assert invoice["subtotal_cents"] == 20_000
    assert invoice["tax_cents"] == 2_000
    assert invoice["total_cents"] == 22_000


@pytest.mark.parametrize("taxable", [True, False])
def test_mixed_damage_one_claim_refused(store: Store, actor: str, taxable: bool) -> None:
    rental_id = seed_rental(store, "A", ("GEN-1",))
    claim_id = approved_damage_claim(
        store, actor, rental_id, damage=[(6_000, True), (4_000, False)]
    )
    with raises_code(ConflictError, "claim_tax_mismatch") as caught:
        settle_claim(store, actor, claim_id, taxable=taxable)
    assert "one claim per type" in str(caught.value)
    assert get_claim(store, claim_id)["status"] == "approved"
    assert len(charges_for(store, rental_id)) == 3


def test_mixed_damage_one_claim_per_type_settles_220(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "A", ("GEN-1",))
    taxed_claim = approved_damage_claim(
        store, actor, rental_id, damage=[(6_000, True), (4_000, False)], assessed=6_000
    )
    settle_claim(store, actor, taxed_claim, taxable=True)
    untaxed = open_claim(store, actor, rental_id, "GEN-1", 4_000, insurer="Acme Mutual")
    assess_claim(store, actor, int(untaxed["id"]), 4_000)
    approve_claim(store, actor, int(untaxed["id"]))
    settle_claim(store, actor, int(untaxed["id"]), taxable=False)
    invoice = build_invoice(store, rental_id, tax_percent=10)
    assert invoice["subtotal_cents"] == 20_000
    assert invoice["tax_cents"] == 2_000
    assert invoice["total_cents"] == 22_000


@pytest.mark.parametrize("bad", [None, "yes", "no", 1, 0])
def test_taxable_must_be_stated_as_a_boolean(store: Store, actor: str, bad: object) -> None:
    rental_id = seed_rental(store, "A", ("GEN-1",))
    claim_id = approved_damage_claim(store, actor, rental_id)
    with raises_code(ValidationError, "bad_taxable"):
        settle_claim(store, actor, claim_id, taxable=bad)  # type: ignore[arg-type]
    assert get_claim(store, claim_id)["status"] == "approved"
    assert len(charges_for(store, rental_id)) == 2


def test_zero_assessment_still_asks(store: Store, actor: str) -> None:
    rental_id = seed_rental(store, "A", ("GEN-1",))
    claim = open_claim(store, actor, rental_id, "GEN-1", 10_000)
    assess_claim(store, actor, int(claim["id"]), 0)
    approve_claim(store, actor, int(claim["id"]))
    with raises_code(ValidationError, "bad_taxable"):
        settle_claim(store, actor, int(claim["id"]))
    settled = settle_claim(store, actor, int(claim["id"]), taxable=False)
    assert settled["status"] == "settled"
    assert settled["settlement_charge"] is None


def test_cli_settle_requires_taxed(db: str, capsys: Capsys) -> None:
    seed_cli(db, capsys)
    reservation = create_reservation_cli(
        db, capsys, "CUST-1", "2026-01-05T09:00:00Z", "2026-01-06T09:00:00Z", "DRILL-1"
    )
    confirm_reservation_cli(db, capsys, str(reservation["id"]))
    rental = checkout_cli(db, capsys, str(reservation["id"]), at="2026-01-05T09:00:00Z")
    rental_id = str(rental["id"])
    cli_ok(
        db,
        capsys,
        "rental",
        "charge",
        rental_id,
        "--kind",
        "damage",
        "--amount",
        "100.00",
        "--taxed",
        "no",
    )
    claim = cli_ok(
        db,
        capsys,
        "claim",
        "open",
        "--rental",
        rental_id,
        "--asset",
        "DRILL-1",
        "--claimed",
        "100.00",
    )
    claim_id = str(claim["id"])
    cli_ok(db, capsys, "claim", "assess", claim_id, "--assessed", "100.00")
    cli_ok(db, capsys, "claim", "approve", claim_id)
    # Without --taxed the command refuses before anything is written.
    with pytest.raises(SystemExit) as caught:
        run_cli_json(db, capsys, "claim", "settle", claim_id)
    assert caught.value.code == 2
    assert cli_ok(db, capsys, "claim", "show", claim_id)["status"] == "approved"
    settled = cli_ok(db, capsys, "claim", "settle", claim_id, "--taxed", "no")
    assert settled["status"] == "settled"
    assert settled["settlement_charge"]["amount_cents"] == -10_000
    assert settled["settlement_charge"]["taxable"] == 0
