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

# The one capsys fixture type every CLI driver and scenario shares.
Capsys = pytest.CaptureFixture[str]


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
    capsys: Capsys,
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


def run_cli_json_raw(
    db: str, capsys: Capsys, *args: str, actor: str = CLI_ACTOR
) -> tuple[int, str, str]:
    """Run one CLI command with --json; return (exit status, out, err)."""
    code = cli_main(_argv(db, actor, args, json_output=True))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def run_cli_json(db: str, capsys: Capsys, *args: str, actor: str = CLI_ACTOR) -> tuple[int, Any]:
    """Run one CLI command with --json; return (exit status, document)."""
    code, out, err = run_cli_json_raw(db, capsys, *args, actor=actor)
    text = out if out.strip() else err
    return code, json.loads(text) if text.strip() else None


def cli_ok(db: str, capsys: Capsys, *args: str, actor: str = CLI_ACTOR) -> Any:
    """Run one CLI command and assert it answered successfully."""
    code, document = run_cli_json(db, capsys, *args, actor=actor)
    assert code == 0, (args, document)
    return document


def write_import_file(tmp_path: Path, filename: str, content: str | bytes) -> str:
    """Write one import file (text as UTF-8, bytes verbatim); return its path."""
    path = tmp_path / filename
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return str(path)


def write_json_file(path: Path, payload: Any) -> str:
    """Write a JSON definition/import file; return its path as text."""
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


# (code, name, daily rate, deposit, replacement); money as CLI text.
CliAsset = tuple[str, str, str, str, str]


def add_depot_cli(db: str, capsys: pytest.CaptureFixture[str], code: str, name: str) -> Any:
    """Register one depot through the CLI."""
    return cli_ok(db, capsys, "depot", "add", "--code", code, "--name", name)


def add_category_cli(db: str, capsys: pytest.CaptureFixture[str], code: str, name: str) -> Any:
    """Register one category through the CLI."""
    return cli_ok(db, capsys, "category", "add", "--code", code, "--name", name)


def add_customer_cli(
    db: str,
    capsys: Capsys,
    code: str,
    name: str,
    *,
    credit_limit: str | None = None,
) -> Any:
    """Register one customer through the CLI."""
    args = ["customer", "add", "--code", code, "--name", name]
    return _run_with_options(db, capsys, args, [("--credit-limit", credit_limit)])


def assign_customer_group_cli(
    db: str, capsys: pytest.CaptureFixture[str], customer_code: str, group_code: str
) -> Any:
    """Assign one customer to a group through the CLI."""
    return cli_ok(db, capsys, "customer-group", "assign", customer_code, group_code)


def shop_set_cli(
    db: str,
    capsys: Capsys,
    *,
    name: str = "Shop",
    timezone: str = "UTC",
    currency: str = "EGP",
    tax_percent: str = "10",
    terms_days: str = "14",
) -> Any:
    """Set the shop figures by command, as a CLI-only shop does."""
    return cli_ok(
        db,
        capsys,
        "shop",
        "set",
        "--name",
        name,
        "--timezone",
        timezone,
        "--currency",
        currency,
        "--tax-percent",
        tax_percent,
        "--terms-days",
        terms_days,
    )


def seed_cli(
    db: str,
    capsys: Capsys,
    *,
    category: tuple[str, str] = ("TOOLS", "Power tools"),
    assets: Sequence[CliAsset] = (("DRILL-1", "Rotary drill", "25.00", "100.00", "450.00"),),
    customer: tuple[str, str] = ("CUST-1", "Example Customer"),
    credit_limit: str | None = None,
) -> None:
    """Init a database with depot MAIN, one category, assets, a customer."""
    cli_ok(db, capsys, "init")
    add_depot_cli(db, capsys, "MAIN", "Main depot")
    add_category_cli(db, capsys, category[0], category[1])
    for asset in assets:
        add_asset_cli(db, capsys, asset, category_code=category[0])
    add_customer_cli(db, capsys, customer[0], customer[1], credit_limit=credit_limit)


def add_asset_cli(
    db: str,
    capsys: Capsys,
    asset: CliAsset,
    *,
    category_code: str,
    depot_code: str = "MAIN",
    hourly_rate: str | None = None,
    half_day_rate: str | None = None,
    minimum_hours: str | None = None,
    serial: str | None = None,
) -> Any:
    """Register one asset through the CLI; money rides as CLI text."""
    code, name, rate, deposit, replacement = asset
    args = [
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
    ]
    options = [
        ("--hourly-rate", hourly_rate),
        ("--half-day-rate", half_day_rate),
        ("--minimum-hours", minimum_hours),
        ("--serial", serial),
    ]
    return _run_with_options(db, capsys, args, options)


def create_kit_cli(
    db: str, capsys: pytest.CaptureFixture[str], code: str, name: str, *asset_codes: str
) -> Any:
    """Create one kit from its member assets through the CLI."""
    args = ["kit", "create", "--code", code, "--name", name]
    for asset_code in asset_codes:
        args += ["--asset", asset_code]
    return cli_ok(db, capsys, *args)


def _reservation_window_args(
    action: str, customer_code: str, starts_at: str, ends_at: str, asset_codes: Sequence[str]
) -> list[str]:
    """Shared argv for reservation create/quote over one window."""
    args = ["reservation", action, "--customer", customer_code]
    args += ["--from", starts_at, "--to", ends_at]
    for code in asset_codes:
        args += ["--asset", code]
    return args


def create_reservation_cli(
    db: str,
    capsys: Capsys,
    customer_code: str,
    starts_at: str,
    ends_at: str,
    *asset_codes: str,
    kit_codes: Sequence[str] = (),
    weekend_uplift_percent: str | None = None,
    long_rental_threshold_days: str | None = None,
    long_rental_discount_percent: str | None = None,
    customer_discount_percent: str | None = None,
    damage_waiver_percent: str | None = None,
) -> Any:
    """Create a draft reservation through the CLI and return its document."""
    args = _reservation_window_args("create", customer_code, starts_at, ends_at, asset_codes)
    for kit_code in kit_codes:
        args += ["--kit", kit_code]
    options = [
        ("--weekend-uplift-percent", weekend_uplift_percent),
        ("--long-rental-threshold-days", long_rental_threshold_days),
        ("--long-rental-discount-percent", long_rental_discount_percent),
        ("--customer-discount-percent", customer_discount_percent),
        ("--damage-waiver-percent", damage_waiver_percent),
    ]
    return _run_with_options(db, capsys, args, options)


def confirm_reservation_cli(db: str, capsys: Capsys, reservation_id: str) -> Any:
    """Confirm a draft reservation through the CLI."""
    return cli_ok(db, capsys, "reservation", "confirm", reservation_id)


def show_reservation_cli(db: str, capsys: pytest.CaptureFixture[str], reservation_id: str) -> Any:
    """One reservation document through the CLI."""
    return cli_ok(db, capsys, "reservation", "show", reservation_id)


def join_waitlist_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    customer_code: str,
    asset_code: str,
    starts_at: str,
    ends_at: str,
) -> Any:
    """Join the waitlist for one asset window through the CLI."""
    return cli_ok(
        db,
        capsys,
        "waitlist",
        "join",
        "--customer",
        customer_code,
        "--asset",
        asset_code,
        "--from",
        starts_at,
        "--to",
        ends_at,
    )


def cancel_reservation_cli(db: str, capsys: pytest.CaptureFixture[str], reservation_id: str) -> Any:
    """Cancel a reservation through the CLI."""
    return cli_ok(db, capsys, "reservation", "cancel", reservation_id)


def checkout_cli(
    db: str,
    capsys: Capsys,
    reservation_id: str,
    *,
    at: str,
    deposit_held: str | None = None,
    pickup: str | None = None,
    timezone: str | None = None,
) -> Any:
    """Check a confirmed reservation out through the CLI."""
    args = ["rental", "checkout", reservation_id, "--at", at]
    options = [("--deposit-held", deposit_held), ("--pickup", pickup), ("--timezone", timezone)]
    return _run_with_options(db, capsys, args, options)


def hire_cli(
    db: str,
    capsys: Capsys,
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


def hire_february_cli(
    db: str,
    capsys: Capsys,
    asset_code: str,
    deposit: str,
    *,
    customer_code: str = "CUST-1",
    ends_at: str = "2026-02-04T09:00:00Z",
) -> tuple[int, int]:
    """Standard February hire: out 2026-02-02 09:00Z, back ``ends_at``."""
    return hire_cli(
        db, capsys, customer_code, "2026-02-02T09:00:00Z", ends_at, asset_code, deposit=deposit
    )


def return_rental_cli(
    db: str,
    capsys: Capsys,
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
    capsys: Capsys,
    customer_code: str,
    rental_id: str,
    amount: str,
    method: str | None = None,
    *,
    kind: str | None = None,
    note: str | None = None,
    at: str | None = None,
) -> Any:
    """Pay against one rental through the CLI."""
    args = ["rental", "pay", "--customer", customer_code, "--amount", amount]
    _with_option(args, "--kind", kind)
    args += ["--rental", rental_id]
    options = [("--method", method), ("--note", note), ("--at", at)]
    return _run_with_options(db, capsys, args, options)


def charge_rental_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    rental_id: str,
    kind: str,
    amount: str,
    *,
    note: str | None = None,
    taxed: str | None = None,
) -> Any:
    """Add one charge to a rental through the CLI."""
    args = [
        "rental",
        "charge",
        rental_id,
        "--kind",
        kind,
        "--amount",
        amount,
        "--taxed",
        taxed if taxed is not None else ("no" if kind == "other" else "yes"),
    ]
    return _run_with_options(db, capsys, args, [("--note", note)])


def extend_rental_cli(
    db: str, capsys: pytest.CaptureFixture[str], rental_id: str, *, ends_at: str
) -> Any:
    """Extend a rental's due instant through the CLI."""
    return cli_ok(db, capsys, "rental", "extend", rental_id, "--to", ends_at)


def create_payment_plan_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    customer_code: str,
    *,
    instalments: str,
    first_due: str,
    interval_days: str,
) -> Any:
    """Create one instalment payment plan through the CLI."""
    return cli_ok(
        db,
        capsys,
        "payment-plan",
        "create",
        "--customer",
        customer_code,
        "--instalments",
        instalments,
        "--first-due",
        first_due,
        "--interval-days",
        interval_days,
    )


def pay_payment_plan_cli(
    db: str, capsys: pytest.CaptureFixture[str], customer_code: str, amount: str, method: str
) -> Any:
    """Pay one instalment against a customer's plan through the CLI."""
    return cli_ok(
        db,
        capsys,
        "payment-plan",
        "pay",
        "--customer",
        customer_code,
        "--amount",
        amount,
        "--method",
        method,
    )


def group_balances_cli(db: str, capsys: pytest.CaptureFixture[str], group_code: str) -> Any:
    """One customer group's balances document through the CLI."""
    return cli_ok(db, capsys, "customer-group", "balances", group_code)


def refund_deposit_cli(
    db: str,
    capsys: Capsys,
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
    capsys: Capsys,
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
