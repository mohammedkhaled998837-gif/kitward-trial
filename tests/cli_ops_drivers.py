"""Operational CLI driving helpers for the scenario tests.

Split from ``cli_drivers`` at the operations seam: the drivers for
the day-to-day operational commands around a hire (condition photos,
asset documents, purchase-order receiving, deliveries, maintenance
and service plans, damage claims) rather than the core
booking/rental lifecycle. ``cli_drivers`` re-exports every name
here, and ``conftest`` re-exports them again, so tests keep
importing from one place.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from cli_drivers import _with_option, cli_ok, run_cli_json, write_json_file

__all__ = [
    "complete_delivery_cli",
    "confirm_reservation_result_cli",
    "create_service_plan_cli",
    "deliver_rental_cli",
    "purchase_receipt_file",
    "receive_one_asset_cli",
    "receive_purchase_order_cli",
    "register_document_cli",
    "register_photo_cli",
    "schedule_delivery_cli",
    "schedule_maintenance_cli",
    "settle_damage_claim_cli",
]


def _register_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    group: str,
    asset_code: str,
    *,
    kind: str,
    reference: str,
    extra: list[str],
    ok_only: bool,
) -> Any:
    """One asset register entry through the CLI, asserting success or not.

    Photos and documents share the ``register`` shape (asset, kind,
    reference) and differ only in their trailing options and in
    whether a refusal is an answer the caller inspects.
    """
    args = [group, "register", asset_code, "--kind", kind, "--reference", reference, *extra]
    if ok_only:
        return cli_ok(db, capsys, *args)
    return run_cli_json(db, capsys, *args)


def register_photo_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    asset_code: str,
    *,
    kind: str,
    reference: str,
    rental_id: str,
    at: str,
) -> tuple[int, Any]:
    """Register a condition photo; return (exit status, document)."""
    return _register_cli(
        db,
        capsys,
        "photo",
        asset_code,
        kind=kind,
        reference=reference,
        extra=["--rental", rental_id, "--at", at],
        ok_only=False,
    )


def register_document_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    asset_code: str,
    *,
    kind: str,
    title: str,
    reference: str,
    expires_at: str | None = None,
) -> Any:
    """Register an asset document through the CLI."""
    return _register_cli(
        db,
        capsys,
        "document",
        asset_code,
        kind=kind,
        reference=reference,
        extra=_with_option(["--title", title], "--expires-at", expires_at),
        ok_only=True,
    )


def purchase_receipt_file(
    path: Path,
    line_id: int,
    asset_code: str,
    *,
    daily_rate_cents: int,
    deposit_cents: int,
) -> str:
    """Write a one-asset purchase-order receipt file; return its path."""
    return write_json_file(
        path,
        [
            {
                "line_id": line_id,
                "quantity": 1,
                "asset_codes": [asset_code],
                "daily_rate_cents": daily_rate_cents,
                "deposit_cents": deposit_cents,
            }
        ],
    )


def receive_purchase_order_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    order_id: str,
    depot_code: str,
    receipt_file: str,
) -> Any:
    """Receive a purchase order delivery through the CLI."""
    return cli_ok(
        db,
        capsys,
        "purchase-order",
        "receive",
        order_id,
        "--depot",
        depot_code,
        "--file",
        receipt_file,
    )


def schedule_delivery_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    rental_id: str,
    *,
    kind: str,
    address: str,
    at: str,
    fee: str,
) -> Any:
    """Schedule a delivery or collection job through the CLI."""
    return cli_ok(
        db,
        capsys,
        "delivery",
        "schedule",
        "--rental",
        rental_id,
        "--kind",
        kind,
        "--address",
        address,
        "--at",
        at,
        "--fee",
        fee,
    )


def complete_delivery_cli(
    db: str, capsys: pytest.CaptureFixture[str], job_id: str, *, at: str
) -> tuple[int, Any]:
    """Complete a delivery job; return (exit status, document).

    Completing before the scheduled instant is refused, so callers get
    the status instead of an assert.
    """
    return run_cli_json(db, capsys, "delivery", "complete", job_id, "--at", at)


def schedule_maintenance_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    asset_code: str,
    *,
    kind: str,
    starts_at: str,
    ends_at: str,
    cost: str | None = None,
) -> tuple[int, Any]:
    """Schedule a maintenance order; return (exit status, document).

    An overlapping order is refused, so callers get the status instead
    of an assert.
    """
    args = _with_option(
        [
            "maintenance",
            "schedule",
            "--asset",
            asset_code,
            "--kind",
            kind,
            "--from",
            starts_at,
            "--to",
            ends_at,
        ],
        "--cost",
        cost,
    )
    return run_cli_json(db, capsys, *args)


def create_service_plan_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    asset_code: str,
    *,
    name: str,
    interval_days: str,
    last_done_at: str,
) -> Any:
    """Create one time-based service plan through the CLI."""
    return cli_ok(
        db,
        capsys,
        "service-plan",
        "create",
        "--asset",
        asset_code,
        "--name",
        name,
        "--interval-days",
        interval_days,
        "--last-done-at",
        last_done_at,
    )


def confirm_reservation_result_cli(
    db: str, capsys: pytest.CaptureFixture[str], reservation_id: str
) -> tuple[int, Any]:
    """Confirm a draft; return (exit status, document).

    A conflict or blocked customer is a negative answer (exit 1), so
    callers get the status instead of an assert.
    """
    return run_cli_json(db, capsys, "reservation", "confirm", reservation_id)


def deliver_rental_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    rental_id: str,
    *,
    address: str,
    at: str,
    fee: str,
    completed_at: str,
) -> tuple[Any, Any, Any]:
    """Schedule, dispatch and complete a delivery; return every document."""
    job = schedule_delivery_cli(
        db, capsys, rental_id, kind="delivery", address=address, at=at, fee=fee
    )
    dispatched = cli_ok(db, capsys, "delivery", "dispatch", str(job["id"]))
    code, completed = complete_delivery_cli(db, capsys, str(job["id"]), at=completed_at)
    assert code == 0, completed
    return job, dispatched, completed


def settle_damage_claim_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    rental_id: str,
    asset_code: str,
    *,
    claimed: str,
    insurer: str,
    policy_ref: str,
    assessed: str,
    settled_at: str,
) -> tuple[Any, Any, Any, Any]:
    """Open, assess, approve and settle a claim; return every document."""
    claim = cli_ok(
        db,
        capsys,
        "claim",
        "open",
        "--rental",
        rental_id,
        "--asset",
        asset_code,
        "--claimed",
        claimed,
        "--insurer",
        insurer,
        "--policy-ref",
        policy_ref,
    )
    claim_id = str(claim["id"])
    assessed_doc = cli_ok(db, capsys, "claim", "assess", claim_id, "--assessed", assessed)
    approved = cli_ok(db, capsys, "claim", "approve", claim_id)
    settled = cli_ok(db, capsys, "claim", "settle", claim_id, "--at", settled_at)
    return claim, assessed_doc, approved, settled


def receive_one_asset_cli(
    db: str,
    capsys: pytest.CaptureFixture[str],
    receipt_path: Path,
    order_id: str,
    depot_code: str,
    line_id: int,
    asset_code: str,
    *,
    daily_rate_cents: int,
    deposit_cents: int,
) -> Any:
    """Write a one-asset receipt file and receive it against an order."""
    receipt = purchase_receipt_file(
        receipt_path,
        line_id,
        asset_code,
        daily_rate_cents=daily_rate_cents,
        deposit_cents=deposit_cents,
    )
    return receive_purchase_order_cli(db, capsys, order_id, depot_code, receipt)
