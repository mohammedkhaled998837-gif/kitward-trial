from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_NAMES = {
    "STATE.md",
    "TODO.md",
    "PLAN.md",
    "NOTES.md",
    "SCRATCH.md",
    ".env",
}
FORBIDDEN_SUFFIXES = (".db", ".log", ".pyc")


def tracked_files() -> list[str]:
    git = shutil.which("git")
    if git is None:
        return []
    result = subprocess.run(
        [git, "-C", str(ROOT), "ls-files"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return []
    return [line for line in result.stdout.splitlines() if line]


def test_tracked_tree_has_no_internal_or_private_files() -> None:
    offenders = [
        path
        for path in tracked_files()
        if Path(path).name in FORBIDDEN_NAMES or path.endswith(FORBIDDEN_SUFFIXES)
    ]
    assert offenders == []
