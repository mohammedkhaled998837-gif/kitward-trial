"""README examples beyond the quick start, executed as written.

``test_docs_examples`` runs the quick-start block and checks the command
reference against the parser. This file covers the other command blocks
the README tells a new user to run — importing the sample data, the
JSON/actor line, and backup/restore/export — plus a guard that the
architecture paragraph names every module that actually ships, so a new
module cannot land undocumented in the README.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import pytest

from kitward.cli import main

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")


def shell_blocks() -> list[list[list[str]]]:
    """Every ``kitward ...`` command in the README, grouped by shell block."""
    blocks: list[list[list[str]]] = []
    for block in re.findall(r"```sh\n(.*?)```", README, flags=re.DOTALL):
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
        if commands:
            blocks.append(commands)
    return blocks


def block_containing(needle: str) -> list[list[str]]:
    matches = [block for block in shell_blocks() if any(needle in cmd for cmd in block)]
    assert len(matches) == 1, f"expected one README block containing {needle!r}"
    return matches[0]


def run_block(
    commands: list[list[str]],
    capsys: pytest.CaptureFixture[str],
    substitutions: dict[str, str],
) -> list[str]:
    outputs: list[str] = []
    for command in commands:
        argv = [substitutions.get(part, part) for part in command[1:]]
        assert main(argv) == 0, f"README command failed: {' '.join(command)}"
        outputs.append(capsys.readouterr().out)
    return outputs


def test_readme_sample_import_block_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    commands = block_containing("examples/depots.json")
    assert [cmd[3] for cmd in commands] == ["init", "import", "import", "import", "import"]
    substitutions = {"kitward.db": str(tmp_path / "kitward.db")}
    substitutions.update(
        {
            f"examples/{name}": str(ROOT / "examples" / name)
            for name in ("depots.json", "categories.json", "customers.json", "assets.json")
        }
    )
    outputs = run_block(commands, capsys, substitutions)
    # Depots, categories, customers, assets import in dependency order.
    assert "imported: 3" in outputs[1]
    assert "imported: 4" in outputs[2]
    assert "imported: 5" in outputs[3]
    assert "imported: 10" in outputs[4]


def test_readme_json_actor_line_runs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Seed the rental the line inspects, through the quick-start story.
    database = str(tmp_path / "kitward.db")
    seed = [
        ["--db", database, "init"],
        ["--db", database, "depot", "add", "--code", "MAIN", "--name", "Main depot"],
        ["--db", database, "category", "add", "--code", "TOOLS", "--name", "Power tools"],
        [
            "--db",
            database,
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
        ],
        ["--db", database, "customer", "add", "--code", "CUST-1", "--name", "Example Customer"],
        [
            "--db",
            database,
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
        ],
        ["--db", database, "reservation", "confirm", "1"],
        [
            "--db",
            database,
            "rental",
            "checkout",
            "1",
            "--at",
            "2026-01-05T09:00:00Z",
            "--deposit-held",
            "100.00",
        ],
    ]
    for argv in seed:
        assert main(argv) == 0
        capsys.readouterr()

    commands = block_containing("--actor")
    assert len(commands) == 1
    outputs = run_block(commands, capsys, {"kitward.db": database})
    statement = json.loads(outputs[0])
    assert statement["status"] == "out"
    assert statement["balance_cents"] == 5_000
    assert statement["deposit_held_cents"] == 10_000


def test_readme_backup_restore_export_block_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    database = str(tmp_path / "kitward.db")
    assert main(["--db", database, "init"]) == 0
    assert main(["--db", database, "customer", "add", "--code", "CUST-1", "--name", "Example"]) == 0
    capsys.readouterr()

    backup = str(tmp_path / "kitward-2026-01-05.db")
    restored = str(tmp_path / "kitward-restored.db")
    export = tmp_path / "customers.csv"
    commands = block_containing("backup")
    assert [cmd[1] if cmd[1] != "--db" else cmd[3] for cmd in commands] == [
        "backup",
        "restore",
        "export",
    ]
    run_block(
        commands,
        capsys,
        {
            "kitward.db": database,
            "/backups/kitward-2026-01-05.db": backup,
            "kitward-restored.db": restored,
            "customers.csv": str(export),
        },
    )
    assert Path(backup).exists()
    assert Path(restored).exists()
    csv_text = export.read_text(encoding="utf-8")
    assert "CUST-1" in csv_text

    # The restored database answers for itself.
    assert main(["--db", restored, "--json", "customer", "list"]) == 0
    customers = json.loads(capsys.readouterr().out)
    assert [row["code"] for row in customers] == ["CUST-1"]


def test_readme_architecture_names_every_module() -> None:
    section = README.split("## Architecture", 1)[1].split("## Documentation", 1)[0]
    modules = sorted(
        path.stem for path in (ROOT / "src" / "kitward").glob("*.py") if path.stem != "__init__"
    )
    assert len(modules) >= 40, "module walk matched too little; guard is broken"
    missing = [name for name in modules if f"`{name}`" not in section]
    assert not missing, f"README architecture does not name: {', '.join(missing)}"


def test_readme_features_name_the_current_surface() -> None:
    features = " ".join(README.split("## Features", 1)[1].split("## Install", 1)[0].lower().split())
    for phrase in (
        "extension",
        "meter log",
        "stocktake",
        "capacity",
        "discount codes",
        "rate cards",
        "payment plans",
        "depreciation",
        "disposal",
        "tax",
        "forecast",
        "retention",
        "labels",
        "operator",
        "prometheus",
        "service plans",
    ):
        assert phrase in features, f"README features do not mention {phrase!r}"
