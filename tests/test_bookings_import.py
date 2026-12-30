"""Bookings import: the day's ordinary file, mistakes and all."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from conftest import run_cli_json, seed_cli
from kitward import bookings
from kitward.bookings_import import import_bookings_csv
from kitward.importing import import_records, parse_import_rows
from kitward.store import Store

HEADER = "customer_code,asset_code,starts_on,ends_on\n"


def _seeded(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> str:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    return db


def test_import_books_good_rows_and_reports_mistakes_by_spreadsheet_row(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _seeded(tmp_path, capsys)
    path = tmp_path / "bookings.csv"
    path.write_text(
        HEADER
        + "CUST-1,DRILL-1,27/12/2026,29/12/2026\n"
        + "\n"
        + "CUST-1,DRILL-1,27/12/2026,29/12/2026\n"
        + "GHOST,DRILL-1,27/12/2026,29/12/2026\n"
        + "CUST-1,GHOST-9,27/12/2026,29/12/2026\n",
        encoding="utf-8",
    )
    code, document = run_cli_json(
        db, capsys, "bookings", "import", "--file", str(path), "--date-format", "%d/%m/%Y"
    )
    assert code == 1
    assert document["booked"] == 1
    assert document["skipped"] == 3
    assert [(error["row"], error["code"]) for error in document["errors"]] == [
        (4, "duplicate_booking"),
        (5, "unknown_customer"),
        (6, "unknown_asset"),
    ]
    # Two days at the seeded 25.00 rate, deposit from the asset.
    assert document["bookings"][0]["quoted_cents"] == 5000
    assert document["bookings"][0]["deposit_cents"] == 10000
    assert document["bookings"][0]["status"] == "confirmed"
    with Store.open(db) as store:
        reservations = bookings.list_reservations(store)
    assert len(reservations) == 1
    assert reservations[0]["status"] == "confirmed"


def test_import_reimport_is_duplicate_and_overlap_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _seeded(tmp_path, capsys)
    path = tmp_path / "bookings.csv"
    path.write_text(HEADER + "CUST-1,DRILL-1,2026-12-27,2026-12-29\n", encoding="utf-8")
    code, document = run_cli_json(db, capsys, "bookings", "import", "--file", str(path))
    assert code == 0
    assert document["booked"] == 1

    code, document = run_cli_json(db, capsys, "bookings", "import", "--file", str(path))
    assert code == 1
    assert document["booked"] == 0
    assert document["errors"][0]["code"] == "duplicate_booking"

    overlap = tmp_path / "overlap.csv"
    overlap.write_text(HEADER + "CUST-1,DRILL-1,2026-12-28,2026-12-30\n", encoding="utf-8")
    code, document = run_cli_json(db, capsys, "bookings", "import", "--file", str(overlap))
    assert code == 1
    assert document["booked"] == 0
    with Store.open(db) as store:
        assert len(bookings.list_reservations(store)) == 1


def test_import_date_format_is_the_users_choice_never_guessed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _seeded(tmp_path, capsys)
    path = tmp_path / "bookings.csv"
    path.write_text(HEADER + "CUST-1,DRILL-1,27/12/2026,29/12/2026\n", encoding="utf-8")
    code, document = run_cli_json(db, capsys, "bookings", "import", "--file", str(path))
    assert code == 1
    assert document["errors"][0]["code"] == "bad_date"
    with Store.open(db) as store:
        assert bookings.list_reservations(store) == []


def test_import_dry_run_writes_nothing_and_semicolons_work(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _seeded(tmp_path, capsys)
    path = tmp_path / "bookings.csv"
    path.write_text(
        "customer_code;asset_code;starts_on;ends_on\nCUST-1;DRILL-1;2026-12-27;2026-12-29\n",
        encoding="utf-8",
    )
    code, document = run_cli_json(
        db, capsys, "bookings", "import", "--file", str(path), "--dry-run"
    )
    assert code == 0
    assert document["booked"] == 1
    assert document["dry_run"] is True
    with Store.open(db) as store:
        assert bookings.list_reservations(store) == []
        audit = store.fetch_all("SELECT id FROM audit_log WHERE entity = 'reservation'")
    assert audit == []


def test_registry_import_spreadsheet_rows_and_dry_run(store: Store, actor: str) -> None:
    # credit_limit is explicit on every row: a missing one is refused
    # by row, never guessed (README.md:293), so the good row must
    # carry it to reach the duplicate/no-code checks below.
    rows = parse_import_rows(
        "code,name,credit_limit\nNEW-1,New Customer,0\n\nNEW-1,Duplicate,0\n,No Code,0\n", "csv"
    )
    assert [number for number, _record in rows] == [2, 4, 5]
    result = import_records(
        store,
        actor,
        "customers",
        [record for _number, record in rows],
        row_numbers=[number for number, _record in rows],
        dry_run=True,
    )
    assert result["imported"] == 1
    assert [error["row"] for error in result["errors"]] == [4, 5]
    assert store.fetch_one("SELECT id FROM customers WHERE code = 'NEW-1'") is None


def test_import_bookings_csv_service_shape(store: Store, actor: str) -> None:
    result: dict[str, Any] = import_bookings_csv(store, actor, HEADER)
    assert result == {
        "booked": 0,
        "skipped": 0,
        "errors": [],
        "bookings": [],
        "dry_run": False,
        "warnings": ["nothing imported: the file has no data rows"],
    }


def test_ends_on_is_return_by_day_not_midnight_deadline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _seeded(tmp_path, capsys)
    path = tmp_path / "bookings.csv"
    path.write_text(HEADER + "CUST-1,DRILL-1,2027-12-27,2027-12-29\n", encoding="utf-8")
    code, document = run_cli_json(db, capsys, "bookings", "import", "--file", str(path))
    assert code == 0
    assert document["bookings"][0]["quoted_cents"] == 5000
    with Store.open(db) as store:
        reservation = bookings.list_reservations(store)[0]
    # Blocked through the whole return day, due at its end.
    assert reservation["ends_at"] == "2027-12-30T00:00:00Z"

    # A next booking starting on the return day still clashes; the
    # day after is free.
    same_day = tmp_path / "same.csv"
    same_day.write_text(HEADER + "CUST-1,DRILL-1,2027-12-29,2027-12-31\n", encoding="utf-8")
    code, document = run_cli_json(db, capsys, "bookings", "import", "--file", str(same_day))
    assert code == 1
    assert document["booked"] == 0
    next_day = tmp_path / "next.csv"
    next_day.write_text(HEADER + "CUST-1,DRILL-1,2027-12-30,2028-01-01\n", encoding="utf-8")
    code, document = run_cli_json(db, capsys, "bookings", "import", "--file", str(next_day))
    assert code == 0
    assert document["booked"] == 1
