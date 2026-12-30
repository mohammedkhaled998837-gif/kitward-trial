"""Trade account applications: submit, approve onto the customer limit,
reject with a reason, and never read a broken database as empty."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import audit_actions, cli_ok, run_cli, run_cli_json, seed_cli
from kitward import customers, trade_accounts
from kitward.errors import ConflictError, EnvironmentError_, NotFoundError, ValidationError
from kitward.store import Store


def _customer(store: Store, actor: str) -> None:
    customers.add_customer(store, actor, "ACME", "Acme Construction")


def test_apply_then_approve_sets_the_customer_credit_limit(store: Store, actor: str) -> None:
    _customer(store, actor)
    applied = trade_accounts.apply_trade_account(
        store, actor, "ACME", 7500, 30, note="two sites", timezone="Africa/Cairo"
    )
    assert applied["status"] == "submitted"
    assert applied["requested_limit_cents"] == 7500
    assert applied["approved_limit_cents"] is None
    assert applied["timezone"] == "Africa/Cairo"
    assert applied["applied_at_local"].endswith("Africa/Cairo")
    # Nothing is granted until approval.
    assert customers.get_customer(store, "ACME")["credit_limit_cents"] == 0

    approved = trade_accounts.approve_trade_account(
        store, actor, "ACME", 7500, 30, timezone="Africa/Cairo"
    )
    assert approved["status"] == "approved"
    assert approved["approved_limit_cents"] == 7500
    assert approved["approved_terms_days"] == 30
    assert approved["decided_by"] == actor
    assert customers.get_customer(store, "ACME")["credit_limit_cents"] == 7500
    customer_id = int(customers.get_customer(store, "ACME")["id"])
    assert audit_actions(store, "customer", customer_id)[-2:] == [
        "customer.trade_apply",
        "customer.trade_approve",
    ]


def test_second_waiting_application_is_refused(store: Store, actor: str) -> None:
    _customer(store, actor)
    trade_accounts.apply_trade_account(store, actor, "ACME", 10000, 14)
    with pytest.raises(ConflictError) as caught:
        trade_accounts.apply_trade_account(store, actor, "ACME", 20000, 14)
    assert caught.value.code == "trade_application_pending"


def test_reject_records_reason_and_leaves_limit_alone(store: Store, actor: str) -> None:
    _customer(store, actor)
    trade_accounts.apply_trade_account(store, actor, "ACME", 10000, 14)
    rejected = trade_accounts.reject_trade_account(store, actor, "ACME", "no trading history yet")
    assert rejected["status"] == "rejected"
    assert rejected["decision_reason"] == "no trading history yet"
    assert customers.get_customer(store, "ACME")["credit_limit_cents"] == 0
    # After a decision the customer may apply again.
    again = trade_accounts.apply_trade_account(store, actor, "ACME", 5000, 7)
    assert again["status"] == "submitted"
    assert [row["status"] for row in trade_accounts.list_trade_accounts(store)] == [
        "submitted",
        "rejected",
    ]
    assert len(trade_accounts.list_trade_accounts(store, status="rejected")) == 1


def test_deciding_without_a_submitted_application_is_not_found(store: Store, actor: str) -> None:
    _customer(store, actor)
    with pytest.raises(NotFoundError):
        trade_accounts.approve_trade_account(store, actor, "ACME", 7500, 30)
    with pytest.raises(NotFoundError) as caught:
        trade_accounts.show_trade_account(store, "ACME")
    assert caught.value.code == "trade_application_not_found"


def test_application_values_are_validated(store: Store, actor: str) -> None:
    _customer(store, actor)
    with pytest.raises(ValidationError):
        trade_accounts.apply_trade_account(store, actor, "ACME", 0, 30)
    with pytest.raises(ValidationError):
        trade_accounts.apply_trade_account(store, actor, "ACME", 7500, 0)
    with pytest.raises(ValidationError):
        trade_accounts.apply_trade_account(store, actor, "ACME", 7500, 30, timezone="Not/AZone")
    trade_accounts.apply_trade_account(store, actor, "ACME", 7500, 30)
    with pytest.raises(ValidationError):
        trade_accounts.reject_trade_account(store, actor, "ACME", "  ")


def test_times_render_in_the_user_timezone(store: Store, actor: str) -> None:
    _customer(store, actor)
    trade_accounts.apply_trade_account(store, actor, "ACME", 7500, 30)
    store.connection.execute(
        "UPDATE trade_account_applications SET applied_at = '2026-12-30T22:30:00Z'"
    )
    shown = trade_accounts.show_trade_account(store, "ACME", timezone="Africa/Cairo")
    assert shown["applied_at"] == "2026-12-30T22:30:00Z"
    assert shown["applied_at_local"] == "2026-12-31 00:30 Africa/Cairo"


def test_unreadable_table_is_an_error_not_an_empty_list(store: Store, actor: str) -> None:
    _customer(store, actor)
    store.connection.execute("DROP TABLE trade_account_applications")
    with pytest.raises(EnvironmentError_) as caught:
        trade_accounts.list_trade_accounts(store)
    assert caught.value.code == "trade_account_read_failed"
    assert caught.value.exit_status == 2


def test_cli_trade_account_flow_shows_75_as_75_00(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    applied = cli_ok(
        db,
        capsys,
        "customer",
        "trade-apply",
        "CUST-1",
        "--requested-limit",
        "75",
        "--terms-days",
        "30",
        "--timezone",
        "Africa/Cairo",
    )
    assert applied["requested_limit_cents"] == 7500
    approved = cli_ok(
        db,
        capsys,
        "customer",
        "trade-approve",
        "CUST-1",
        "--credit-limit",
        "75",
        "--terms-days",
        "30",
        "--timezone",
        "Africa/Cairo",
    )
    assert approved["approved_limit_cents"] == 7500
    customer = cli_ok(db, capsys, "customer", "show", "CUST-1")
    assert customer["credit_limit_cents"] == 7500

    code = run_cli(db, "customer", "trade-show", "CUST-1", "--timezone", "Africa/Cairo")
    assert code == 0
    text = capsys.readouterr().out
    assert "75.00" in text
    assert "Africa/Cairo" in text

    code, document = run_cli_json(
        db,
        capsys,
        "customer",
        "trade-approve",
        "CUST-1",
        "--credit-limit",
        "75",
        "--terms-days",
        "30",
    )
    assert code == 1
    assert document["error"] == "trade_application_not_found"
