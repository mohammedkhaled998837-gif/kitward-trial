from __future__ import annotations

import json
from pathlib import Path

import pytest

from kitward.asset_reports import asset_history
from kitward.errors import NotFoundError, ValidationError
from kitward.importing import import_records, parse_import_text
from kitward.reports import (
    customer_balances,
    overdue_rentals,
    revenue,
    utilization,
)
from kitward.store import Store
from kitward.transfer_io import (
    EXPORTABLE,
    export_csv,
    export_json,
    export_records,
)

NOW = "2025-12-31T09:00:00Z"


def seed(store: Store) -> None:
    """A small world: two depots, three customers, five assets, three rentals."""
    with store.transaction() as conn:
        conn.executemany(
            "INSERT INTO depots(id, code, name, created_at) VALUES (?, ?, ?, ?)",
            [(1, "NORTH", "North depot", NOW), (2, "SOUTH", "South depot", NOW)],
        )
        conn.executemany(
            "INSERT INTO customers(id, code, name, credit_limit_cents, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (1, "ACME", "Acme Builders", 500000, NOW),
                (2, "BETA", "Beta Events", 100000, NOW),
                (3, "IDLE", "Idle Customer", 0, NOW),
            ],
        )
        conn.execute(
            "INSERT INTO categories(id, code, name, created_at) VALUES (1, 'TOOLS', 'Tools', ?)",
            (NOW,),
        )
        conn.executemany(
            "INSERT INTO assets(id, code, name, category_id, depot_id, daily_rate_cents, "
            "deposit_cents, replacement_cents, created_at) VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?)",
            [
                (1, "DRILL-1", "Rotary drill", 1, 4500, 20000, 90000, NOW),
                (2, "SAW-1", "Circular saw", 2, 3000, 15000, 60000, NOW),
                (3, "LADDER-1", "Extension ladder", 1, 1200, 5000, 25000, NOW),
                (4, "MIXER-1", "Cement mixer", 2, 6000, 30000, 140000, NOW),
                (5, "GEN-1", "Generator", 1, 8000, 40000, 200000, NOW),
            ],
        )
        conn.executemany(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (1, 1, "2026-01-01T00:00:00Z", "2026-01-11T00:00:00Z", "confirmed", NOW),
                (2, 2, "2025-12-30T00:00:00Z", "2026-01-03T00:00:00Z", "fulfilled", NOW),
                (3, 1, "2026-01-02T00:00:00Z", "2026-01-05T00:00:00Z", "draft", NOW),
                (4, 2, "2026-01-02T00:00:00Z", "2026-01-05T00:00:00Z", "cancelled", NOW),
                (5, 2, "2026-01-06T00:00:00Z", "2026-01-09T00:00:00Z", "confirmed", NOW),
            ],
        )
        conn.executemany(
            "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (?, ?, ?, ?)",
            [
                (1, 1, 4500, 20000),
                (1, 2, 3000, 15000),
                (2, 4, 6000, 30000),
                (3, 2, 3000, 15000),
                (4, 3, 1200, 5000),
                (5, 3, 1200, 5000),
            ],
        )
        conn.executemany(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
            "status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (1, 1, "2026-01-01T08:00:00Z", "2026-01-05T00:00:00Z", None, "out", 50000, NOW),
                (
                    2,
                    2,
                    "2025-12-30T08:00:00Z",
                    "2026-01-03T00:00:00Z",
                    "2026-01-04T08:00:00Z",
                    "returned",
                    20000,
                    NOW,
                ),
                (
                    3,
                    5,
                    "2026-01-06T08:00:00Z",
                    "2026-01-07T12:00:00Z",
                    None,
                    "out",
                    10000,
                    NOW,
                ),
            ],
        )
        conn.executemany(
            "INSERT INTO charges(id, rental_id, kind, amount_cents, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (1, 1, "rental", 100001, "2026-01-02T00:00:00Z"),
                (2, 1, "late", 999, "2026-01-03T00:00:00Z"),
                (3, 2, "rental", 30000, "2026-01-02T12:00:00Z"),
                (4, 3, "damage", -101, "2026-01-04T00:00:00Z"),
                (5, 1, "other", 777, "2025-12-31T00:00:00Z"),
                (6, 1, "other", 555, "2026-01-11T00:00:00Z"),
            ],
        )
        conn.executemany(
            "INSERT INTO payments(id, customer_id, rental_id, kind, amount_cents, note, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (1, 1, 1, "payment", 40000, "", "2026-01-02T00:00:00Z"),
                (2, 1, 1, "writeoff", 2332, "", "2026-01-03T00:00:00Z"),
                (3, 1, 1, "refund", 1000, "goodwill", "2026-01-03T01:00:00Z"),
                (4, 1, 1, "deposit", 50000, "", "2026-01-01T08:00:00Z"),
                (5, 1, 1, "refund", 5000, "deposit refund partial", "2026-01-04T00:00:00Z"),
                (6, 2, 2, "payment", 49899, "", "2026-01-04T00:00:00Z"),
                (7, 2, 2, "refund", 20000, "Deposit refund in full", "2026-01-04T01:00:00Z"),
                (8, 2, 2, "deposit", 30000, "", "2025-12-30T08:00:00Z"),
            ],
        )
        conn.execute(
            "INSERT INTO maintenance_orders(id, asset_id, kind, starts_at, ends_at, status, "
            "cost_cents, note, created_at) VALUES (1, 1, 'service', "
            "'2026-01-12T09:00:00Z', '2026-01-12T17:00:00Z', 'scheduled', 7500, "
            "'annual check', ?)",
            (NOW,),
        )
        conn.execute(
            "INSERT INTO inspections(id, asset_id, rental_id, result, damage_cents, note, "
            "created_at) VALUES (1, 1, 1, 'fail', 2500, 'chuck wobble', "
            "'2026-01-06T10:00:00Z')"
        )
        conn.execute(
            "INSERT INTO transfers(id, asset_id, from_depot_id, to_depot_id, starts_at, "
            "ends_at, status, created_at) VALUES (1, 1, 1, 2, '2026-01-13T09:00:00Z', "
            "'2026-01-13T15:00:00Z', 'planned', ?)",
            (NOW,),
        )
        conn.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES ('tester', 'create', 'asset', 1, 'registered DRILL-1', ?)",
            (NOW,),
        )


@pytest.fixture()
def seeded(store: Store) -> Store:
    seed(store)
    return store


def test_utilization_clips_to_window_and_includes_idle_assets(seeded: Store) -> None:
    rows = utilization(seeded, "2026-01-01T00:00:00Z", "2026-01-11T00:00:00Z")
    assert rows == [
        {
            "code": "DRILL-1",
            "name": "Rotary drill",
            "depot_code": "NORTH",
            "booked_seconds": 864000,
            "window_seconds": 864000,
            "utilization_percent": 100.0,
        },
        {
            "code": "GEN-1",
            "name": "Generator",
            "depot_code": "NORTH",
            "booked_seconds": 0,
            "window_seconds": 864000,
            "utilization_percent": 0.0,
        },
        {
            "code": "LADDER-1",
            "name": "Extension ladder",
            "depot_code": "NORTH",
            "booked_seconds": 259200,
            "window_seconds": 864000,
            "utilization_percent": 30.0,
        },
        {
            "code": "MIXER-1",
            "name": "Cement mixer",
            "depot_code": "SOUTH",
            "booked_seconds": 172800,
            "window_seconds": 864000,
            "utilization_percent": 20.0,
        },
        {
            "code": "SAW-1",
            "name": "Circular saw",
            "depot_code": "SOUTH",
            "booked_seconds": 864000,
            "window_seconds": 864000,
            "utilization_percent": 100.0,
        },
    ]


def test_utilization_rejects_bad_windows(seeded: Store) -> None:
    with pytest.raises(ValidationError) as raised:
        utilization(seeded, "2026-01-11T00:00:00Z", "2026-01-01T00:00:00Z")
    assert raised.value.code == "bad_window"
    with pytest.raises(ValidationError) as raised:
        utilization(seeded, "2026-01-01T00:00:00", "2026-01-11T00:00:00Z")
    assert raised.value.code == "bad_time"


def test_revenue_splits_multi_depot_charges_exactly(seeded: Store) -> None:
    report = revenue(seeded, "2026-01-01T00:00:00Z", "2026-01-11T00:00:00Z")
    assert report["total_cents"] == 130899
    assert report["charge_count"] == 4
    assert report["by_kind"] == [
        {"kind": "damage", "total_cents": -101, "charge_count": 1},
        {"kind": "late", "total_cents": 999, "charge_count": 1},
        {"kind": "rental", "total_cents": 130001, "charge_count": 2},
    ]
    # Rental 1 spans NORTH and SOUTH: 100001 splits 50001/50000 and 999
    # splits 500/499, remainder to NORTH. Rental 2 is SOUTH only (+30000),
    # rental 3 is NORTH only (-101).
    assert report["by_depot"] == [
        {"depot_code": "NORTH", "total_cents": 50400},
        {"depot_code": "SOUTH", "total_cents": 80499},
    ]
    assert sum(row["total_cents"] for row in report["by_depot"]) == report["total_cents"]


def test_revenue_empty_window_is_zero(seeded: Store) -> None:
    report = revenue(seeded, "2027-01-01T00:00:00Z", "2027-02-01T00:00:00Z")
    assert report["total_cents"] == 0
    assert report["by_kind"] == []
    assert report["by_depot"] == []


def test_customer_balances_exact(seeded: Store) -> None:
    # Settlements exclude deposit refunds (ACME 5000, BETA 20000) exactly
    # like deposits themselves; only the 1000 goodwill refund subtracts.
    # ACME: 40000 + 2332 - 1000; BETA: 49899 against 29899 of charges.
    assert customer_balances(seeded) == [
        {
            "customer_code": "ACME",
            "name": "Acme Builders",
            "charges_cents": 102332,
            "payments_cents": 41332,
            "balance_cents": 61000,
            "deposit_held_cents": 45000,
        },
        {
            "customer_code": "BETA",
            "name": "Beta Events",
            "charges_cents": 29899,
            "payments_cents": 49899,
            "balance_cents": -20000,
            "deposit_held_cents": 10000,
        },
        {
            "customer_code": "IDLE",
            "name": "Idle Customer",
            "charges_cents": 0,
            "payments_cents": 0,
            "balance_cents": 0,
            "deposit_held_cents": 0,
        },
    ]
    outstanding = customer_balances(seeded, only_outstanding=True)
    assert [row["customer_code"] for row in outstanding] == ["ACME"]


def test_overdue_rentals_whole_days(seeded: Store) -> None:
    rows = overdue_rentals(seeded, "2026-01-08T00:00:00Z")
    assert [(row["rental_id"], row["days_overdue"]) for row in rows] == [(1, 3), (3, 0)]
    assert rows[0]["customer_code"] == "ACME"
    assert rows[0]["asset_codes"] == ["DRILL-1", "SAW-1"]
    assert rows[0]["deposit_held_cents"] == 50000
    assert rows[1]["customer_code"] == "BETA"
    assert rows[1]["asset_codes"] == ["LADDER-1"]
    assert overdue_rentals(seeded, "2026-01-05T00:00:00Z") == []


def test_asset_history_merges_every_source(seeded: Store) -> None:
    events = asset_history(seeded, "DRILL-1")
    assert [(event["at"], event["kind"]) for event in events] == [
        ("2025-12-31T09:00:00Z", "audit"),
        ("2026-01-01T00:00:00Z", "reservation"),
        ("2026-01-01T08:00:00Z", "rental_checkout"),
        ("2026-01-06T10:00:00Z", "inspection"),
        ("2026-01-12T09:00:00Z", "maintenance"),
        ("2026-01-13T09:00:00Z", "transfer"),
    ]
    details = " | ".join(event["detail"] for event in events)
    assert "create by tester: registered DRILL-1" in details
    assert "reservation #1 confirmed for ACME" in details
    assert "deposit held 50000 cents" in details
    assert "inspection #1 fail, damage 2500 cents on rental #1: chuck wobble" in details
    assert "transfer #1 planned from NORTH to SOUTH" in details
    with pytest.raises(NotFoundError) as raised:
        asset_history(seeded, "NOPE-9")
    assert raised.value.code == "asset_not_found"


def test_export_allowlist_and_formats(seeded: Store) -> None:
    assets = export_records(seeded, "assets")
    assert list(assets[0]) == list(EXPORTABLE["assets"])
    assert assets[0]["category_code"] == "TOOLS"
    assert assets[0]["depot_code"] == "NORTH"
    assert "category_id" not in assets[0]
    csv_text = export_csv(seeded, "customers")
    assert csv_text.splitlines()[0] == ",".join(EXPORTABLE["customers"])
    assert "1,ACME,Acme Builders,,500000,0,2025-12-31T09:00:00Z" in csv_text
    assert json.loads(export_json(seeded, "depots")) == export_records(seeded, "depots")
    assert export_csv(seeded, "kits").splitlines() == [",".join(EXPORTABLE["kits"])]
    with pytest.raises(ValidationError) as raised:
        export_records(seeded, "schema_migrations")
    assert raised.value.code == "unknown_table"
    assert "assets" in raised.value.message


def test_export_import_round_trip(seeded: Store, tmp_path: Path, actor: str) -> None:
    with Store.open(tmp_path / "fresh.db") as fresh:
        for table in ("depots", "customers", "categories"):
            result = import_records(
                fresh, actor, table, parse_import_text(export_json(seeded, table), "json")
            )
            assert result == {"imported": len(export_records(seeded, table)), "errors": []}
        result = import_records(
            fresh, actor, "assets", parse_import_text(export_json(seeded, "assets"), "json")
        )
        assert result == {"imported": 5, "errors": []}
        for table in ("depots", "customers", "categories", "assets"):
            assert export_records(fresh, table) == export_records(seeded, table)
        audit = fresh.fetch_all(
            "SELECT action, entity FROM audit_log WHERE action = 'import' ORDER BY id"
        )
        assert len(audit) == 2 + 3 + 1 + 5


def test_csv_round_trip_coerces_cents(seeded: Store, tmp_path: Path, actor: str) -> None:
    records = parse_import_text(export_csv(seeded, "customers"), "csv")
    assert records[0]["credit_limit_cents"] == 500000
    with Store.open(tmp_path / "fresh.db") as fresh:
        assert import_records(fresh, actor, "customers", records)["imported"] == 3
        assert export_records(fresh, "customers") == export_records(seeded, "customers")


def test_import_reports_row_errors_and_commits_good_rows(seeded: Store, actor: str) -> None:
    result = import_records(
        seeded,
        actor,
        "customers",
        [
            {"code": "NEWCO", "name": "New Company", "credit_limit_cents": 1000},
            {"code": "ACME", "name": "Duplicate"},
            {"code": "MYSTERY", "name": "Mystery", "surprise": True},
            {"code": "NEGATIVE", "name": "Negative", "credit_limit_cents": -5},
            {"code": "NONAME", "name": ""},
            # credit_limit is required (README: missing is refused,
            # 0 means no limit); state it so SECOND is a good row.
            {"code": "SECOND", "name": "Second Company", "credit_limit_cents": 0},
        ],
    )
    assert result["imported"] == 2
    assert [(error["row"], error["code"]) for error in result["errors"]] == [
        (2, "duplicate_code"),
        (3, "unknown_field"),
        (4, "bad_money"),
        (5, "missing_field"),
    ]
    codes = [row["code"] for row in export_records(seeded, "customers")]
    assert codes == ["ACME", "BETA", "IDLE", "NEWCO", "SECOND"]


def test_import_asset_reference_and_value_errors(seeded: Store, actor: str) -> None:
    base = {
        "name": "Imported asset",
        "category_code": "TOOLS",
        "depot_code": "NORTH",
        "daily_rate_cents": 1000,
        "deposit_cents": 5000,
        "replacement_cents": 20000,
    }
    result = import_records(
        seeded,
        actor,
        "assets",
        [
            {**base, "code": "IMP-1", "meter_hours": 120, "service_interval_hours": 250},
            {**base, "code": "IMP-2", "category_code": "GHOST"},
            {**base, "code": "IMP-3", "depot_code": "GHOST"},
            {**base, "code": "IMP-4", "status": "floating"},
            {**base, "code": "IMP-1"},
        ],
    )
    assert result["imported"] == 1
    assert [(error["row"], error["code"]) for error in result["errors"]] == [
        (2, "unknown_category"),
        (3, "unknown_depot"),
        (4, "bad_choice"),
        (5, "duplicate_code"),
    ]
    imported = [row for row in export_records(seeded, "assets") if row["code"] == "IMP-1"]
    assert imported[0]["meter_hours"] == 120
    assert imported[0]["service_interval_hours"] == 250


def test_import_rejects_non_importable_table_and_blank_actor(seeded: Store, actor: str) -> None:
    with pytest.raises(ValidationError) as raised:
        import_records(seeded, actor, "charges", [])
    assert raised.value.code == "not_importable"
    assert "assets" in raised.value.message
    with pytest.raises(ValidationError):
        import_records(seeded, "  ", "depots", [])


def test_parse_import_text_errors_and_row_level_csv_numbers(seeded: Store, actor: str) -> None:
    for text, fmt in [
        ("not json", "json"),
        ('{"code": "X"}', "json"),
        ("[1, 2]", "json"),
        ("code,code\nA,B\n", "csv"),
        ("code,name\nONLY,WIDE,EXTRA\n", "csv"),
        ("", "csv"),
        ("[]", "yaml"),
    ]:
        with pytest.raises(ValidationError):
            parse_import_text(text, fmt)
    records = parse_import_text(
        "code,name,category_code,depot_code,daily_rate_cents,deposit_cents,"
        "replacement_cents,meter_hours\n"
        "CSV-1,Good,TOOLS,NORTH,1000,5000,20000,42\n"
        "CSV-2,Bad rate,TOOLS,NORTH,abc,5000,20000,42\n",
        "csv",
    )
    assert records[0]["daily_rate_cents"] == 1000
    assert records[0]["meter_hours"] == 42
    assert records[1]["daily_rate_cents"] == "abc"
    result = import_records(seeded, actor, "assets", records)
    assert result["imported"] == 1
    assert [(error["row"], error["code"]) for error in result["errors"]] == [(2, "bad_money")]


def test_export_csv_neutralises_spreadsheet_formulas(seeded: Store, tmp_path: Path) -> None:
    with seeded.transaction() as conn:
        conn.executemany(
            "INSERT INTO customers(code, name, contact, credit_limit_cents, created_at) "
            "VALUES (?, ?, ?, 0, ?)",
            [
                ("EVIL-1", "=2+5+cmd|' /C calc'!A0", "+2+5", NOW),
                ("EVIL-2", "-2+5", "@SUM(A1:A9)", NOW),
                ("EVIL-3", "\t=2+5", "  =2+5", NOW),
                ("PLAIN", "Ordinary - name", "a=b", NOW),
            ],
        )
    text = export_csv(seeded, "customers")
    assert "'=2+5+cmd" in text
    assert "'+2+5" in text
    assert "'-2+5" in text
    assert "'@SUM(A1:A9)" in text
    assert "'\t=2+5" in text
    assert "'  =2+5" in text
    # Ordinary text that merely contains a formula character is untouched.
    assert "Ordinary - name" in text
    assert ",a=b," in text
    # The escape is reversible on import; only the whitespace the domain
    # would have stripped on the way in is normalised.
    with Store.open(tmp_path / "fresh.db") as fresh:
        records = parse_import_text(text, "csv")
        assert import_records(fresh, "tester", "customers", records)["errors"] == []
        expected = [
            {**row, "name": row["name"].strip(), "contact": row["contact"].strip()}
            for row in export_records(seeded, "customers")
        ]
        assert export_records(fresh, "customers") == expected


def test_export_refuses_blob_and_wrong_typed_cells(seeded: Store) -> None:
    with seeded.transaction() as conn:
        conn.execute(
            "INSERT INTO customers(code, name, contact, credit_limit_cents, created_at) "
            "VALUES (?, ?, ?, 0, ?)",
            ("BLOB-1", b"\x00\xff", "x", NOW),
        )
    for export in (export_records, export_csv, export_json):
        with pytest.raises(ValidationError) as raised:
            export(seeded, "customers")
        assert raised.value.code == "bad_export"
        assert "name" in raised.value.message
    with seeded.transaction() as conn:
        conn.execute(
            "UPDATE customers SET name = 'Fine', credit_limit_cents = 1.5 WHERE code = 'BLOB-1'"
        )
    with pytest.raises(ValidationError) as raised:
        export_json(seeded, "customers")
    assert raised.value.code == "bad_export"
