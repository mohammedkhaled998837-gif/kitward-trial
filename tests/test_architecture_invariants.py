"""Architecture invariants from docs/architecture.md, enforced as tests.

The document promises a layered package, an exit-status contract,
half-open booking windows, snapshotted prices, deposit custody kept
out of balances, read-only reports and append-only migrations. Each
promise gets one test here so the document cannot drift from the code
silently; the detailed behaviour of each rule lives in its own suite.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from conftest import START, at, confirm_ok, raises_code, seed_registry_fleet
from kitward import (
    bookings,
    doctor,
    errors,
    ledger,
    price_history,
    rentals,
    reports,
    secrets,
)
from kitward.store import MIGRATIONS, Store

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "kitward"

CLI_MODULES = {
    "cli",
    "cli_commands",
    "cli_dispatch_backoffice",
    "cli_dispatch_growth",
    "cli_dispatch_ops",
    "cli_parser",
    "cli_parser_ops",
    "cli_parser_reports",
    "cli_dispatch_field",
    "cli_parser_field",
    "cli_parser_booking",
    "cli_dispatch_commerce",
    "cli_dispatch_registers",
    "cli_parser_system",
    "cli_dispatch_service_plans",
    "cli_dispatch_report_analytics",
    "cli_dispatch_report_analytics2",
    "cli_parser_reports2",
    "cli_parser_reports2_tail",
    "cli_parser_reports3",
    "cli_parser_reports3_tail",
    "cli_parser_reports4",
    "cli_dispatch_report_analytics3",
    "cli_dispatch_report_analytics4",
    "cli_dispatch_report_analytics5",
    "cli_dispatch_report_analytics5_tail",
    "cli_dispatch_report_analytics6",
    "cli_dispatch_report_analytics7",
    "cli_dispatch_report_core",
    "cli_dispatch_waitlist",
    "render",
}
PURE_MODULES = {"pricing", "money", "timeparse", "validation", "errors"}


def _imports(module: str) -> set[str]:
    """Kitward modules one source file imports, by short name."""
    tree = ast.parse((PACKAGE / f"{module}.py").read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "kitward":
                names.update(alias.name for alias in node.names)
            elif node.module.startswith("kitward."):
                names.add(node.module.split(".")[1])
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("kitward."):
                    names.add(alias.name.split(".")[1])
    return names


def test_architecture_document_names_every_module() -> None:
    document = (ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
    modules = sorted(path.stem for path in PACKAGE.glob("*.py"))
    assert modules, "package directory not found"
    missing = [name for name in modules if f"`{name}`" not in document]
    assert missing == []


def test_domain_modules_never_import_the_cli() -> None:
    offenders = {
        module: sorted(_imports(module) & CLI_MODULES)
        for module in sorted(path.stem for path in PACKAGE.glob("*.py"))
        if module not in CLI_MODULES
    }
    assert {name: hits for name, hits in offenders.items() if hits} == {}


def test_pure_rules_never_touch_the_database() -> None:
    for module in sorted(PURE_MODULES):
        assert "store" not in _imports(module), module


def test_exit_status_contract() -> None:
    assert errors.ValidationError.exit_status == 2
    assert errors.EnvironmentError_.exit_status == 2
    assert errors.NotFoundError.exit_status == 1
    assert errors.ConflictError.exit_status == 1
    assert errors.StateError.exit_status == 1
    for cls in (
        errors.ValidationError,
        errors.NotFoundError,
        errors.ConflictError,
        errors.StateError,
        errors.EnvironmentError_,
    ):
        assert issubclass(cls, errors.KitwardError)
        assert cls.code


def test_secrets_redact_and_fail_closed() -> None:
    value = secrets.SecretValue("https://public@example.invalid/1")
    assert "example.invalid" not in repr(value)
    assert "example.invalid" not in str(value)
    assert secrets.SecretError.exit_status == 2
    assert issubclass(secrets.SecretError, errors.ValidationError)
    # A configured-but-unusable backend never falls back to the env.
    with raises_code(errors.ValidationError, "bad_secret"):
        secrets.get_secret(
            "KITWARD_SENTRY_DSN",
            environ={
                "KITWARD_SECRET_BACKEND": "file,env",
                "KITWARD_SENTRY_DSN": "https://stale@example.invalid/2",
            },
        )


def test_migrations_are_contiguous_from_one() -> None:
    versions = [version for version, _statements in MIGRATIONS]
    assert versions == list(range(1, len(versions) + 1))


def test_touching_windows_both_confirm_but_overlap_conflicts(store: Store, actor: str) -> None:
    seed_registry_fleet(store, actor, ["GEN-1"])
    first = bookings.create_reservation(
        store, actor, "CUST-1", START, at(days=2), asset_codes=["GEN-1"]
    )
    touching = bookings.create_reservation(
        store, actor, "CUST-1", at(days=2), at(days=4), asset_codes=["GEN-1"]
    )
    overlapping = bookings.create_reservation(
        store, actor, "CUST-1", at(days=1), at(days=3), asset_codes=["GEN-1"]
    )
    confirm_ok(store, actor, first["id"])
    confirm_ok(store, actor, touching["id"])
    with raises_code(errors.ConflictError, "booking_conflict"):
        bookings.confirm_reservation(store, actor, overlapping["id"])


def test_rate_change_never_rewrites_a_snapshotted_booking(store: Store, actor: str) -> None:
    seed_registry_fleet(store, actor, ["GEN-1"])
    draft = bookings.create_reservation(
        store, actor, "CUST-1", START, at(days=2), asset_codes=["GEN-1"]
    )
    assert draft["quoted_cents"] == 20_000
    price_history.record_rate_change(store, actor, "GEN-1", 30_000, "seasonal uplift")
    confirm_ok(store, actor, draft["id"])
    rental = rentals.checkout(store, actor, draft["id"], START, deposit_held_cents=50_000)
    statement = ledger.rental_statement(store, rental["id"])
    assert statement["charges_cents"] == 20_000


def test_deposit_custody_never_moves_the_balance(store: Store, actor: str) -> None:
    seed_registry_fleet(store, actor, ["GEN-1"])
    draft = bookings.create_reservation(
        store, actor, "CUST-1", START, at(days=2), asset_codes=["GEN-1"]
    )
    confirm_ok(store, actor, draft["id"])
    rental = rentals.checkout(store, actor, draft["id"], START, deposit_held_cents=50_000)
    assert ledger.customer_balance_cents(store, "CUST-1") == 20_000
    rentals.return_rental(store, actor, rental["id"], at(days=2))
    ledger.record_payment(store, actor, "CUST-1", 20_000, rental_id=rental["id"])
    ledger.refund_deposit(store, actor, rental["id"], 50_000)
    assert ledger.customer_balance_cents(store, "CUST-1") == 0


def test_reports_and_doctor_write_nothing(store: Store, actor: str) -> None:
    seed_registry_fleet(store, actor, ["GEN-1"])
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")["n"]
    reports.revenue(store, START, at(days=7))
    reports.customer_balances(store)
    reports.utilization(store, START, at(days=7))
    doctor.doctor(store, now=START)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")["n"]
    assert after == before


@pytest.mark.parametrize("code", ["booking_conflict", "customer_blocked", "bad_window"])
def test_documented_error_codes_are_stable(code: str) -> None:
    document = (ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
    assert f"`{code}`" in document
