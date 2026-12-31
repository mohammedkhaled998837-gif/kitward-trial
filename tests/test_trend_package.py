"""The shared trend package: one reader per source, file invariants."""

from __future__ import annotations

import ast
from pathlib import Path

from kitward.store import Store
from kitward.trend.sources import read_charges, read_maintenance, read_payments
from seeders import (
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_maintenance_order,
    insert_payment,
    insert_returned_rental,
)

START = "2026-01-01T00:00:00Z"
END = "2026-03-01T00:00:00Z"
PACKAGE = Path(__file__).resolve().parent.parent / "src" / "kitward" / "trend"


def _world() -> Store:
    store = Store.open(":memory:")
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "A-1", depot, category)
    customer = insert_customer(store, "CUST-1")
    insert_returned_rental(
        store,
        1,
        customer,
        [asset],
        checked_out_at="2026-01-05T00:00:00Z",
        due_at="2026-01-20T00:00:00Z",
        deposit_held_cents=50000,
    )
    insert_charge(store, 1, "rental", 10000, "2026-01-10T00:00:00Z")
    insert_payment(store, customer, 1, "payment", 10000, "2026-01-11T00:00:00Z")
    insert_payment(store, customer, 1, "deposit", 50000, "2026-01-05T00:00:00Z")
    insert_maintenance_order(
        store, asset, "2026-02-01T00:00:00Z", "done", 7000, ends_at="2026-02-03T00:00:00Z"
    )
    return store


def test_source_readers_return_window_rows() -> None:
    store = _world()
    charges = read_charges(store, START, END)
    assert [(row.kind, row.amount_cents, row.month) for row in charges] == [
        ("rental", 10000, "2026-01")
    ]
    assert [line.depot_code for line in charges[0].lines] == ["NORTH"]
    payments = read_payments(store, START, END)
    assert [(row.kind, row.amount_cents) for row in payments] == [
        ("payment", 10000),
        ("deposit", 50000),
    ]
    maintenance = read_maintenance(store, START, END)
    assert [(row.cost_cents, row.month) for row in maintenance] == [(7000, "2026-02")]


def test_package_files_stay_under_600_lines() -> None:
    for path in PACKAGE.rglob("*.py"):
        assert len(path.read_text(encoding="utf-8").splitlines()) <= 600, path


def test_package_imports_no_underscore_names() -> None:
    for path in PACKAGE.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    assert not alias.name.startswith("_"), (path, alias.name)


def test_support_modules_define_no_unused_functions() -> None:
    import re

    root = Path(__file__).resolve().parent.parent
    support = [
        root / "src" / "kitward" / "trend_support.py",
        root / "src" / "kitward" / "scoped_trend_support.py",
        *sorted((PACKAGE / "sources").glob("*.py")),
        *sorted((PACKAGE / "scopes").glob("*.py")),
    ]
    corpus = {
        path: path.read_text(encoding="utf-8")
        for path in [*root.glob("src/**/*.py"), *root.glob("tests/**/*.py")]
    }
    unused = []
    for path in support:
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.FunctionDef):
                pattern = re.compile(rf"\b{re.escape(node.name)}\b")
                refs = sum(
                    len(pattern.findall(text)) for other, text in corpus.items() if other != path
                )
                internal = len(pattern.findall(path.read_text(encoding="utf-8"))) - 1
                if refs == 0 and internal == 0:
                    unused.append(f"{path.name}:{node.lineno} {node.name}")
    assert unused == []
