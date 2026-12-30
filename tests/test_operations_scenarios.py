"""Operations scenarios end to end through the CLI, exact figures throughout.

Three stories from the depot floor: a hire photographed out and back with
a late return, a handover and a stocktake; fleet care where documents,
a service plan and an insurance claim all come due together; and a
month-end scorecard with a payment reminder chasing the balance it
reports.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (
    balances_row_cli,
    customer_balance_cli,
    hire_cli,
    insurance_claim_summary_cli,
    maintenance_forecast_cli,
    missing_documents_cli,
    missing_photos_cli,
    payment_reminder_schedule_cli,
    register_document_cli,
    register_photo_cli,
    return_rental_cli,
    run_cli_json,
    seed_cli,
    settle_rental_cli,
    stocktake_cli,
    write_json_file,
)
from conftest import cli_ok as ok

FLEET = (
    ("GEN-1", "Generator", "100.00", "500.00", "5000.00"),
    ("DRILL-1", "Rotary drill", "40.00", "200.00", "450.00"),
)


def _hire_generator(db: str, capsys: pytest.CaptureFixture[str]) -> int:
    """Hire GEN-1 to CUST-1, 2-4 February, 500.00 deposit held."""
    _, rental_id = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2026-02-02T09:00:00Z",
        "2026-02-04T09:00:00Z",
        "GEN-1",
        deposit="500.00",
    )
    return rental_id


def test_photographed_hire_handover_and_stocktake(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET)
    rental_id = _hire_generator(db, capsys)

    # No condition photos yet: the pair is incomplete and says so.
    code, missing = missing_photos_cli(db, capsys, str(rental_id))
    assert code == 1
    assert missing["incomplete_rentals"] == 1
    assert missing["missing_checkout"] == 1
    assert missing["missing_return"] == 0  # still out: pending, not a gap

    code, _ = register_photo_cli(
        db,
        capsys,
        "GEN-1",
        kind="checkout",
        reference="photos/gen1-out.jpg",
        rental_id=str(rental_id),
        at="2026-02-02T09:05:00Z",
    )
    assert code == 0
    # A return photo before the return itself is refused, nothing written.
    code, refused = register_photo_cli(
        db,
        capsys,
        "GEN-1",
        kind="return",
        reference="photos/gen1-back.jpg",
        rental_id=str(rental_id),
        at="2026-02-04T09:05:00Z",
    )
    assert code == 1
    assert refused["error"] == "rental_not_returned"

    # The morning after the due instant, handover leads with the problem.
    code, handover = run_cli_json(db, capsys, "handover", "show", "--at", "2026-02-05T09:00:00Z")
    assert code == 1
    assert handover["summary"]["out_rentals"] == 1
    assert handover["summary"]["overdue_rentals"] == 1
    assert handover["summary"]["deposits_held_cents"] == 50_000

    # Returned a day and an hour late: one late day past the grace.
    returned = return_rental_cli(
        db, capsys, str(rental_id), at="2026-02-05T10:00:00Z", cleaning="5.00"
    )
    assert returned["late_days"] == 1
    code, _ = register_photo_cli(
        db,
        capsys,
        "GEN-1",
        kind="return",
        reference="photos/gen1-back.jpg",
        rental_id=str(rental_id),
        at="2026-02-05T10:30:00Z",
    )
    assert code == 0
    code, missing = missing_photos_cli(db, capsys, str(rental_id))
    assert code == 0
    assert missing["complete_rentals"] == 1
    assert missing["complete_lines"] == 1

    # 200.00 hire + 100.00 late + 5.00 cleaning; deposit back in full.
    settle_rental_cli(db, capsys, "CUST-1", str(rental_id), "305.00", "card", "500.00")
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 0
    row = balances_row_cli(db, capsys, "CUST-1")
    assert row["balance_cents"] == 0
    assert row["deposit_held_cents"] == 0

    # Stocktake: seeing only the generator leaves the drill missing.
    code, count = stocktake_cli(db, capsys, "show", "MAIN", "GEN-1")
    assert code == 1
    assert [entry["code"] for entry in count["missing"]] == ["DRILL-1"]
    assert count["missing_count"] == 1
    code, recorded = stocktake_cli(db, capsys, "record", "MAIN", "GEN-1", "DRILL-1")
    assert code == 0
    assert recorded["missing"] == []
    assert recorded["unexpected"] == []

    # The asset's own story and month agree with what happened.
    timeline = ok(db, capsys, "asset", "timeline", "GEN-1")
    kinds = [event["kind"] for event in timeline["events"]]
    assert "reservation" in kinds
    assert "rental_checkout" in kinds
    assert "rental_return" in kinds
    calendar = ok(db, capsys, "asset", "month-calendar", "GEN-1", "--year", "2026", "--month", "2")
    assert calendar["days_in_month"] == 28
    assert calendar["booked_days"] == 3  # 2, 3 and the morning of the 4th
    assert calendar["free_days"] == 25
    assert calendar["busy_seconds"] == 172_800


def test_documents_service_plan_and_insurance_claim(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET[:1])

    ok(
        db,
        capsys,
        "insurance",
        "record",
        "GEN-1",
        "--insurer",
        "Acme Mutual",
        "--policy-number",
        "POL-2026-1",
        "--premium",
        "600.00",
        "--from",
        "2026-01-01T00:00:00Z",
        "--to",
        "2027-01-01T00:00:00Z",
        "--excess",
        "250.00",
    )
    register_document_cli(
        db,
        capsys,
        "GEN-1",
        kind="certificate",
        title="Pressure test certificate",
        reference="Binder 4, page 12",
        expires_at="2027-01-01T00:00:00Z",
    )
    requirements = write_json_file(
        tmp_path / "requirements.json", {"TOOLS": ["certificate", "manual"]}
    )
    code, gaps = missing_documents_cli(db, capsys, requirements)
    assert code == 1
    assert gaps["assets_with_gaps"] == 1
    assert gaps["missing"][0]["asset_code"] == "GEN-1"
    assert gaps["missing"][0]["missing"] == [
        {"kind": "manual", "reason": "absent", "expires_at": None}
    ]
    register_document_cli(
        db,
        capsys,
        "GEN-1",
        kind="manual",
        title="Operator manual",
        reference="Shelf 2",
    )
    code, gaps = missing_documents_cli(db, capsys, requirements)
    assert code == 0
    assert gaps["assets_with_gaps"] == 0
    assert gaps["compliant_assets"] == 1

    # A 30-day service plan last done on 1 January is overdue by February,
    # with no cost history to estimate from — stated, not invented.
    ok(
        db,
        capsys,
        "service-plan",
        "create",
        "--asset",
        "GEN-1",
        "--name",
        "Monthly service",
        "--interval-days",
        "30",
        "--last-done-at",
        "2026-01-01T09:00:00Z",
    )
    code, forecast = maintenance_forecast_cli(
        db, capsys, at="2026-02-02T09:00:00Z", within_days="30"
    )
    assert code == 1
    assert forecast["overdue_count"] == 1
    assert forecast["unknown_estimate_count"] == 1
    assert forecast["entries"][0]["estimated_cost_cents"] is None
    assert forecast["entries"][0]["covering_order_id"] is None

    generated = ok(db, capsys, "service-plan", "generate", "--as-of", "2026-02-02T09:00:00Z")
    assert len(generated["generated"]) == 1
    assert generated["skipped"] == []
    code, forecast = maintenance_forecast_cli(
        db, capsys, at="2026-02-02T09:00:00Z", within_days="30"
    )
    assert forecast["covered_count"] == 1

    # Damage in February claims on the policy in force at the incident.
    claim = ok(
        db,
        capsys,
        "insurance-claim",
        "file",
        "GEN-1",
        "--description",
        "Forklift punctured the fuel tank",
        "--claimed",
        "2000.00",
        "--incident-at",
        "2026-02-01T15:00:00Z",
        "--filed-at",
        "2026-02-03T09:00:00Z",
        "--reference",
        "CLM-1",
    )
    code, summary = insurance_claim_summary_cli(db, capsys)
    assert code == 1
    assert summary["open_claimed_cents"] == 200_000

    settled = ok(
        db,
        capsys,
        "insurance-claim",
        "settle",
        str(claim["id"]),
        "--approved",
        "1800.00",
        "--at",
        "2026-02-20T09:00:00Z",
    )
    assert settled["excess_applied_cents"] == 25_000
    assert settled["payout_cents"] == 155_000
    assert settled["unrecovered_cents"] == 45_000
    code, summary = insurance_claim_summary_cli(db, capsys)
    assert code == 0
    assert summary["claimed_cents"] == 200_000
    assert summary["payout_cents"] == 155_000
    assert summary["open_claimed_cents"] == 0


def test_scorecard_and_payment_reminder(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET)
    rental_id = _hire_generator(db, capsys)
    # Two late days, unpaid; the customer is unimpressed.
    returned = return_rental_cli(db, capsys, str(rental_id), at="2026-02-06T09:00:00Z")
    assert returned["late_days"] == 2
    ok(
        db,
        capsys,
        "survey",
        "record",
        str(rental_id),
        "--score",
        "2",
        "--comment",
        "Generator cut out twice",
        "--at",
        "2026-02-07T09:00:00Z",
    )

    scorecard = ok(
        db,
        capsys,
        "report",
        "depot-scorecard",
        "--from",
        "2026-01-01T00:00:00Z",
        "--to",
        "2027-01-01T00:00:00Z",
    )
    main = next(row for row in scorecard["depots"] if row["depot_code"] == "MAIN")
    assert main["revenue_cents"] == 40_000  # 200.00 hire + 200.00 late
    assert main["maintenance_cost_cents"] == 0
    assert main["profit_cents"] == 40_000
    assert main["due_lines"] == 1
    assert main["overdue_lines"] == 1
    assert main["overdue_rate_percent"] == 100.0
    assert main["survey_count"] == 1
    assert main["survey_average_score"] == 2.0
    assert main["survey_low_score_count"] == 1
    assert scorecard["totals"]["revenue_cents"] == 40_000

    # A month past due, the balance earns a final reminder.
    code, schedule = payment_reminder_schedule_cli(db, capsys, at="2026-03-10T09:00:00Z")
    assert code == 1
    assert schedule["totals"]["due_count"] == 1
    assert schedule["totals"]["due_balance_cents"] == 40_000
    assert schedule["totals"]["due_overdue_cents"] == 40_000
    due = schedule["due"][0]
    assert due["customer_code"] == "CUST-1"
    assert due["level"] == 3
    assert due["level_name"] == "final"
    assert due["due_reason"] == "first_reminder"

    ok(
        db,
        capsys,
        "payment-reminder",
        "record",
        "CUST-1",
        "--at",
        "2026-03-10T10:00:00Z",
        "--channel",
        "letter",
    )
    # Sent yesterday: nothing is due again inside the repeat interval.
    code, schedule = payment_reminder_schedule_cli(db, capsys, at="2026-03-11T09:00:00Z")
    assert code == 0
    assert schedule["totals"]["due_count"] == 0
    sent = ok(db, capsys, "payment-reminder", "list", "--customer", "CUST-1", "--level", "3")
    assert sent["count"] == 1
    assert sent["reminders"][0]["channel"] == "letter"
    assert sent["reminders"][0]["balance_cents"] == 40_000
