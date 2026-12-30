"""Report and read-side CLI driving helpers for the scenario tests.

Split from ``cli_drivers`` at the report seam: the drivers that fetch
a document (reports, balances, summaries, forecasts, show commands)
rather than mutate state. ``cli_drivers`` re-exports every name here,
and ``conftest`` re-exports them again, so tests keep importing from
one place.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from cli_drivers import CliAsset, _reservation_window_args, cli_ok, run_cli_json

__all__ = [
    "DRILL_CLI_ASSET",
    "GENERATOR_CLI_ASSET",
    "WIDE_REPORT_WINDOW",
    "balances_row_cli",
    "claim_summary_cli",
    "customer_balance_cli",
    "doctor_report_cli",
    "entry_by_code",
    "handover_cli",
    "import_customers_cli",
    "insurance_claim_summary_cli",
    "maintenance_forecast_cli",
    "missing_documents_cli",
    "missing_photos_cli",
    "months_by_label",
    "outstanding_balances_cli",
    "payment_reminder_schedule_cli",
    "quote_reservation_cli",
    "record_quote_cli",
    "report_cli",
    "revenue_report_cli",
    "rows_by_code",
    "show_invoice_cli",
    "show_rental_cli",
    "stocktake_cli",
    "totals_by_kind",
    "utilization_report_cli",
    "window_cli_args",
]

# The report suites' shared fleet, matching the seed_fleet rates.
GENERATOR_CLI_ASSET: CliAsset = ("GEN-1", "Generator", "100.00", "500.00", "5000.00")
DRILL_CLI_ASSET: CliAsset = ("DRILL-1", "Rotary drill", "40.00", "200.00", "450.00")

# A window wide enough to hold every recorded charge, for reports
# that window on recording time rather than hire time.
WIDE_REPORT_WINDOW = ("--from", "2020-01-01T00:00:00Z", "--to", "2030-01-01T00:00:00Z")


def window_cli_args(starts_at: str, ends_at: str) -> tuple[str, str, str, str]:
    """Half-open --from/--to argv for one report window."""
    return ("--from", starts_at, "--to", ends_at)


def report_cli(db: str, capsys: pytest.CaptureFixture[str], name: str, *args: str) -> Any:
    """One named report document through the CLI."""
    return cli_ok(db, capsys, "report", name, *args)


def _windowed_report_cli(
    db: str, capsys: pytest.CaptureFixture[str], name: str, starts_at: str, ends_at: str
) -> Any:
    """One windowed report document through the CLI."""
    return report_cli(db, capsys, name, *window_cli_args(starts_at, ends_at))


def _at_cli(db: str, capsys: pytest.CaptureFixture[str], *args: str, at: str, ok_only: bool) -> Any:
    """One ``--at`` document through the CLI, asserting success or not."""
    if ok_only:
        return cli_ok(db, capsys, *args, "--at", at)
    return run_cli_json(db, capsys, *args, "--at", at)


def _summary_cli(db: str, capsys: pytest.CaptureFixture[str], group: str, *, ok_only: bool) -> Any:
    """One group's summary document through the CLI."""
    if ok_only:
        return cli_ok(db, capsys, group, "summary")
    return run_cli_json(db, capsys, group, "summary")


def quote_reservation_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    customer_code: str,
    starts_at: str,
    ends_at: str,
    *asset_codes: str,
    at: str,
) -> tuple[int, Any]:
    """Quote a window through the CLI; return (exit status, document).

    A quote over a held window is a negative answer (exit 1) with the
    priced document, so callers get the status instead of an assert.
    """
    args = _reservation_window_args("quote", customer_code, starts_at, ends_at, asset_codes)
    args += ["--at", at]
    return run_cli_json(db, capsys, *args)


def customer_balance_cli(db: str, capsys: pytest.CaptureFixture[str], customer_code: str) -> Any:
    """One customer's balance document through the CLI."""
    return cli_ok(db, capsys, "customer", "balance", customer_code)


def balances_row_cli(db: str, capsys: pytest.CaptureFixture[str], customer_code: str) -> Any:
    """One customer's row from the balances report through the CLI."""
    balances = cli_ok(db, capsys, "report", "balances")
    return next(row for row in balances if row["customer_code"] == customer_code)


def show_invoice_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    rental_id: str,
    *,
    tax_percent: str,
    at: str,
) -> Any:
    """One rental's invoice document through the CLI."""
    return cli_ok(
        db, capsys, "invoice", "show", rental_id, "--tax-percent", tax_percent, "--at", at
    )


def missing_documents_cli(
    db: str, capsys: pytest.CaptureFixture[str], requirements_file: str
) -> tuple[int, Any]:
    """Document gaps against a requirements file; (exit status, document)."""
    return run_cli_json(db, capsys, "document", "missing", "--requirements-file", requirements_file)


def maintenance_forecast_cli(
    db: str, capsys: pytest.CaptureFixture[str], *, at: str, within_days: str
) -> tuple[int, Any]:
    """Maintenance forecast; return (exit status, document)."""
    return run_cli_json(
        db,
        capsys,
        "report",
        "maintenance-forecast",
        "--at",
        at,
        "--within-days",
        within_days,
    )


def insurance_claim_summary_cli(db: str, capsys: pytest.CaptureFixture[str]) -> tuple[int, Any]:
    """Insurance claim summary; return (exit status, document)."""
    return _summary_cli(db, capsys, "insurance-claim", ok_only=False)


def payment_reminder_schedule_cli(
    db: str, capsys: pytest.CaptureFixture[str], *, at: str
) -> tuple[int, Any]:
    """Payment reminder schedule; return (exit status, document)."""
    return _at_cli(db, capsys, "payment-reminder", "schedule", at=at, ok_only=False)


def record_quote_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    customer_code: str,
    asset_code: str,
    starts_at: str,
    ends_at: str,
    *,
    total: str,
    sent_at: str,
) -> Any:
    """Record a sent quote in the follow-up log through the CLI."""
    return cli_ok(
        db,
        capsys,
        "quote-followup",
        "record",
        customer_code,
        asset_code,
        "--from",
        starts_at,
        "--to",
        ends_at,
        "--total",
        total,
        "--sent-at",
        sent_at,
    )


def show_rental_cli(db: str, capsys: pytest.CaptureFixture[str], rental_id: str) -> Any:
    """One rental's statement document through the CLI."""
    return cli_ok(db, capsys, "rental", "show", rental_id)


def stocktake_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    action: str,
    depot_code: str,
    *seen_codes: str,
) -> tuple[int, Any]:
    """Show or record a stocktake; return (exit status, document).

    A count with discrepancies is a negative answer (exit 1), so
    callers get the status instead of an assert.
    """
    return run_cli_json(db, capsys, "stocktake", action, depot_code, *seen_codes)


def missing_photos_cli(
    db: str, capsys: pytest.CaptureFixture[str], rental_id: str
) -> tuple[int, Any]:
    """Photo-pair completeness for one rental; (exit status, document)."""
    return run_cli_json(db, capsys, "photo", "missing", "--rental", rental_id)


def claim_summary_cli(db: str, capsys: pytest.CaptureFixture[str]) -> Any:
    """Damage-claim summary document through the CLI."""
    return _summary_cli(db, capsys, "claim", ok_only=True)


def revenue_report_cli(
    db: str, capsys: pytest.CaptureFixture[str], starts_at: str, ends_at: str
) -> Any:
    """Revenue report over one window through the CLI."""
    return _windowed_report_cli(db, capsys, "revenue", starts_at, ends_at)


def utilization_report_cli(
    db: str, capsys: pytest.CaptureFixture[str], starts_at: str, ends_at: str
) -> Any:
    """Utilization report over one window through the CLI."""
    return _windowed_report_cli(db, capsys, "utilization", starts_at, ends_at)


def _index_rows(
    rows: Sequence[dict[str, Any]], key: str, value: str | None = None
) -> dict[str, Any]:
    """Index report rows by one field, keeping the row or one value."""
    if value is None:
        return {row[key]: row for row in rows}
    return {row[key]: row[value] for row in rows}


def rows_by_code(rows: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Index report rows by their asset code."""
    return _index_rows(rows, "code")


def totals_by_kind(rows: Sequence[dict[str, Any]]) -> dict[str, int]:
    """Index revenue rows by charge kind, keeping exact cent totals."""
    return _index_rows(rows, "kind", "total_cents")


def entry_by_code(report: dict[str, Any], code: str, *, entries: str = "entries") -> dict[str, Any]:
    """One ranked report entry by its code, for exact assertions."""
    return rows_by_code(report[entries])[code]


def months_by_label(entry: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """One trend entry's months indexed by their ``YYYY-MM`` label."""
    return _index_rows(entry["months"], "label")


def outstanding_balances_cli(db: str, capsys: pytest.CaptureFixture[str]) -> Any:
    """Customers still owing money, through the CLI."""
    return cli_ok(db, capsys, "report", "balances", "--outstanding")


def doctor_report_cli(db: str, capsys: pytest.CaptureFixture[str], *, at: str) -> Any:
    """Doctor report at one instant through the CLI."""
    return _at_cli(db, capsys, "doctor", at=at, ok_only=True)


def import_customers_cli(db: str, capsys: pytest.CaptureFixture[str], path: str) -> tuple[int, Any]:
    """Import customers from a file; return (exit status, document).

    A corrupt file exits 2 and a partial import exits 1, so callers
    get the status instead of an assert.
    """
    return run_cli_json(db, capsys, "import", "customers", path)


def handover_cli(db: str, capsys: pytest.CaptureFixture[str], *, at: str) -> Any:
    """Shift-handover document at one instant through the CLI."""
    return _at_cli(db, capsys, "handover", "show", at=at, ok_only=True)
