"""CLI driving helpers for the scenario tests.

The CLI scenario tests all drive kitward.cli.main the same way: --db,
a fixed actor, --json, and the document parsed from whichever stream
carries it. Success and negative-but-answered results are JSON on
stdout; typed errors are JSON on stderr. The operational drivers
live in ``cli_ops_drivers`` and the report/read-side drivers in
``cli_report_drivers``; both are re-exported at the foot of this
module, and ``conftest`` re-exports every name, so tests keep
importing from one place.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from kitward.cli import main as cli_main

CLI_ACTOR = "tester"


def _argv(db: str, actor: str, args: Sequence[str], *, json_output: bool = False) -> list[str]:
    """The shared command prefix: database, actor, optional --json."""
    argv = ["--db", db, "--actor", actor]
    if json_output:
        argv.append("--json")
    return [*argv, *args]


def _with_option(args: list[str], flag: str, value: str | None) -> list[str]:
    """Append ``flag value`` when the caller supplied the option."""
    if value is not None:
        args += [flag, value]
    return args


def _run_with_options(
    db: str,
    capsys: pytest.CaptureFixture[str],
    args: list[str],
    options: Sequence[tuple[str, str | None]],
) -> Any:
    """Run a command, appending each supplied optional flag in order."""
    for flag, value in options:
        _with_option(args, flag, value)
    return cli_ok(db, capsys, *args)


def run_cli(db: str, *args: str) -> int:
    """Run one CLI command without --json; return its exit status."""
    return cli_main(_argv(db, CLI_ACTOR, args))


def run_cli_json(
    db: str, capsys: pytest.CaptureFixture[str], *args: str, actor: str = CLI_ACTOR
) -> tuple[int, Any]:
    """Run one CLI command with --json; return (exit status, document)."""
    code = cli_main(_argv(db, actor, args, json_output=True))
    captured = capsys.readouterr()
    text = captured.out if captured.out.strip() else captured.err
    return code, json.loads(text) if text.strip() else None


def cli_ok(db: str, capsys: pytest.CaptureFixture[str], *args: str, actor: str = CLI_ACTOR) -> Any:
    """Run one CLI command and assert it answered successfully."""
    code, document = run_cli_json(db, capsys, *args, actor=actor)
    assert code == 0, (args, document)
    return document


def write_json_file(path: Path, payload: Any) -> str:
    """Write a JSON definition/import file; return its path as text."""
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


# (code, name, daily rate, deposit, replacement); money as CLI text.
CliAsset = tuple[str, str, str, str, str]


def add_customer_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    code: str,
    name: str,
    *,
    credit_limit: str | None = None,
) -> Any:
    """Register one customer through the CLI."""
    args = ["customer", "add", "--code", code, "--name", name]
    return _run_with_options(db, capsys, args, [("--credit-limit", credit_limit)])


def seed_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    *,
    category: tuple[str, str] = ("TOOLS", "Power tools"),
    assets: Sequence[CliAsset] = (("DRILL-1", "Rotary drill", "25.00", "100.00", "450.00"),),
    customer: tuple[str, str] = ("CUST-1", "Example Customer"),
    credit_limit: str | None = None,
) -> None:
    """Init a database with depot MAIN, one category, assets, a customer."""
    cli_ok(db, capsys, "init")
    cli_ok(db, capsys, "depot", "add", "--code", "MAIN", "--name", "Main depot")
    cli_ok(db, capsys, "category", "add", "--code", category[0], "--name", category[1])
    for asset in assets:
        add_asset_cli(db, capsys, asset, category_code=category[0])
    add_customer_cli(db, capsys, customer[0], customer[1], credit_limit=credit_limit)


def add_asset_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    asset: CliAsset,
    *,
    category_code: str,
    depot_code: str = "MAIN",
) -> Any:
    """Register one asset through the CLI; money rides as CLI text."""
    code, name, rate, deposit, replacement = asset
    return cli_ok(
        db,
        capsys,
        "asset",
        "add",
        "--code",
        code,
        "--name",
        name,
        "--category",
        category_code,
        "--depot",
        depot_code,
        "--daily-rate",
        rate,
        "--deposit",
        deposit,
        "--replacement",
        replacement,
    )


def _reservation_window_args(
    action: str,
    customer_code: str,
    starts_at: str,
    ends_at: str,
    asset_codes: Sequence[str],
) -> list[str]:
    """Shared argv for reservation create/quote over one window."""
    args = ["reservation", action, "--customer", customer_code]
    args += ["--from", starts_at, "--to", ends_at]
    for code in asset_codes:
        args += ["--asset", code]
    return args


def create_reservation_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    customer_code: str,
    starts_at: str,
    ends_at: str,
    *asset_codes: str,
) -> Any:
    """Create a draft reservation through the CLI and return its document."""
    args = _reservation_window_args("create", customer_code, starts_at, ends_at, asset_codes)
    return cli_ok(db, capsys, *args)


def confirm_reservation_cli(
    db: str, capsys: pytest.CaptureFixture[str], reservation_id: str
) -> Any:
    """Confirm a draft reservation through the CLI."""
    return cli_ok(db, capsys, "reservation", "confirm", reservation_id)


def checkout_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    reservation_id: str,
    *,
    at: str,
    deposit_held: str,
) -> Any:
    """Check a confirmed reservation out through the CLI."""
    return cli_ok(
        db,
        capsys,
        "rental",
        "checkout",
        reservation_id,
        "--at",
        at,
        "--deposit-held",
        deposit_held,
    )


def hire_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    customer_code: str,
    starts_at: str,
    ends_at: str,
    *asset_codes: str,
    deposit: str,
) -> tuple[int, int]:
    """Book, confirm and check out assets; return (reservation, rental)."""
    reservation = create_reservation_cli(
        db, capsys, customer_code, starts_at, ends_at, *asset_codes
    )
    reservation_id = str(reservation["id"])
    confirm_reservation_cli(db, capsys, reservation_id)
    rental = checkout_cli(db, capsys, reservation_id, at=starts_at, deposit_held=deposit)
    return int(reservation_id), int(rental["id"])


def return_rental_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    rental_id: str,
    *,
    at: str,
    damage: str | None = None,
    cleaning: str | None = None,
) -> Any:
    """Return a rental through the CLI, with counter charges if any."""
    args = ["rental", "return", rental_id, "--at", at]
    return _run_with_options(db, capsys, args, [("--damage", damage), ("--cleaning", cleaning)])


def pay_rental_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    customer_code: str,
    rental_id: str,
    amount: str,
    method: str,
    *,
    note: str | None = None,
) -> Any:
    """Pay against one rental through the CLI."""
    args = [
        "rental",
        "pay",
        "--customer",
        customer_code,
        "--amount",
        amount,
        "--rental",
        rental_id,
        "--method",
        method,
    ]
    return _run_with_options(db, capsys, args, [("--note", note)])


def refund_deposit_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    rental_id: str,
    amount: str,
    *,
    method: str | None = None,
) -> Any:
    """Refund part or all of a rental's held deposit through the CLI."""
    args = ["rental", "refund-deposit", rental_id, "--amount", amount]
    return _run_with_options(db, capsys, args, [("--method", method)])


def settle_rental_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    customer_code: str,
    rental_id: str,
    amount: str,
    method: str,
    deposit_refund: str,
) -> None:
    """Pay a rental's charges in full and refund its deposit, via CLI."""
    pay_rental_cli(db, capsys, customer_code, rental_id, amount, method)
    refund_deposit_cli(db, capsys, rental_id, deposit_refund)


# Operational and report/read-side drivers, split at those seams.
# Imported last: both modules build on cli_ok/run_cli_json above.
from cli_ops_drivers import *  # noqa: E402, F403
from cli_report_drivers import *  # noqa: E402, F403
