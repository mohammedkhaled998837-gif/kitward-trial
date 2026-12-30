"""Natural decimal money columns in registry import.

A clerk's file writes ``credit_limit`` 300.00, not
``credit_limit_cents`` 30000. Both forms import, the same amount
named twice is fine, and two different amounts in one row are a
reported row error rather than a silent pick.
"""

from __future__ import annotations

from kitward.importing import import_records, parse_import_text
from kitward.store import Store
from test_reports_io import seeded

__all__ = ["seeded"]


def _credit_limit(store: Store, code: str) -> int:
    row = store.connection.execute(
        "SELECT credit_limit_cents FROM customers WHERE code = ?", (code,)
    ).fetchone()
    assert row is not None
    return int(row[0])


def test_customer_credit_limit_decimal_alias(seeded: Store, actor: str) -> None:
    records = parse_import_text(
        "code,name,contact,credit_limit\n"
        "NAT-1,Natural One,nat1@example.com,300.00\n"
        "NAT-2,Natural Two,nat2@example.com,1250.5\n",
        "csv",
    )
    result = import_records(seeded, actor, "customers", records)
    assert result["errors"] == []
    assert result["imported"] == 2
    assert _credit_limit(seeded, "NAT-1") == 30000
    assert _credit_limit(seeded, "NAT-2") == 125050


def test_cents_form_still_works_and_agreeing_pair_is_fine(seeded: Store, actor: str) -> None:
    result = import_records(
        seeded,
        actor,
        "customers",
        [
            {"code": "CENTS-1", "name": "Cents", "credit_limit_cents": 30000},
            {
                "code": "BOTH-1",
                "name": "Both",
                "credit_limit_cents": 30000,
                "credit_limit": "300.00",
            },
        ],
    )
    assert result["errors"] == []
    assert result["imported"] == 2
    assert _credit_limit(seeded, "BOTH-1") == 30000


def test_conflicting_amounts_are_a_row_error(seeded: Store, actor: str) -> None:
    result = import_records(
        seeded,
        actor,
        "customers",
        [
            {
                "code": "CLASH-1",
                "name": "Clash",
                "credit_limit_cents": 30000,
                "credit_limit": "250.00",
            },
            {"code": "FINE-1", "name": "Fine", "credit_limit": "10.00"},
        ],
    )
    assert result["imported"] == 1
    assert [(error["row"], error["code"]) for error in result["errors"]] == [
        (1, "conflicting_field")
    ]
    assert _credit_limit(seeded, "FINE-1") == 1000


def test_more_than_two_places_is_a_row_error(seeded: Store, actor: str) -> None:
    result = import_records(
        seeded,
        actor,
        "customers",
        [
            {"code": "FRAC-1", "name": "Fraction", "credit_limit": "300.005"},
            {"code": "FRAC-2", "name": "Fraction", "credit_limit": 300.005},
            {"code": "FINE-2", "name": "Fine", "credit_limit": "0.01"},
        ],
    )
    assert result["imported"] == 1
    assert [(error["row"], error["code"]) for error in result["errors"]] == [
        (1, "bad_money"),
        (2, "bad_money"),
    ]
    assert _credit_limit(seeded, "FINE-2") == 1


def test_asset_money_aliases(seeded: Store, actor: str) -> None:
    result = import_records(
        seeded,
        actor,
        "assets",
        [
            {
                "code": "SAW-7",
                "name": "Circular saw",
                "category_code": "TOOLS",
                "depot_code": "NORTH",
                "daily_rate": "25.00",
                "deposit": "100.00",
                "replacement_value": "450.00",
            },
            {
                "code": "SAW-8",
                "name": "Band saw",
                "category_code": "TOOLS",
                "depot_code": "NORTH",
                "daily_rate_cents": 3000,
                "deposit_cents": 12000,
                "replacement_cents": 60000,
            },
        ],
    )
    assert result["errors"] == []
    assert result["imported"] == 2
    row = seeded.connection.execute(
        "SELECT daily_rate_cents, deposit_cents, replacement_cents FROM assets WHERE code = 'SAW-7'"
    ).fetchone()
    assert tuple(row) == (2500, 10000, 45000)
