"""Reader 2: export --out must not destroy the file it names.

Hand numbers: DRILL-1 is 25.00 a day with a 100.00 deposit and a
450.00 replacement value. Exporting assets over the live database
file used to replace the whole shop with a 302-byte CSV and exit 0;
the next command then refused the file as not a database. Exporting
over any existing file likewise truncated it silently, where backup
and restore beside it refuse unless --overwrite is deliberate.
"""

from __future__ import annotations

from pathlib import Path

from conftest import Capsys, cli_ok, run_cli_json, seed_cli


def test_export_out_refuses_the_live_database_and_existing_files(
    tmp_path: Path, capsys: Capsys
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    before = Path(db).read_bytes()

    code, error = run_cli_json(db, capsys, "export", "assets", "--format", "csv", "--out", db)
    assert code == 2
    assert error["error"] == "bad_destination"
    assert Path(db).read_bytes() == before

    # Even a deliberate --overwrite never replaces the live database
    # or one of its sidecars, as with backup.
    code, error = run_cli_json(
        db,
        capsys,
        "export",
        "assets",
        "--format",
        "csv",
        "--out",
        f"{db}-wal",
        "--overwrite",
    )
    assert code == 2
    assert error["error"] == "bad_destination"
    assert Path(db).read_bytes() == before

    existing = tmp_path / "customers.csv"
    existing.write_text("yesterday's export\n", encoding="utf-8")
    code, error = run_cli_json(
        db, capsys, "export", "customers", "--format", "csv", "--out", str(existing)
    )
    assert code == 2
    assert error["error"] == "destination_exists"
    assert existing.read_text(encoding="utf-8") == "yesterday's export\n"

    # The deliberate form still re-exports over an ordinary file, and
    # the shop is intact afterwards: DRILL-1 at 25.00 a day.
    result = cli_ok(
        db,
        capsys,
        "export",
        "assets",
        "--format",
        "csv",
        "--out",
        str(existing),
        "--overwrite",
    )
    assert result["table"] == "assets"
    assert "DRILL-1" in existing.read_text(encoding="utf-8")
    assets = cli_ok(db, capsys, "asset", "list")
    assert [(asset["code"], asset["daily_rate_cents"]) for asset in assets] == [("DRILL-1", 2500)]


def test_export_out_to_a_missing_folder_refuses_by_name(tmp_path: Path, capsys: Capsys) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    before = Path(db).read_bytes()
    missing = tmp_path / "no" / "x.csv"

    code, error = run_cli_json(
        db, capsys, "export", "customers", "--format", "csv", "--out", str(missing)
    )
    assert code == 2
    assert error["error"] == "bad_destination"
    assert "Traceback" not in str(error)
    assert not missing.exists()
    assert not (tmp_path / "no").exists()
    assert Path(db).read_bytes() == before
