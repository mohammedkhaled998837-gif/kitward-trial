"""One owed figure everywhere, tax included.

Hand numbers: shop tax 10%, six days at 50.00 = 300.00 rent, tax
30.00, owed 330.00 before payment and 0.00 after paying 330.00.
Every report command runs through the real CLI in both states and
every owed/balance/outstanding/receivable/credit/overdue field in
its JSON must read 33000 or 0 before payment (opening and not-yet
-due figures read 0) and 0 after: a report still counting charges
before tax reads 30000 before and -3000 after, and fails here.
Movement fields (``*_change_cents``, ``balance_effect_cents``,
``running_balance_cents``) are not owed totals and are skipped.
Revenue and profit stay before tax and are not scanned.

The invoice commands read the same frozen figures: show, text and
csv with no ``--tax-percent`` carry the frozen 10%, terms, shop
name and timezone, and a different ``--tax-percent`` is refused
naming the frozen rate.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from conftest import (
    Capsys,
    cli_ok,
    hire_cli,
    pay_rental_cli,
    return_rental_cli,
    run_cli,
    run_cli_json,
    seed_cli,
    shop_set_cli,
)
from test_report_commands_sweep import _VALUES, _fixture_files, _report_parsers, _required_args

_OWED_WORDS = ("balance", "owed", "outstanding", "receivable", "credit", "overdue", "unpaid")
_SKIP_WORDS = (
    "limit",
    "days",
    "count",
    "effect",
    "running",
    "deposit",
    "change",
    "seconds",
    "obligations",
)


def _shop_with_hire(db: str, capsys: Capsys) -> None:
    seed_cli(
        db,
        capsys,
        assets=(("DRILL-1", "Drill", "50.00", "0.00", "900.00"),),
        customer=("C1", "One"),
    )
    shop_set_cli(db, capsys)
    hire_cli(
        db, capsys, "C1", "2026-11-10T09:00:00Z", "2026-11-16T09:00:00Z", "DRILL-1", deposit="0"
    )
    return_rental_cli(db, capsys, "1", at="2026-11-16T09:00:00Z")


def _pay(db: str, capsys: Capsys) -> None:
    pay_rental_cli(db, capsys, "C1", "1", "330.00", "card", at="2026-11-16T10:00:00Z")


def _owed_hits(obj: Any, path: str, hits: list[tuple[str, int]]) -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            if (
                isinstance(value, int)
                and not isinstance(value, bool)
                and any(word in key for word in _OWED_WORDS)
                and not any(word in key for word in _SKIP_WORDS)
            ):
                hits.append((f"{path}/{key}", value))
            _owed_hits(value, f"{path}/{key}", hits)
    elif isinstance(obj, list):
        for index, value in enumerate(obj):
            _owed_hits(value, f"{path}[{index}]", hits)


def test_every_report_owed_includes_tax(tmp_path: Path, capsys: Capsys) -> None:
    db = str(tmp_path / "kitward.db")
    _shop_with_hire(db, capsys)
    files = _fixture_files(tmp_path)
    parsers = _report_parsers()
    values = {**_VALUES, "customer": "C1", "month": "11"}

    for phase, allowed in (("before", {0, 33_000}), ("after", {0})):
        failures: list[str] = []
        seen_330 = 0
        for name, parser in sorted(parsers.items()):
            code, result = run_cli_json(
                db, capsys, "report", name, *_required_args(name, parser, files, values)
            )
            if code not in (0, 1) or not isinstance(result, (dict, list)):
                failures.append(f"{phase} {name}: exit {code}")
                continue
            hits: list[tuple[str, int]] = []
            _owed_hits(result, "", hits)
            for path, value in hits:
                if value == 33_000:
                    seen_330 += 1
                if value not in allowed:
                    failures.append(f"{phase} {name}{path}={value}")
        assert failures == []
        if phase == "before":
            # The named reports really were exercised at 330.00.
            assert seen_330 >= 20
            _pay(db, capsys)


def test_invoice_commands_read_frozen_figures(tmp_path: Path, capsys: Capsys) -> None:
    db = str(tmp_path / "kitward.db")
    _shop_with_hire(db, capsys)
    _pay(db, capsys)
    invoice = cli_ok(db, capsys, "invoice", "show", "1")
    assert invoice["tax_percent"] == 10
    assert invoice["tax_cents"] == 3_000
    assert invoice["total_cents"] == 33_000
    assert invoice["balance_due_cents"] == 0
    assert invoice["payment_terms_days"] == 14
    assert invoice["shop_name"] == "Shop"
    assert invoice["shop_timezone"] == "UTC"

    assert run_cli(db, "invoice", "text", "1") == 0
    text = capsys.readouterr().out
    assert "Tax (10%)" in text and "330.00" in text and "Shop" in text
    assert run_cli(db, "invoice", "csv", "1") == 0
    csv = capsys.readouterr().out
    assert "Tax (10%)" in csv and "33000" in csv and "Shop" in csv

    code, refused = run_cli_json(db, capsys, "invoice", "show", "1", "--tax-percent", "20")
    assert code != 0
    assert "10" in str(refused)
