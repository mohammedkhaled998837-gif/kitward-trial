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

from kitward import __version__
from kitward.cli import main
from kitward.cli_parser import build_parser

# Every group the parser exposes, including the bookings import and
# the web screen groups; a new group must be added here deliberately.
EXPECTED_COMMANDS = {
    "init",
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


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a developer's Kitward environment out of the contract."""
    for name in (
        "KITWARD_DB",
        "KITWARD_LOG_LEVEL",
        "KITWARD_LOG_FORMAT",
        "KITWARD_REQUIRE_OPERATOR",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture()
def db(tmp_path: Path) -> str:
    return str(tmp_path / "kitward.db")


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = main(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def run_db(
    db: str, capsys: pytest.CaptureFixture[str], *args: str, actor: str = "contract-tester"
) -> tuple[int, str, str]:
    return run(capsys, "--db", db, "--actor", actor, *args)


def seed(db: str, capsys: pytest.CaptureFixture[str]) -> None:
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


def test_parser_exposes_exactly_the_documented_command_groups() -> None:
    parser = build_parser()
    subparsers = [
        action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
    ]
    assert len(subparsers) == 1
    assert set(subparsers[0].choices) == EXPECTED_COMMANDS


@pytest.mark.parametrize("command", sorted(EXPECTED_COMMANDS))
def test_every_command_group_help_exits_zero(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as raised:
        main([command, "--help"])
    captured = capsys.readouterr()
    assert raised.value.code == 0
    assert f"usage: kitward {command}" in captured.out
    assert captured.err == ""


def test_root_help_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        main(["--help"])
    captured = capsys.readouterr()
    assert raised.value.code == 0
    assert "usage: kitward" in captured.out
    assert "Equipment rental and lending operations." in captured.out
    assert captured.err == ""


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--not-a-flag"],
        ["depot", "list", "--not-a-flag"],
        ["depot", "not-an-action"],
        ["--format", "xml", "depot", "list"],
        ["depot", "list", "--format", "csv"],
    ],
)
def test_bad_flags_and_missing_command_exit_two(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as raised:
        main(argv)
    captured = capsys.readouterr()
    assert raised.value.code == 2
    assert captured.out == ""
    assert "usage: kitward" in captured.err


def test_unknown_command_exits_two(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        main(["frobnicate"])
    captured = capsys.readouterr()
    assert raised.value.code == 2
    assert captured.out == ""
    assert "invalid choice: 'frobnicate'" in captured.err


def test_version_exits_zero_and_names_the_build(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as raised:
        main(["--version"])
    captured = capsys.readouterr()
    assert raised.value.code == 0
    assert captured.out == f"kitward {__version__}\n"
    assert captured.err == ""


def test_json_format_renders_list_and_record_results(
    db: str, capsys: pytest.CaptureFixture[str]
) -> None:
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


def test_json_flag_is_an_alias_for_json_format(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed(db, capsys)
    code, out, err = run(capsys, "--db", db, "--json", "depot", "show", "MAIN")
    assert (code, err) == (0, "")
    assert json.loads(out)["code"] == "MAIN"


def test_csv_format_renders_a_list_with_exact_cents_and_decimal_companions(
    db: str, capsys: pytest.CaptureFixture[str]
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


def test_table_format_renders_a_list_as_aligned_rows(
    db: str, capsys: pytest.CaptureFixture[str]
) -> None:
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
    db: str, capsys: pytest.CaptureFixture[str], output_format: str
) -> None:
    seed(db, capsys)
    code, out, err = run(capsys, "--db", db, "--format", output_format, "asset", "show", "DRILL-1")
    assert code == 2
    assert out == ""
    assert "error [bad_render_input]:" in err


@pytest.mark.parametrize(
    ("output_format", "expected"),
    [("csv", ""), ("table", "(none)\n"), ("json", "[]\n")],
)
def test_formats_render_an_empty_list(
    db: str,
    capsys: pytest.CaptureFixture[str],
    output_format: str,
    expected: str,
) -> None:
    code, _, err = run_db(db, capsys, "init")
    assert (code, err) == (0, "")
    code, out, err = run(capsys, "--db", db, "--format", output_format, "depot", "list")
    assert (code, out, err) == (0, expected, "")


def test_text_is_the_default_format(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    seed(db, capsys)
    code, out, err = run(capsys, "--db", db, "depot", "show", "MAIN")
    assert (code, err) == (0, "")
    assert "code: MAIN" in out
    assert "name: Main depot" in out


@pytest.mark.parametrize(
    ("flag", "value", "error_code"),
    [
        ("--log-level", "chatty", "bad_log_level"),
        ("--log-format", "xml", "bad_log_format"),
    ],
)
def test_bad_log_configuration_exits_two(
    db: str,
    capsys: pytest.CaptureFixture[str],
    flag: str,
    value: str,
    error_code: str,
) -> None:
    code, out, err = run(capsys, "--db", db, flag, value, "init")
    assert code == 2
    assert out == ""
    assert f"error [{error_code}]:" in err


def test_actor_is_recorded_in_the_audit_trail(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run_db(db, capsys, "init", actor="alice-ops")
    assert (code, err) == (0, "")
    code, _, err = run_db(
        db,
        capsys,
        "depot",
        "add",
        "--code",
        "MAIN",
        "--name",
        "Main depot",
        actor="alice-ops",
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


def test_default_actor_is_local(db: str, capsys: pytest.CaptureFixture[str]) -> None:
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
