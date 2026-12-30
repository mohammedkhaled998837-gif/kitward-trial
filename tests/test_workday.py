"""The README working day, executed verbatim against the example files.

The day uses ordinary files with ordinary mistakes: a duplicated
customer row, a customer with no name, a duplicated booking and a
booking for equipment the shop does not own. Only the two imports may
fail, each reporting exactly the rows the README promises; the rest of
the day closes at the hand-computed total.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

from kitward.cli import main

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")


def workday_commands() -> list[list[str]]:
    section = README.split("## A full working day", 1)[1].split("\n## ", 1)[0]
    block = re.search(r"```bash\n(.*?)```", section, flags=re.DOTALL)
    assert block is not None, "working day section has no command block"
    return [
        shlex.split(line.strip())
        for line in block.group(1).splitlines()
        if line.strip().startswith("kitward ")
    ]


def test_full_working_day(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    substitutions = {
        "kitward.db": str(tmp_path / "kitward.db"),
        "kitward-backup.db": str(tmp_path / "kitward-backup.db"),
        "examples/workday/customers.csv": str(ROOT / "examples" / "workday" / "customers.csv"),
        "examples/workday/bookings.csv": str(ROOT / "examples" / "workday" / "bookings.csv"),
    }
    results: list[tuple[int, str]] = []
    for command in workday_commands():
        argv = [substitutions.get(part, part) for part in command[1:]]
        code = main(argv)
        captured = capsys.readouterr()
        results.append((code, captured.out + captured.err))

    # Only the two imports fail, on exactly the rows the README names.
    failures = [index for index, (code, _out) in enumerate(results) if code != 0]
    assert failures == [4, 5]
    assert results[4][0] == 1
    assert "imported: 2" in results[4][1]
    assert results[5][0] == 1
    assert "booked: 1" in results[5][1]
    assert "skipped: 2" in results[5][1]

    # Hand arithmetic: 2 days at 25.00 is 50.00, deposit 100.00 held and
    # refunded, so the day closes invoiced, paid and at zero balance.
    invoice = results[8][1]
    assert re.search(r"^total_cents: 50\.00$", invoice, flags=re.MULTILINE), invoice
    assert "75.00" not in invoice
    balances = results[11][1]
    assert "customer_code=CUST-1" in balances
    assert balances.count("balance_cents=0.00") == 2, balances
    assert balances.count("deposit_held_cents=0.00") == 2, balances
    assert "25.00" not in balances
    backup = tmp_path / "kitward-backup.db"
    assert backup.exists() and backup.stat().st_size > 0
