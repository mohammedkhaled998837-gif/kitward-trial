"""Cases 15 and 16: a draft invoice is not money; an addition carries tax.

Hand numbers (cents): the drill hires for 2 days at 25.00 = 5000, deposit
10000 held. At 10% tax the invoice is subtotal 5000, tax 500, total 5500.
Case 15: building that invoice without issuing it moves no report figure,
and there is no draft row to cancel afterwards.
Case 16: on 2026-01-10 an addition of 100.00 is recorded taxed, so it
carries 1000 of tax dated that day (invoice subtotal 15000, tax 1500,
total 16500; the 2026-01-10 tax report shows base 10000, tax 1000). A
late fee of 20.00 recorded untaxed adds no tax (subtotal 17000, tax still
1500, total 18500; January tax base 15000, tax 1500, non-taxable 2000).
Crediting the whole invoice back on 2026-01-12 (rental -5000 taxed,
addition -10000 taxed, late fee -2000 untaxed) nets subtotal, tax, total,
the January tax report and the customer balance all to zero.
"""

from __future__ import annotations

import pytest

from conftest import Capsys, cli_ok, run_cli

JAN = ("--from", "2026-01-01T00:00:00Z", "--to", "2026-02-01T00:00:00Z")


def _world(db: str, capsys: Capsys) -> object:
    def ok(*args: str) -> object:
        return cli_ok(db, capsys, *args)

    ok("init")
    ok("depot", "add", "--code", "MAIN", "--name", "Main depot")
    ok("category", "add", "--code", "TOOLS", "--name", "Power tools")
    ok(
        "asset",
        "add",
        "--code",
        "DRILL-1",
        "--name",
        "Rotary drill",
        "--category",
        "TOOLS",
        "--depot",
        "MAIN",
        "--daily-rate",
        "25.00",
        "--deposit",
        "100.00",
        "--replacement",
        "450.00",
    )
    ok("customer", "add", "--code", "CUST-1", "--name", "Example Customer")
    ok(
        "reservation",
        "create",
        "--customer",
        "CUST-1",
        "--from",
        "2026-01-05T09:00:00Z",
        "--to",
        "2026-01-07T09:00:00Z",
        "--asset",
        "DRILL-1",
    )
    ok("reservation", "confirm", "1")
    ok("rental", "checkout", "1", "--at", "2026-01-05T09:00:00Z", "--deposit-held", "100.00")
    ok("rental", "return", "1", "--at", "2026-01-07T09:00:00Z")
    return ok


def test_case15_draft_invoice_is_not_money(db: str, capsys: Capsys) -> None:
    ok = _world(db, capsys)  # type: ignore[operator]

    def reports() -> object:
        return [
            ok("invoice", "show", "1", "--tax-percent", "10", "--at", "2026-01-07T10:00:00Z"),
            ok("report", "tax", *JAN, "--tax-percent", "10"),
            ok("report", "revenue", *JAN),
            ok("report", "balances"),
            ok("report", "depot-profit", *JAN),
            ok("report", "customer-profitability", *JAN),
        ]

    before = reports()
    invoice, tax, revenue, balances = before[0], before[1], before[2], before[3]  # type: ignore[index]
    assert (invoice["subtotal_cents"], invoice["tax_cents"], invoice["total_cents"]) == (
        5000,
        500,
        5500,
    )
    assert (tax["taxable_base_cents"], tax["tax_cents"]) == (5000, 500)
    assert revenue["total_cents"] == 5000
    assert balances[0]["balance_cents"] == 5000
    assert balances[0]["deposit_held_cents"] == 10000

    # Build the invoice and do not issue it; then look again, and a third
    # time. A draft is a document, not a ledger entry: nothing moves.
    assert (
        run_cli(db, "invoice", "text", "1", "--tax-percent", "10", "--at", "2026-01-07T10:00:00Z")
        == 0
    )
    capsys.readouterr()
    assert reports() == before
    assert reports() == before


def test_case16_addition_carries_its_tax(db: str, capsys: Capsys) -> None:
    ok = _world(db, capsys)  # type: ignore[operator]

    # The addition must be asked whether it is taxed: no answer, no charge.
    with pytest.raises(SystemExit):
        run_cli(
            db,
            "rental",
            "charge",
            "1",
            "--kind",
            "other",
            "--amount",
            "100.00",
            "--at",
            "2026-01-10T09:00:00Z",
        )
    capsys.readouterr()

    ok(
        "rental",
        "charge",
        "1",
        "--kind",
        "other",
        "--amount",
        "100.00",
        "--taxed",
        "yes",
        "--at",
        "2026-01-10T09:00:00Z",
        "--note",
        "addition",
    )
    invoice = ok("invoice", "show", "1", "--tax-percent", "10", "--at", "2026-01-10T10:00:00Z")
    assert (invoice["subtotal_cents"], invoice["tax_cents"], invoice["total_cents"]) == (
        15000,
        1500,
        16500,
    )
    day = ok(
        "report",
        "tax",
        "--from",
        "2026-01-10T00:00:00Z",
        "--to",
        "2026-01-11T00:00:00Z",
        "--tax-percent",
        "10",
    )
    assert (day["taxable_base_cents"], day["tax_cents"]) == (10000, 1000)

    # The late fee stays untaxed.
    ok(
        "rental",
        "charge",
        "1",
        "--kind",
        "late",
        "--amount",
        "20.00",
        "--taxed",
        "no",
        "--at",
        "2026-01-11T09:00:00Z",
        "--note",
        "late fee",
    )
    invoice = ok("invoice", "show", "1", "--tax-percent", "10", "--at", "2026-01-11T10:00:00Z")
    assert (invoice["subtotal_cents"], invoice["tax_cents"], invoice["total_cents"]) == (
        17000,
        1500,
        18500,
    )
    january = ok("report", "tax", *JAN, "--tax-percent", "10")
    assert (january["taxable_base_cents"], january["tax_cents"]) == (15000, 1500)
    assert january["non_taxable_cents"] == 2000

    # Credit the whole invoice back: net zero, tax zero.
    for kind, amount, taxed in (
        ("rental", "-50.00", "yes"),
        ("other", "-100.00", "yes"),
        ("late", "-20.00", "no"),
    ):
        ok(
            "rental",
            "charge",
            "1",
            "--kind",
            kind,
            "--amount",
            amount,
            "--taxed",
            taxed,
            "--at",
            "2026-01-12T09:00:00Z",
            "--note",
            "credit note",
        )
    invoice = ok("invoice", "show", "1", "--tax-percent", "10", "--at", "2026-01-12T10:00:00Z")
    assert (invoice["subtotal_cents"], invoice["tax_cents"], invoice["total_cents"]) == (0, 0, 0)
    assert invoice["balance_due_cents"] == 0
    january = ok("report", "tax", *JAN, "--tax-percent", "10")
    assert january["charges_total_cents"] == 0
    assert (january["taxable_base_cents"], january["tax_cents"]) == (0, 0)
    assert ok("report", "balances")[0]["balance_cents"] == 0
