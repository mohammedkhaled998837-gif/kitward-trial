"""The documentation is executable: README quick start, examples, commands.

These tests run what the docs tell a new user to run. If a command, flag or
amount in the README stops matching the CLI, or an example file stops
importing cleanly, or ``docs/commands.md`` names a command the parser does
not have — or the parser grows a command the reference never documents —
the suite fails here rather than the user failing at the counter.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
from pathlib import Path

import pytest

from kitward.cli import build_parser, main

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


def quick_start_commands() -> list[list[str]]:
    """The ``kitward ...`` lines from the README quick-start shell block."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    section = readme.split("## Quick start", 1)[1]
    block = section.split("```sh", 1)[1].split("```", 1)[0]
    commands: list[list[str]] = []
    pending = ""
    for line in block.splitlines():
        stripped = line.strip()
        if pending:
            stripped = f"{pending} {stripped}"
            pending = ""
        if stripped.endswith("\\"):
            pending = stripped[:-1].strip()
            continue
        if stripped.startswith("kitward "):
            commands.append(shlex.split(stripped))
    return commands


def test_readme_quick_start_runs_end_to_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    commands = quick_start_commands()
    # init, depot, category, asset, customer, create, confirm, checkout,
    # return, balances: the whole first-run story must stay in the README.
    assert len(commands) == 10
    database = str(tmp_path / "kitward.db")
    outputs: list[str] = []
    for command in commands:
        argv = [database if part == "kitward.db" else part for part in command[1:]]
        assert main(argv) == 0, f"quick-start command failed: {' '.join(command)}"
        outputs.append(capsys.readouterr().out)

    assert "integrity: ok" in outputs[0]
    assert "code: MAIN" in outputs[1]
    assert "code: DRILL-1" in outputs[3]
    assert "daily_rate_cents: 25.00" in outputs[3]
    # Two days at 25.00, deposit quoted separately at 100.00.
    assert "status: draft" in outputs[5]
    assert "quoted_cents: 50.00" in outputs[5]
    assert "deposit_cents: 100.00" in outputs[5]
    assert "status: confirmed" in outputs[6]
    assert "status: out" in outputs[7]
    assert "deposit_held_cents: 100.00" in outputs[7]
    assert "status: returned" in outputs[8]
    assert "late_days: 0" in outputs[8]
    # On-time return: 50.00 owed, 100.00 deposit still held, not netted.
    assert "customer_code=CUST-1" in outputs[9]
    assert "charges_cents=50.00" in outputs[9]
    assert "balance_cents=50.00" in outputs[9]
    assert "deposit_held_cents=100.00" in outputs[9]


def run_json(capsys: pytest.CaptureFixture[str], database: Path, *argv: str) -> object:
    assert main(["--db", str(database), "--json", *argv]) == 0
    return json.loads(capsys.readouterr().out)


def test_examples_import_cleanly_in_order(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    database = tmp_path / "examples.db"
    expected = [
        ("depots", "depots.json", 3),
        ("categories", "categories.json", 4),
        ("customers", "customers.json", 5),
        ("assets", "assets.json", 10),
    ]
    for table, filename, count in expected:
        result = run_json(capsys, database, "import", table, str(EXAMPLES / filename))
        # The import result names dry_run explicitly; a real import
        # reports False rather than leaving the mode unstated.
        assert result == {"imported": count, "errors": [], "dry_run": False}, (
            f"{filename} did not import cleanly"
        )

    depots = run_json(capsys, database, "depot", "list")
    assert isinstance(depots, list)
    assert [row["code"] for row in depots] == ["MAIN", "NORTH", "WEST"]

    customers = run_json(capsys, database, "customer", "list")
    assert isinstance(customers, list)
    assert len(customers) == 5
    by_code = {row["code"]: row for row in customers}
    assert by_code["CUST-1"]["credit_limit_cents"] == 200_000
    assert by_code["CUST-4"]["credit_limit_cents"] == 0

    assets = run_json(capsys, database, "asset", "list")
    assert isinstance(assets, list)
    assert len(assets) == 10
    asset_by_code = {row["code"]: row for row in assets}
    generator = asset_by_code["GEN-1"]
    assert generator["category_code"] == "POWER"
    assert generator["depot_code"] == "MAIN"
    assert generator["daily_rate_cents"] == 6_000
    assert generator["deposit_cents"] == 25_000
    assert asset_by_code["HEDGE-1"]["status"] == "maintenance"

    # The imported registry is usable, not just stored: GEN-2 is past its
    # service interval (460 meter hours, serviced at 210, interval 200),
    # and availability excludes the asset in maintenance.
    due = run_json(capsys, database, "maintenance", "due")
    assert isinstance(due, list)
    assert [row["asset_code"] for row in due] == ["GEN-2"]
    assert due[0]["hours_since_service"] == 250

    free = run_json(
        capsys,
        database,
        "availability",
        "--from",
        "2026-01-05T09:00:00Z",
        "--to",
        "2026-01-07T09:00:00Z",
    )
    assert isinstance(free, list)
    free_codes = {row["code"] for row in free}
    assert "DRILL-1" in free_codes
    assert "HEDGE-1" not in free_codes
    assert len(free_codes) == 9


def parser_commands() -> dict[str, set[str]]:
    """Top-level commands mapped to their subcommands, from the real parser."""
    commands: dict[str, set[str]] = {}
    for action in build_parser()._actions:
        if not isinstance(action, argparse._SubParsersAction):
            continue
        for name, subparser in action.choices.items():
            subcommands: set[str] = set()
            for sub_action in subparser._actions:
                if isinstance(sub_action, argparse._SubParsersAction):
                    subcommands.update(sub_action.choices)
            commands[name] = subcommands
    return commands


def documented_commands(known: dict[str, set[str]]) -> set[tuple[str, str | None]]:
    """Command paths named in docs/commands.md, e.g. ("depot", "add").

    A span such as ``depot activate|deactivate CODE`` names two paths.
    Spans whose first word is not a top-level command (flags, file names,
    amounts) are not command references and are skipped; a lowercase second
    word is a subcommand reference and must exist.
    """
    text = (ROOT / "docs" / "commands.md").read_text(encoding="utf-8")
    # Fenced blocks would break backtick pairing; command references in the
    # reference are inline spans, some of them wrapped across lines.
    text = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
    found: set[tuple[str, str | None]] = set()
    for span in re.findall(r"`([^`]+)`", text):
        tokens = span.split()
        if not tokens or tokens[0] not in known:
            continue
        top = tokens[0]
        if len(tokens) > 1 and re.fullmatch(r"[a-z][a-z-]*(\|[a-z][a-z-]*)*", tokens[1]):
            for subcommand in tokens[1].split("|"):
                found.add((top, subcommand))
        else:
            found.add((top, None))
    return found


def test_every_documented_command_exists_in_the_parser() -> None:
    known = parser_commands()
    assert "reservation" in known and "confirm" in known["reservation"]
    documented = documented_commands(known)
    # Guard against the extractor silently matching nothing.
    assert len(documented) >= 100
    for top, subcommand in sorted(documented, key=lambda path: (path[0], path[1] or "")):
        assert top in known, f"docs/commands.md names unknown command {top!r}"
        if subcommand is not None:
            assert subcommand in known[top], (
                f"docs/commands.md names {top} {subcommand}, "
                f"but the parser has {sorted(known[top])}"
            )
    # The reference must cover the whole surface a user can reach for the
    # core workflows, not just whichever commands happen to be documented.
    for path in [
        ("init", None),
        ("availability", None),
        ("export", None),
        ("import", None),
        ("backup", None),
        ("restore", None),
        ("depot", "add"),
        ("asset", "add"),
        ("customer", "balance"),
        ("kit", "create"),
        ("reservation", "confirm"),
        ("rental", "checkout"),
        ("rental", "return"),
        ("rental", "refund-deposit"),
        ("maintenance", "due"),
        ("inspection", "record"),
        ("transfer", "receive"),
        ("report", "revenue"),
        ("audit", "list"),
    ]:
        assert path in documented, f"docs/commands.md does not document {path}"


def test_every_parser_command_is_documented() -> None:
    """The reverse direction: no reachable command may be undocumented."""
    known = parser_commands()
    documented = documented_commands(known)
    # Every leaf command the parser accepts: each subcommand of a group,
    # or the group itself when it takes no subcommand.
    reachable: set[tuple[str, str | None]] = set()
    for top, subcommands in known.items():
        if subcommands:
            reachable.update((top, subcommand) for subcommand in subcommands)
        else:
            reachable.add((top, None))
    # Guard against the parser walk silently matching nothing.
    assert len(reachable) >= 100
    missing = sorted(reachable - documented, key=lambda path: (path[0], path[1] or ""))
    assert not missing, "docs/commands.md does not document: " + ", ".join(
        top if sub is None else f"{top} {sub}" for top, sub in missing
    )
