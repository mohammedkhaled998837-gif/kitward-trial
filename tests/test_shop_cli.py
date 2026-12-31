"""Shop setup from the commands alone, no screen needed.

Hand numbers first. The shop sets a 10% tax rate by command, then
hires a drill for six days at 50.00: rent 300.00, tax 30.00, so
330.00 settles the balance to 0.00 and a 30.00 refund is refused —
the tax is the shop's to pass on, not money back to the customer.
"""

from __future__ import annotations

import pytest

from conftest import Capsys, cli_ok, customer_balance_cli, hire_cli, run_cli_json, seed_cli

SHOP_SET = (
    "shop",
    "set",
    "--name",
    "Harbor Hire",
    "--timezone",
    "Africa/Cairo",
    "--currency",
    "EGP",
    "--tax-percent",
    "10",
    "--terms-days",
    "14",
)


def _pay_args(amount: str, at: str, *extra: str) -> tuple[str, ...]:
    return (
        "rental",
        "pay",
        "--customer",
        "CUST-1",
        "--rental",
        "1",
        *extra,
        "--amount",
        amount,
        "--method",
        "card",
        "--at",
        at,
    )


def test_shop_set_by_command_taxes_the_hire(tmp_path, capsys: Capsys) -> None:
    db = str(tmp_path / "k.db")
    seed_cli(
        db,
        capsys,
        assets=(("DRILL-1", "Rotary drill", "50.00", "0.00", "900.00"),),
    )
    saved = cli_ok(db, capsys, *SHOP_SET)
    assert saved == {
        "name": "Harbor Hire",
        "timezone": "Africa/Cairo",
        "currency": "EGP",
        "tax_percent": 10,
        "terms_days": 14,
    }
    assert cli_ok(db, capsys, "shop", "show") == saved

    hire_cli(
        db,
        capsys,
        "CUST-1",
        "2026-11-10T09:00:00Z",
        "2026-11-16T09:00:00Z",
        "DRILL-1",
        deposit="0",
    )
    balance = customer_balance_cli(db, capsys, "CUST-1")
    assert balance["balance_cents"] == 33_000
    assert balance["tax_cents"] == 3_000
    assert balance["tax_status"] == "incl. tax"

    cli_ok(db, capsys, *_pay_args("330.00", "2026-11-16T10:00:00Z"))
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 0

    code, refused = run_cli_json(
        db, capsys, *_pay_args("30.00", "2026-11-17T10:00:00Z", "--kind", "refund")
    )
    assert code != 0
    assert refused["error"] == "refund_exceeds_payments"
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 0


def _show_refused(db: str, capsys: Capsys) -> None:
    code, refused = run_cli_json(db, capsys, "shop", "show")
    assert code != 0
    assert refused["error"] == "shop_not_setup"


def test_shop_show_before_setup_and_no_defaults(tmp_path, capsys: Capsys) -> None:
    db = str(tmp_path / "k.db")
    cli_ok(db, capsys, "init")
    _show_refused(db, capsys)
    # Every value is the shop's own: omitting one refuses, nothing is
    # silently defaulted and nothing is saved.
    with pytest.raises(SystemExit) as exit_info:
        run_cli_json(db, capsys, *SHOP_SET[:8], *SHOP_SET[10:])
    assert exit_info.value.code != 0
    capsys.readouterr()
    _show_refused(db, capsys)
