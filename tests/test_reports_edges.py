"""Report edges end to end through the CLI, exact figures throughout.

Three stories over one late, damaged hire: the late-return and damage
reports must name the same cents the return posted; the churn band
flips on the exact threshold day; and the money reports window on
recording time, so a hire in February whose charges were recorded
later is invisible to a February revenue window yet fully visible to
the lifetime and ranking reports judged after recording.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (
    GENERATOR_CLI_ASSET,
    WIDE_REPORT_WINDOW,
    hire_cli,
    report_cli,
    return_rental_cli,
    run_cli_json,
    seed_cli,
    window_cli_args,
)

FLEET = (GENERATOR_CLI_ASSET,)
FEBRUARY = window_cli_args("2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z")


def late_damaged_hire(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    """Two days booked, returned two days late with 50.00 of damage.

    Charges posted: rental 20000, late 20000, damage 5000; deposit
    50000 held and never refunded, nothing paid.
    """
    seed_cli(db, capsys, assets=FLEET)
    _, rental = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2026-02-02T09:00:00Z",
        "2026-02-04T09:00:00Z",
        "GEN-1",
        deposit="500.00",
    )
    returned = return_rental_cli(db, capsys, str(rental), at="2026-02-06T09:00:00Z", damage="50.00")
    assert returned["late_days"] == 2


def test_late_and_damage_reports_name_the_posted_cents(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    late_damaged_hire(db, capsys)

    late = report_cli(db, capsys, "late-returns", *FEBRUARY)
    assert late["totals"]["returned_count"] == 1
    assert late["totals"]["late_count"] == 1
    assert late["totals"]["late_rate_percent"] == 100.0
    assert late["totals"]["total_late_days"] == 2
    assert late["totals"]["total_late_seconds"] == 172800
    # Charged equals expected: no waiver, no hand-added late fee.
    assert late["totals"]["late_charged_cents"] == 20000
    assert late["totals"]["late_expected_cents"] == 20000
    assert late["totals"]["late_variance_cents"] == 0
    assert late["worst_returns"][0]["customer_code"] == "CUST-1"
    assert late["still_out_overdue"]["count"] == 0

    # The return fell in February; a March cohort is empty, not zero-late
    # with a fabricated rate.
    march = report_cli(
        db, capsys, "late-returns", *window_cli_args("2026-03-01T00:00:00Z", "2026-04-01T00:00:00Z")
    )
    assert march["totals"]["returned_count"] == 0
    assert march["totals"]["late_rate_percent"] is None

    damage = report_cli(db, capsys, "damage-analytics", *WIDE_REPORT_WINDOW)
    asset = damage["assets"][0]
    assert asset["asset_code"] == "GEN-1"
    assert asset["charge_gross_cents"] == 5000
    assert asset["charge_net_cents"] == 5000
    assert asset["damaged_rentals"] == 1
    assert asset["rentals_returned"] == 1
    assert asset["share_of_net_damage_percent"] == 100.0
    # No inspection and no claim: those rates stay null, never zero.
    assert asset["fail_percent"] is None
    assert asset["recovery_percent"] is None


def test_churn_band_flips_on_the_exact_threshold_day(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    late_damaged_hire(db, capsys)

    # Returned 2026-02-06; 89 days later is still active, 90 is at risk.
    active = report_cli(db, capsys, "churn", "--at", "2026-05-06T09:00:00Z")
    assert active["customers"][0]["status"] == "active"
    assert active["customers"][0]["recency_days"] == 89
    assert active["totals"]["at_risk_count"] == 0

    at_risk = report_cli(db, capsys, "churn", "--at", "2026-05-07T09:00:00Z")
    assert at_risk["customers"][0]["status"] == "at_risk"
    assert at_risk["customers"][0]["recency_days"] == 90
    assert at_risk["totals"]["at_risk_count"] == 1
    assert at_risk["totals"]["churned_count"] == 0
    assert at_risk["at_risk"][0]["customer_code"] == "CUST-1"


def test_recording_time_windows_and_lifetime_totals(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    late_damaged_hire(db, capsys)

    # Charges are stamped when recorded, after February, so the
    # February revenue window is empty even though the hire was not.
    february = report_cli(db, capsys, "revenue-by-category", *FEBRUARY)
    assert february["totals"]["total_cents"] == 0
    assert february["totals"]["charge_count"] == 0

    wide = report_cli(db, capsys, "revenue-by-category", *WIDE_REPORT_WINDOW)
    assert wide["totals"]["total_cents"] == 45000
    assert wide["totals"]["gross_cents"] == 45000
    assert wide["totals"]["credits_cents"] == 0
    assert wide["totals"]["charge_count"] == 3
    assert wide["totals"]["unattributed_cents"] == 0
    assert sum(row["total_cents"] for row in wide["by_category"]) == 45000
    assert sum(row["total_cents"] for row in wide["by_depot"]) == 45000
    assert sum(row["total_cents"] for row in wide["by_kind"]) == 45000

    # Seasonality windows on booked time instead: two booked days in
    # February, no February revenue, peak month February.
    seasonality = report_cli(
        db, capsys, "seasonality", *window_cli_args("2026-01-01T00:00:00Z", "2026-04-01T00:00:00Z")
    )
    assert seasonality["totals"]["booked_seconds"] == 172800
    assert seasonality["totals"]["revenue_cents"] == 0
    assert seasonality["peak_month"] == "February"

    # Judged before the charges were recorded, the customer is
    # unrated; judged after, lifetime value is the full 45000 with
    # the deposit still custody, never income.
    early = report_cli(db, capsys, "credit-score", "--at", "2026-03-01T00:00:00Z")
    assert early["totals"]["unrated_count"] == 1
    assert early["totals"]["average_score"] is None

    lifetime = report_cli(db, capsys, "customer-lifetime", "--at", "2027-01-01T00:00:00Z")
    assert lifetime["totals"]["historical_value_cents"] == 45000
    assert lifetime["totals"]["balance_cents"] == 45000
    assert lifetime["totals"]["cash_collected_cents"] == 0
    assert lifetime["totals"]["deposit_custody_cents"] == 50000
    assert lifetime["totals"]["top_customer_share_percent"] == 100.0

    ranking = report_cli(db, capsys, "roi-ranking", "--at", "2027-01-01T00:00:00Z")
    assert ranking["totals"]["revenue_cents"] == 45000
    assert ranking["totals"]["replacement_cents"] == 500000
    assert ranking["totals"]["payback_percent"] == 9.0
    assert ranking["totals"]["remaining_to_payback_cents"] == 455000
    assert ranking["totals"]["paid_back_count"] == 0

    # An over-wide cash-flow window is unusable input, exit 2.
    code, document = run_cli_json(db, capsys, "report", "cash-flow", *WIDE_REPORT_WINDOW)
    assert code == 2
    assert document["error"] == "bad_window"
