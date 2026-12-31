"""Every report command runs once through the real CLI.

The report group is derived from ``build_parser()`` itself, so a
report added to the parser is swept here without editing a list,
and the derived set must equal the read classification in
``REPORT_READ_ACTIONS``. Each command runs with ``--json`` on a
seeded shop (depot MAIN, category TOOLS, asset DRILL-1, customer
CUST-1) with its required arguments filled from the fixtures
below; every failure is collected and reported together. A report
answers with exit 0, or exit 1 when it has findings; anything else,
unparseable stdout, or a traceback is a failure.

This sweep exists because ``report operator-activity`` crashed:
its ``--action`` filter stored into the same ``action`` attribute
as the chosen subcommand, so dispatch fell through to the asset
history fallback and died on the missing asset. The filters now
store as ``actor_filter``/``action_filter`` and the parser refuses
any option whose dest is ``action`` or ``command``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from conftest import Capsys, run_cli_json_raw, seed_cli
from kitward.cli_parser import build_parser
from kitward.cli_parser_support import add_options
from kitward.operator_report_commands import REPORT_READ_ACTIONS

# Required-argument values by dest, for the seeded shop. A report
# whose required dest is missing here fails the sweep by name, so
# the fixture grows deliberately with the command.
_VALUES = {
    "starts_at": "2026-01-01T00:00:00Z",
    "ends_at": "2027-01-01T00:00:00Z",
    "asset": "DRILL-1",
    "depot": "MAIN",
    "customer": "CUST-1",
    "method": "straight_line",
    "life_years": "5",
    "salvage_percent": "10",
    "step_days": "30",
    "year": "2026",
    "month": "2",
    "tax_percent": "10",
    "metric": "revenue",
    "scope": "customer",
}


def _report_parsers() -> dict[str, argparse.ArgumentParser]:
    """The report subcommands, derived from the built parser."""
    parser = build_parser()
    groups = [
        action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
    ]
    report = groups[0].choices["report"]
    actions = [
        action for action in report._actions if isinstance(action, argparse._SubParsersAction)
    ]
    return dict(actions[0].choices)


# Arguments a command needs beyond its parser-required ones: the
# trend window is optional in the parser because some metrics read
# --at instead, but revenue by customer needs the window.
_EXTRA_ARGS = {
    "trend": ["--from", _VALUES["starts_at"], "--to", _VALUES["ends_at"]],
}


def _required_args(
    name: str,
    parser: argparse.ArgumentParser,
    files: dict[str, str],
    values: dict[str, str] | None = None,
) -> list[str]:
    """One value for every required argument the command declares."""
    values = _VALUES if values is None else values
    args: list[str] = list(_EXTRA_ARGS.get(name, []))
    for action in parser._actions:
        positional = not action.option_strings
        if not action.required and not (positional and action.nargs not in {"?", "*"}):
            continue
        if action.dest == "budgets_file":
            # The monthly budget reads depot totals; the maintenance
            # budget reads category preventive/corrective splits.
            key = "maintenance_budgets" if name.startswith("maintenance-") else "budgets"
            value = files[key]
        elif action.dest == "limits_file":
            value = files["limits"]
        else:
            value = values[action.dest]
        if positional:
            args.append(value)
        else:
            args += [action.option_strings[0], value]
    return args


def _fixture_files(tmp_path: Path) -> dict[str, str]:
    """The budget/limit files report commands read, written once."""
    files = {
        "budgets": str(tmp_path / "budgets.json"),
        "maintenance_budgets": str(tmp_path / "maintenance-budgets.json"),
        "limits": str(tmp_path / "limits.json"),
    }
    Path(files["budgets"]).write_text(json.dumps({"MAIN": 500_000}), encoding="utf-8")
    Path(files["maintenance_budgets"]).write_text(
        json.dumps({"TOOLS": {"preventive_cents": 5_000, "corrective_cents": 5_000}}),
        encoding="utf-8",
    )
    Path(files["limits"]).write_text(json.dumps({"MAIN": {"TOOLS": 5}}), encoding="utf-8")
    return files


def test_report_commands_match_the_read_classification() -> None:
    commands = _report_parsers()
    assert len(commands) == 192
    assert set(commands) == set(REPORT_READ_ACTIONS)


def test_every_report_command_answers_json(tmp_path: Path, capsys: Capsys) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    files = _fixture_files(tmp_path)

    failures: list[str] = []
    for name, parser in sorted(_report_parsers().items()):
        try:
            args = _required_args(name, parser, files)
        except KeyError as missing:
            failures.append(f"{name}: no fixture value for required {missing}")
            continue
        try:
            code, out, err = run_cli_json_raw(db, capsys, "report", name, *args)
        except Exception as exc:  # collected, not raised: report them all
            failures.append(f"{name}: raised {type(exc).__name__}: {exc}")
            continue
        if code not in (0, 1):
            failures.append(f"{name}: exit {code}, stderr {err.strip()[:200]}")
        elif "Traceback" in out or "Traceback" in err:
            failures.append(f"{name}: traceback in output")
        else:
            try:
                json.loads(out)
            except json.JSONDecodeError:
                failures.append(f"{name}: stdout is not JSON: {out.strip()[:200]}")
    assert failures == []


def test_operator_activity_filters_keep_the_command_and_actor(
    tmp_path: Path, capsys: Capsys
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)

    # The filters store apart from the chosen action and from the
    # global --actor identity.
    parsed = build_parser().parse_args(
        [
            "--actor",
            "alice",
            "report",
            "operator-activity",
            "--actor",
            "tester",
            "--action",
            "asset.create",
            "--entity",
            "asset",
        ]
    )
    assert parsed.command == "report"
    assert parsed.action == "operator-activity"
    assert parsed.actor == "alice"
    assert parsed.actor_filter == "tester"
    assert parsed.action_filter == "asset.create"
    assert parsed.entity == "asset"

    def activity(*filters: str) -> dict[str, Any]:
        code, out, err = run_cli_json_raw(db, capsys, "report", "operator-activity", *filters)
        assert code == 0, err
        result: dict[str, Any] = json.loads(out)
        return result

    whole = activity()
    assert whole["filters"] == {"actor": None, "action": None, "entity": None}
    assert whole["totals"]["event_count"] >= 4

    by_actor = activity("--actor", "tester")
    assert by_actor["filters"]["actor"] == "tester"
    assert by_actor["totals"]["event_count"] == whole["totals"]["event_count"]

    by_action = activity("--action", "asset.create")
    assert by_action["filters"]["action"] == "asset.create"
    assert by_action["totals"]["event_count"] == 1

    by_entity = activity("--entity", "asset")
    assert by_entity["filters"]["entity"] == "asset"
    assert by_entity["totals"]["event_count"] >= 1

    combined = activity("--actor", "tester", "--action", "asset.create", "--entity", "asset")
    assert combined["totals"]["event_count"] == 1

    code, out, err = run_cli_json_raw(
        db, capsys, "report", "operator-activity-rows", "--action", "asset.create"
    )
    assert code == 0, err
    assert isinstance(json.loads(out), list)


def test_option_dest_guard_refuses_action_and_command() -> None:
    def instant(text: str) -> Any:
        raise AssertionError("not called")

    for spec in ("action", "command", "flag:action", "@command", ("action", "required")):
        parser = argparse.ArgumentParser()
        with pytest.raises(ValueError, match="would overwrite"):
            add_options(parser, instant, spec)  # type: ignore[arg-type]

    parser = argparse.ArgumentParser()
    add_options(parser, instant, "action>action_filter", "command>command_filter")
    parsed = parser.parse_args(["--action", "asset.create", "--command", "report"])
    assert parsed.action_filter == "asset.create"
    assert parsed.command_filter == "report"
