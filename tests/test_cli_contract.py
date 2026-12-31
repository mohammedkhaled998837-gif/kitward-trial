"""Contract tests for the command-line surface itself.

These tests pin the promises scripts and operators rely on: every command
group has help, parse failures exit 2, ``--version`` identifies the build,
the global output formats render list and record results predictably, and
mutations are attributed to the actor named on the command line.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
from pathlib import Path

import pytest

from conftest import Capsys, clear_env
from kitward import __version__
from kitward.cli import main
from kitward.cli_parser import build_parser

# Every group the parser exposes, including the bookings import and
# the web screen groups; a new group must be added here deliberately.
EXPECTED_COMMANDS = {
    "init",
    "shop",
    "health",
    "metrics",
    "depot",
    "category",
    "asset",
    "customer",
    "kit",
    "reservation",
    "availability",
    "rental",
    "maintenance",
    "spare-part",
    "inspection",
    "transfer",
    "waitlist",
    "notification",
    "claim",
    "delivery",
    "report",
    "invoice",
    "vendor",
    "purchase-order",
    "cross-hire",
    "service-plan",
    "payment-plan",
    "deposit-plan",
    "label",
    "operator",
    "stocktake",
    "consumable",
    "turnaround",
    "discount-code",
    "meter",
    "retention",
    "rate-card",
    "disposal",
    "insurance",
    "handover",
    "cash-drawer",
    "document",
    "accessory",
    "lost-property",
    "customer-group",
    "warranty-claim",
    "seasonal",
    "credit-control",
    "fuel",
    "survey",
    "depot-hours",
    "quote-followup",
    "photo",
    "customer-tier",
    "insurance-claim",
    "payment-reminder",
    "contract-rate",
    "doctor",
    "export",
    "import",
    "backup",
    "restore",
    "audit",
    "bookings",
    "web",
}


def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a developer's Kitward environment out of the contract."""
    clear_env(
        monkeypatch,
        "KITWARD_DB",
        "KITWARD_LOG_LEVEL",
        "KITWARD_LOG_FORMAT",
        "KITWARD_REQUIRE_OPERATOR",
    )


@pytest.fixture()
def db(tmp_path: Path) -> str:
    return str(tmp_path / "kitward.db")


def run(capsys: Capsys, *args: str) -> tuple[int, str, str]:
    code = main(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def run_db(
    db: str, capsys: Capsys, *args: str, actor: str = "contract-tester"
) -> tuple[int, str, str]:
    return run(capsys, "--db", db, "--actor", actor, *args)


def seed(db: str, capsys: Capsys) -> None:
    commands = [
        ("init",),
        ("depot", "add", "--code", "MAIN", "--name", "Main depot"),
        ("category", "add", "--code", "TOOLS", "--name", "Power tools"),
        (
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
        ),
    ]
    for command in commands:
        code, _, err = run_db(db, capsys, *command)
        assert code == 0, (command, err)


def _exit(capsys: pytest.CaptureFixture[str], argv: list[str], code: int) -> tuple[str, str]:
    with pytest.raises(SystemExit) as raised:
        main(argv)
    captured = capsys.readouterr()
    assert raised.value.code == code
    return captured.out, captured.err


def test_parser_exposes_exactly_the_documented_command_groups() -> None:
    parser = build_parser()
    subparsers = [
        action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
    ]
    assert len(subparsers) == 1
    assert set(subparsers[0].choices) == EXPECTED_COMMANDS


@pytest.mark.parametrize(
    ("argv", "usage", "extra"),
    [
        ([command, "--help"], f"usage: kitward {command}", None)
        for command in sorted(EXPECTED_COMMANDS)
    ]
    + [(["--help"], "usage: kitward", "Equipment rental and lending operations.")],
)
def test_every_command_group_help_exits_zero(
    argv: list[str], usage: str, extra: str | None, capsys: Capsys
) -> None:
    out, err = _exit(capsys, argv, 0)
    assert usage in out
    if extra is not None:
        assert extra in out
    assert err == ""


@pytest.mark.parametrize(
    ("argv", "fragment"),
    [
        ([], "usage: kitward"),
        (["--not-a-flag"], "usage: kitward"),
        (["depot", "list", "--not-a-flag"], "usage: kitward"),
        (["depot", "not-an-action"], "usage: kitward"),
        (["--format", "xml", "depot", "list"], "usage: kitward"),
        (["depot", "list", "--format", "csv"], "usage: kitward"),
        (["frobnicate"], "invalid choice: 'frobnicate'"),
    ],
)
def test_bad_flags_and_missing_command_exit_two(
    argv: list[str], fragment: str, capsys: Capsys
) -> None:
    out, err = _exit(capsys, argv, 2)
    assert out == ""
    assert fragment in err


def test_version_exits_zero_and_names_the_build(capsys: Capsys) -> None:
    out, err = _exit(capsys, ["--version"], 0)
    assert out == f"kitward {__version__}\n"
    assert err == ""


def test_json_format_renders_list_and_record_results(db: str, capsys: Capsys) -> None:
    seed(db, capsys)

    code, out, err = run(capsys, "--db", db, "--format", "json", "asset", "list")
    assert (code, err) == (0, "")
    rows = json.loads(out)
    assert isinstance(rows, list) and len(rows) == 1
    assert rows[0]["code"] == "DRILL-1"
    assert rows[0]["daily_rate_cents"] == 2500

    code, out, err = run(capsys, "--db", db, "--format", "json", "asset", "show", "DRILL-1")
    assert (code, err) == (0, "")
    record = json.loads(out)
    assert isinstance(record, dict)
    assert record["code"] == "DRILL-1"
    assert record["deposit_cents"] == 10000


def test_json_flag_is_an_alias_for_json_format(db: str, capsys: Capsys) -> None:
    seed(db, capsys)
    code, out, err = run(capsys, "--db", db, "--json", "depot", "show", "MAIN")
    assert (code, err) == (0, "")
    assert json.loads(out)["code"] == "MAIN"


def test_csv_format_renders_a_list_with_exact_cents_and_decimal_companions(
    db: str, capsys: Capsys
) -> None:
    seed(db, capsys)
    code, out, err = run(capsys, "--db", db, "--format", "csv", "asset", "list")
    assert (code, err) == (0, "")
    rows = list(csv.DictReader(io.StringIO(out)))
    assert len(rows) == 1
    assert rows[0]["code"] == "DRILL-1"
    assert rows[0]["daily_rate_cents"] == "2500"
    assert rows[0]["daily_rate"] == "25.00"
    assert rows[0]["deposit_cents"] == "10000"
    assert rows[0]["deposit"] == "100.00"


def test_table_format_renders_a_list_as_aligned_rows(db: str, capsys: Capsys) -> None:
    seed(db, capsys)
    code, out, err = run(capsys, "--db", db, "--format", "table", "asset", "list")
    assert (code, err) == (0, "")
    lines = out.splitlines()
    assert len(lines) == 3
    assert "code" in lines[0] and "daily_rate_cents" in lines[0]
    assert set(lines[1].replace(" ", "")) == {"-"}
    assert "DRILL-1" in lines[2] and "25.00" in lines[2]


@pytest.mark.parametrize("output_format", ["csv", "table"])
def test_tabular_formats_refuse_a_single_record_result(
    db: str, capsys: Capsys, output_format: str
) -> None:
    seed(db, capsys)
    code, out, err = run(capsys, "--db", db, "--format", output_format, "asset", "show", "DRILL-1")
    assert code == 2
    assert out == ""
    assert "error [bad_render_input]:" in err


@pytest.mark.parametrize(
    ("output_format", "expected"), [("csv", ""), ("table", "(none)\n"), ("json", "[]\n")]
)
def test_formats_render_an_empty_list(
    db: str, capsys: Capsys, output_format: str, expected: str
) -> None:
    code, _, err = run_db(db, capsys, "init")
    assert (code, err) == (0, "")
    code, out, err = run(capsys, "--db", db, "--format", output_format, "depot", "list")
    assert (code, out, err) == (0, expected, "")


def test_text_is_the_default_format(db: str, capsys: Capsys) -> None:
    seed(db, capsys)
    code, out, err = run(capsys, "--db", db, "depot", "show", "MAIN")
    assert (code, err) == (0, "")
    assert "code: MAIN" in out
    assert "name: Main depot" in out


@pytest.mark.parametrize(
    ("flag", "value", "error_code"),
    [("--log-level", "chatty", "bad_log_level"), ("--log-format", "xml", "bad_log_format")],
)
def test_bad_log_configuration_exits_two(
    db: str, capsys: Capsys, flag: str, value: str, error_code: str
) -> None:
    code, out, err = run(capsys, "--db", db, flag, value, "init")
    assert code == 2
    assert out == ""
    assert f"error [{error_code}]:" in err


def test_actor_is_recorded_in_the_audit_trail(db: str, capsys: Capsys) -> None:
    code, _, err = run_db(db, capsys, "init", actor="alice-ops")
    assert (code, err) == (0, "")
    code, _, err = run_db(
        db, capsys, "depot", "add", "--code", "MAIN", "--name", "Main depot", actor="alice-ops"
    )
    assert (code, err) == (0, "")

    code, out, err = run(
        capsys,
        "--db",
        db,
        "--actor",
        "audit-reader",
        "--json",
        "audit",
        "list",
        "--entity",
        "depot",
    )
    assert (code, err) == (0, "")
    rows = json.loads(out)
    assert len(rows) == 1
    assert rows[0]["actor"] == "alice-ops"
    assert rows[0]["action"] == "depot.create"
    assert rows[0]["entity"] == "depot"
    assert rows[0]["detail"] == "MAIN"


def test_default_actor_is_local(db: str, capsys: Capsys) -> None:
    code, _, err = run(capsys, "--db", db, "init")
    assert (code, err) == (0, "")
    code, _, err = run(
        capsys, "--db", db, "category", "add", "--code", "TOOLS", "--name", "Power tools"
    )
    assert (code, err) == (0, "")

    code, out, err = run(capsys, "--db", db, "--json", "audit", "list", "--entity", "category")
    assert (code, err) == (0, "")
    rows = json.loads(out)
    assert len(rows) == 1
    assert rows[0]["actor"] == "local"
    assert rows[0]["action"] == "category.create"
