"""Ordinary-file import faults a clerk can hit on the first day.

Each fault is named in plain words with the fix, never a traceback,
a guessed value, or a silent success.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from cli_drivers import run_cli, run_cli_json


def _import_customers(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    content: str | bytes,
    *,
    filename: str = "customers.csv",
) -> tuple[int, Any]:
    path = tmp_path / filename
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return run_cli_json(str(tmp_path / "kitward.db"), capsys, "import", "customers", str(path))


def _one_row_error(
    code: int,
    document: Any,
    error: str,
    *,
    imported: int = 1,
    row: int = 2,
) -> str:
    assert code == 1
    assert document["imported"] == imported
    assert [(item["row"], item["code"]) for item in document["errors"]] == [(row, error)]
    return str(document["errors"][0]["message"])


def test_windows_1256_customer_file_is_a_named_refusal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\nCUST-9,أحمد,ops@example.com,300.00\n".encode(
            "windows-1256"
        ),
    )
    assert code == 2
    assert document["error"] == "bad_encoding"
    assert "not UTF-8" in document["message"]
    assert "re-save" in document["message"]
    assert "UTF-8" in document["message"]


def test_windows_1256_refusal_prints_only_the_named_error(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("KITWARD_LOG_LEVEL", raising=False)
    monkeypatch.delenv("KITWARD_LOG_FORMAT", raising=False)
    path = tmp_path / "customers.csv"
    path.write_bytes(
        "code,name,contact,credit_limit\nCUST-9,أحمد,ops@example.com,300.00\n".encode(
            "windows-1256"
        )
    )
    code = run_cli(str(tmp_path / "kitward.db"), "import", "customers", str(path))
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert captured.err.startswith("error [bad_encoding]: ")
    assert "not UTF-8" in captured.err
    assert "Traceback" not in captured.err
    assert "ERROR" not in captured.err
    assert "error_captured" not in captured.err
    assert len(captured.err.strip().splitlines()) == 1


def test_windows_1256_bookings_file_is_a_named_refusal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "bookings.csv"
    path.write_bytes(
        "customer_code,asset_code,starts_on,ends_on\nCUST-9,DRILL-1,2027-12-27,2027-12-29\n".encode(
            "windows-1256"
        )
        + "أ".encode("windows-1256")
    )
    code, document = run_cli_json(
        str(tmp_path / "kitward.db"), capsys, "bookings", "import", "--file", str(path)
    )
    assert code == 2
    assert document["error"] == "bad_encoding"
    assert "not UTF-8" in document["message"]
    assert "re-save" in document["message"]


def test_empty_credit_limit_is_refused_not_guessed_as_no_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\n"
        "CUST-10,Blank Limit,,\n"
        "CUST-11,Explicit Zero,,0\n"
        "CUST-12,Good Row,,300.00\n",
    )
    message = _one_row_error(code, document, "missing_field", imported=2)
    assert "credit_limit is empty" in message
    assert "0" in message and "no credit limit" in message


def test_header_only_customer_file_warns_nothing_imported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, document = _import_customers(tmp_path, capsys, "code,name,contact,credit_limit\n")
    assert code == 1
    assert document["imported"] == 0
    assert document["errors"] == []
    assert any("nothing imported" in warning for warning in document["warnings"])


def test_header_only_bookings_file_warns_nothing_imported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "bookings.csv"
    path.write_text("customer_code,asset_code,starts_on,ends_on\n", encoding="utf-8")
    code, document = run_cli_json(
        str(tmp_path / "kitward.db"), capsys, "bookings", "import", "--file", str(path)
    )
    assert code == 1
    assert document["booked"] == 0
    assert document["errors"] == []
    assert any("nothing imported" in warning for warning in document["warnings"])


def test_semicolon_file_decimal_comma_refusal_names_the_cause(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code;name;contact;credit_limit\nCUST-20;Decimal Comma;;300,00\nCUST-21;Good Row;;300.00\n",
    )
    message = _one_row_error(code, document, "bad_money")
    assert "decimal comma" in message
    assert "semicolon" in message
    assert "300.00" in message


def test_semicolon_thousands_dot_decimal_comma_names_the_cause(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code;name;contact;credit_limit\n"
        "CUST-30;Thousands Dot;;1.250,75\n"
        "CUST-31;Good Row;;300.00\n",
    )
    message = _one_row_error(code, document, "bad_money")
    assert "decimal comma" in message
    assert "semicolon" in message
    assert "1250.75" in message


def test_replacement_character_in_name_is_refused_by_row(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\nCUST-40,Ahmed �,,300.00\nCUST-41,Good Row,,300.00\n",
    )
    message = _one_row_error(code, document, "bad_encoding")
    assert "name" in message
    assert "replacement character" in message
    assert "�" in message
    assert "lost" in message
    assert "UTF-8" in message


@pytest.mark.parametrize("separator", [" ", "\u00a0"], ids=["space", "nbsp"])
def test_semicolon_space_thousands_decimal_comma_names_the_cause(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], separator: str
) -> None:
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code;name;contact;credit_limit\n"
        f"CUST-50;Space Thousands;;2{separator}750,50\n"
        "CUST-51;Good Row;;300.00\n",
    )
    message = _one_row_error(code, document, "bad_money")
    assert "decimal comma" in message
    assert "semicolon" in message
    assert "2750.50" in message


def test_double_encoded_arabic_name_is_refused_by_row(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    garbled = "ريم".encode().decode("cp1252")
    assert garbled == "Ø±ÙŠÙ…"
    code, document = _import_customers(
        tmp_path,
        capsys,
        f"code,name,contact,credit_limit\nCUST-60,{garbled},,300.00\nCUST-61,Good Row,,300.00\n",
    )
    message = _one_row_error(code, document, "bad_encoding")
    assert "name" in message
    assert "double-encoded" in message
    assert garbled in message
    assert "ريم" in message
    assert "UTF-8" in message


def test_double_encoded_arabic_with_c1_control_is_refused_by_row(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # فؤاد المهندس saved twice: byte 0x81 has no Windows-1252 letter,
    # so it arrives as the C1 control U+0081 inside the garbled text.
    garbled = "Ù\u0081Ø¤Ø§Ø¯ Ø§Ù„Ù…Ù‡Ù†Ø¯Ø³"
    # المهندس alone, read back as Latin-1 instead, carries U+0084,
    # U+0085, U+0087 and U+0086 — U+0085 even looks like a space.
    garbled_latin1 = "Ø§Ù\u0084Ù\u0085Ù\u0087Ù\u0086Ø¯Ø³"
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\n"
        f"CUST-64,{garbled},,300.00\n"
        f"CUST-65,{garbled_latin1},,300.00\n"
        "CUST-66,فؤاد المهندس,,300.00\n"
        "CUST-67,Øyvind,,300.00\n",
    )
    assert code == 1
    assert document["imported"] == 2
    assert [(error["row"], error["code"]) for error in document["errors"]] == [
        (2, "bad_encoding"),
        (3, "bad_encoding"),
    ]
    first, second = (error["message"] for error in document["errors"])
    assert "name" in first
    assert "double-encoded" in first
    assert "فؤاد" in first
    assert "UTF-8" in first
    assert "double-encoded" in second
    assert "المهندس" in second


def test_good_arabic_name_lands_letter_exact(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import sqlite3

    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\nCUST-62,ريم الحداد,,300.00\nCUST-63,Øyvind,,300.00\n",
    )
    assert code == 0
    assert document["imported"] == 2
    assert document["errors"] == []
    with sqlite3.connect(db) as conn:
        names = dict(conn.execute("SELECT code, name FROM customers"))
    assert names == {"CUST-62": "ريم الحداد", "CUST-63": "Øyvind"}


def test_all_commas_empty_row_is_named_not_silently_skipped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\n"
        "CUST-70,Good Row,,300.00\n"
        ",,,\n"
        "CUST-71,Also Good,,300.00\n",
    )
    message = _one_row_error(code, document, "empty_row", imported=2, row=3)
    assert "empty" in message


def test_all_commas_row_alone_is_the_same_named_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, document = _import_customers(tmp_path, capsys, "code,name,contact,credit_limit\n,,,\n")
    message = _one_row_error(code, document, "empty_row", imported=0)
    assert "empty" in message


def test_all_commas_bookings_row_is_named_not_silently_skipped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "bookings.csv"
    path.write_text("customer_code,asset_code,starts_on,ends_on\n,,,\n", encoding="utf-8")
    code, document = run_cli_json(
        str(tmp_path / "kitward.db"), capsys, "bookings", "import", "--file", str(path)
    )
    assert code == 1
    assert document["booked"] == 0
    assert [(error["row"], error["code"]) for error in document["errors"]] == [(2, "empty_row")]
    assert "empty" in document["errors"][0]["message"]


@pytest.mark.parametrize(
    "separator",
    ["\u2009", "'", "\u2019"],
    ids=["thin-space", "apostrophe", "right-single-quote"],
)
def test_thin_space_and_apostrophe_thousands_decimal_comma_names_the_cause(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], separator: str
) -> None:
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code;name;contact;credit_limit\n"
        f"CUST-80;Grouped Thousands;;3{separator}125,25\n"
        "CUST-81;Good Row;;300.00\n",
    )
    message = _one_row_error(code, document, "bad_money")
    assert "decimal comma" in message
    assert "3125.25" in message


@pytest.mark.parametrize(
    "separator",
    ["\u2007", "\u200a", "_"],
    ids=["figure-space", "hair-space", "underscore"],
)
def test_figure_hair_space_and_underscore_thousands_decimal_comma_names_the_cause(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], separator: str
) -> None:
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code;name;contact;credit_limit\n"
        f"CUST-82;Grouped Thousands;;4{separator}500,75\n"
        "CUST-83;Good Row;;300.00\n",
    )
    message = _one_row_error(code, document, "bad_money")
    assert "decimal comma" in message
    assert "4500.75" in message


def test_json_null_credit_limit_is_refused_not_guessed_as_no_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        '[{"code": "CUST-90", "name": "Null Limit", "credit_limit": null},'
        ' {"code": "CUST-91", "name": "Null Cents", "credit_limit_cents": null},'
        ' {"code": "CUST-92", "name": "Explicit Zero", "credit_limit": 0},'
        ' {"code": "CUST-93", "name": "Good Row", "credit_limit": 300.00}]',
        filename="customers.json",
    )
    assert code == 1
    assert document["imported"] == 2
    assert [(error["row"], error["code"]) for error in document["errors"]] == [
        (1, "bad_money"),
        (2, "bad_money"),
    ]
    first, second = (error["message"] for error in document["errors"])
    assert "credit_limit" in first and "null" in first
    assert "0" in first and "no credit limit" in first
    assert "credit_limit_cents" in second and "null" in second
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    # Hand total: explicit 0 plus 300.00; the null rows never landed.
    assert landed == {"CUST-92": 0, "CUST-93": 30000}
    assert sum(landed.values()) == 30000


@pytest.mark.parametrize(
    "encoding", ["utf-16-le", "utf-16-be", "utf-16"], ids=["le-no-bom", "be-no-bom", "with-bom"]
)
def test_utf16_customer_file_is_named_not_letter_soup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], encoding: str
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\nCUST-95,نادية لطفي,,300.00\n".encode(encoding),
    )
    assert code == 2
    assert document["error"] == "bad_encoding"
    assert "UTF-16" in document["message"]
    assert "re-save" in document["message"]
    assert "UTF-8" in document["message"]
    import sqlite3

    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0


@pytest.mark.parametrize(
    "separator",
    ["\u205f", "\u2006", "\u2003"],
    ids=["medium-math-space", "six-per-em-space", "em-space"],
)
def test_unicode_space_thousands_decimal_comma_names_the_cause(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], separator: str
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code;name;contact;credit_limit\n"
        f"CUST-96;Grouped Thousands;;5{separator}600,85\n"
        "CUST-97;Good Row;;5600.85\n",
    )
    message = _one_row_error(code, document, "bad_money")
    assert "decimal comma" in message
    assert "5600.85" in message
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    assert landed == {"CUST-97": 560085}


@pytest.mark.parametrize(
    "encoding",
    ["utf-32-le", "utf-32-be", "utf-32"],
    ids=["le-no-bom", "be-no-bom", "le-with-bom"],
)
def test_utf32_customer_file_is_named_utf32_not_utf16_or_letter_soup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], encoding: str
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\nCUST-98,نادية لطفي,,300.00\n".encode(encoding),
    )
    assert code == 2
    assert document["error"] == "bad_encoding"
    assert "UTF-32" in document["message"]
    assert "UTF-16" not in document["message"]
    assert "re-save" in document["message"]
    assert "UTF-8" in document["message"]
    import sqlite3

    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0


def test_utf32be_with_bom_customer_file_is_named_utf32(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, document = _import_customers(
        tmp_path,
        capsys,
        b"\x00\x00\xfe\xff"
        + "code,name,contact,credit_limit\nCUST-99,نادية لطفي,,300.00\n".encode("utf-32-be"),
    )
    assert code == 2
    assert document["error"] == "bad_encoding"
    assert "UTF-32" in document["message"]
    assert "UTF-16" not in document["message"]


def test_customer_code_differing_only_by_case_is_a_named_duplicate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "customers.csv"
    path.write_text(
        "code,name,contact,credit_limit\n"
        "DP7-1,First Customer,,300.00\n"
        "dp7-1,Same Customer Again,,300.00\n"
        "DP7-2,Good Row,,100.00\n",
        encoding="utf-8",
    )
    db = tmp_path / "kitward.db"
    code, document = run_cli_json(str(db), capsys, "import", "customers", str(path))
    assert code == 1
    assert document["imported"] == 2
    assert [(error["row"], error["code"]) for error in document["errors"]] == [
        (3, "duplicate_code")
    ]
    message = document["errors"][0]["message"]
    assert "dp7-1" in message and "DP7-1" in message
    # Against the database too, not only within one file.
    again = tmp_path / "again.csv"
    again.write_text(
        "code,name,contact,credit_limit\nDp7-1,Third Spelling,,300.00\n",
        encoding="utf-8",
    )
    code, document = run_cli_json(str(db), capsys, "import", "customers", str(again))
    assert code == 1
    assert document["imported"] == 0
    assert [(error["row"], error["code"]) for error in document["errors"]] == [
        (2, "duplicate_code")
    ]
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    # Hand total: the first spelling and the good row only.
    assert landed == {"DP7-1": 30000, "DP7-2": 10000}
    assert sum(landed.values()) == 40000


def test_asset_serial_reused_on_another_asset_is_a_named_duplicate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    for args in (
        ("depot", "add", "--code", "MAIN", "--name", "Main depot"),
        ("category", "add", "--code", "TOOLS", "--name", "Power tools"),
    ):
        code, _document = run_cli_json(db, capsys, *args)
        assert code == 0, args
    path = tmp_path / "assets.csv"
    path.write_text(
        "code,name,category_code,depot_code,serial,daily_rate_cents,"
        "deposit_cents,replacement_cents\n"
        "DRILL-1,Drill,TOOLS,MAIN,SN7-001,2500,10000,45000\n"
        "DRILL-2,Same Drill Again,TOOLS,MAIN,SN7-001,2500,10000,45000\n"
        "DRILL-3,Lowercase Serial,TOOLS,MAIN,sn7-001,2500,10000,45000\n"
        "SAW-1,Saw Without Serial,TOOLS,MAIN,,1500,5000,20000\n"
        "SAW-2,Another Without Serial,TOOLS,MAIN,,1500,5000,20000\n",
        encoding="utf-8",
    )
    code, document = run_cli_json(db, capsys, "import", "assets", str(path))
    assert code == 1
    assert document["imported"] == 3
    assert [(error["row"], error["code"]) for error in document["errors"]] == [
        (3, "duplicate_serial"),
        (4, "duplicate_serial"),
    ]
    first, second = (error["message"] for error in document["errors"])
    assert "SN7-001" in first and "DRILL-1" in first
    assert "sn7-001" in second and "DRILL-1" in second
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, serial FROM assets"))
    # Hand total: one drill carrying the serial, both serial-less saws.
    assert landed == {"DRILL-1": "SN7-001", "SAW-1": "", "SAW-2": ""}


def test_json_absent_credit_limit_is_refused_not_guessed_as_no_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        '[{"code": "CUST-94", "name": "Absent Limit"},'
        ' {"code": "CUST-95", "name": "Explicit Zero", "credit_limit": 0},'
        ' {"code": "CUST-96", "name": "Good Row", "credit_limit": 300.00}]',
        filename="customers.json",
    )
    message = _one_row_error(code, document, "missing_field", imported=2, row=1)
    assert "credit_limit" in message
    assert "0" in message and "no credit limit" in message
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    # Hand total: explicit 0 plus 300.00; the absent row never landed.
    assert landed == {"CUST-95": 0, "CUST-96": 30000}
    assert sum(landed.values()) == 30000


def test_csv_without_a_credit_column_is_refused_by_row_not_guessed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, document = _import_customers(
        tmp_path, capsys, "code,name,contact\nCUST-97,No Credit Column,\n"
    )
    message = _one_row_error(code, document, "missing_field", imported=0)
    assert "credit_limit" in message


@pytest.mark.parametrize(
    "separator",
    ["\u1680", "\u3000", "\t"],
    ids=["ogham-space", "ideographic-space", "tab"],
)
def test_ogham_ideographic_and_tab_thousands_decimal_comma_names_the_cause(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], separator: str
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code;name;contact;credit_limit\n"
        f"CUST-98;Grouped Thousands;;5{separator}600,85\n"
        "CUST-99;Good Row;;5600.85\n",
    )
    message = _one_row_error(code, document, "bad_money")
    assert "decimal comma" in message
    assert "5600.85" in message
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    assert landed == {"CUST-99": 560085}


@pytest.mark.parametrize(
    ("amount", "named"),
    [
        ("5600\u066b85", "Arabic decimal separator"),
        ("\u0665\u066c\u0666\u0660\u0660\u066b\u0668\u0665", "Arabic decimal separator"),
        ("\u0665\u0666\u0660\u0660.\u0668\u0665", "Eastern Arabic digits"),
        ("\u06f5\u06f6\u06f0\u06f0\u066b\u06f8\u06f5", "Eastern Arabic digits"),
        ("5,600.85", "thousands comma"),
    ],
    ids=[
        "arabic-decimal-separator",
        "arabic-thousands-and-decimal",
        "arabic-indic-digits",
        "extended-arabic-indic-digits",
        "us-thousands-comma",
    ],
)
def test_arabic_and_us_money_formats_are_named_with_the_correction(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], amount: str, named: str
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code;name;contact;credit_limit\n"
        f"CUST-98;Foreign Format;;{amount}\n"
        "CUST-99;Good Row;;5600.85\n",
    )
    message = _one_row_error(code, document, "bad_money")
    assert named in message
    assert "5600.85" in message
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    # Hand total: only the good row, at the corrected amount.
    assert landed == {"CUST-99": 560085}


def test_json_lone_surrogate_name_is_refused_by_row_not_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        b'[{"code": "CUST-80", "name": "Good Row", "credit_limit": "300.00"},'
        b' {"code": "CUST-81", "name": "Bad \\ud83d Name", "credit_limit": "10.00"},'
        b' {"code": "CUST-82", "name": "Smile \\ud83d\\ude00 Co",'
        b' "credit_limit": "20.00"}]',
        filename="customers.json",
    )
    message = _one_row_error(code, document, "bad_encoding", imported=2)
    assert "name" in message
    assert "surrogate" in message
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    # Hand total: the good row and the whole-emoji row land, 300.00 + 20.00;
    # the lone-surrogate row lands nothing.
    assert landed == {"CUST-80": 30000, "CUST-82": 2000}


@pytest.mark.parametrize(
    ("amount", "named"),
    [
        ("6\u200b000,85", "zero-width space"),
        ("6\u2060000,85", "word joiner"),
        ("6\u066c000,85", "Arabic thousands separator"),
        ("6\u066c000.85", "Arabic thousands separator"),
        ("\uff16\uff10\uff10\uff10.\uff18\uff15", "fullwidth digits"),
        ("\uff16\uff10\uff10\uff10,\uff18\uff15", "fullwidth digits"),
    ],
    ids=[
        "zero-width-space-thousands",
        "word-joiner-thousands",
        "arabic-thousands-separator-decimal-comma",
        "arabic-thousands-separator-decimal-point",
        "fullwidth-digits-decimal-point",
        "fullwidth-digits-decimal-comma",
    ],
)
def test_invisible_and_fullwidth_money_formats_are_named_with_the_correction(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], amount: str, named: str
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code;name;contact;credit_limit\n"
        f"CUST-98;Foreign Format;;{amount}\n"
        "CUST-99;Good Row;;6000.85\n",
    )
    message = _one_row_error(code, document, "bad_money")
    assert named in message
    assert "6000.85" in message
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    # Hand total: only the good row, at the corrected amount.
    assert landed == {"CUST-99": 600085}


@pytest.mark.parametrize(
    ("separator", "named"),
    [("\t", "tab-delimited"), ("|", "pipe-delimited")],
    ids=["tab-delimited", "pipe-delimited"],
)
def test_tab_and_pipe_files_name_the_unsupported_delimiter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], separator: str, named: str
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        separator.join(["code", "name", "contact", "credit_limit"])
        + "\n"
        + separator.join(["CUST-70", "Nile Co", "", "300.00"])
        + "\n",
    )
    assert code == 2
    assert document["error"] == "unsupported_delimiter"
    assert named in document["message"]
    assert "comma" in document["message"]
    assert "re-save" in document["message"]
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    assert landed == {}


def test_pipe_inside_a_quoted_comma_name_still_lands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path, capsys, 'code,name,contact,credit_limit\nCUST-71,"Nile | Co",,300.00\n'
    )
    assert code == 0
    assert document["imported"] == 1
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    assert landed == {"CUST-71": 30000}


def test_cp1256_double_encoded_arabic_and_bidi_controls_are_refused_by_row(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # سارة الخولي saved as UTF-8, read back as Windows-1256 and saved
    # again: each Arabic letter arrives as a ط/ظ pair such as ط³.
    garbled = "سارة الخولي".encode().decode("cp1256")
    assert garbled == "ط³ط§ط±ط© ط§ظ„ط®ظˆظ„ظٹ"
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\n"
        f"CUST-72,{garbled},,300.00\n"
        "CUST-73,سارة الخولي,,300.00\n"
        "CUST-74,Ahmed\u202e,,300.00\n"
        "CUST-75," + "عبد" + "\u200c" + "الله,,100.00\n",
    )
    assert code == 1
    assert document["imported"] == 2
    assert [(error["row"], error["code"]) for error in document["errors"]] == [
        (2, "bad_encoding"),
        (4, "bad_encoding"),
    ]
    first, second = (error["message"] for error in document["errors"])
    assert "name" in first
    assert "double-encoded" in first
    assert garbled.split()[0] in first
    assert "سارة" in first
    assert "UTF-8" in first
    assert "name" in second
    assert "U+202E" in second
    assert "bidirectional" in second
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, name FROM customers"))
        totals = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    # Hand total: the clean Arabic name and the ZWNJ name land exact,
    # 300.00 + 100.00; the garbled and bidi rows land nothing.
    assert landed == {"CUST-73": "سارة الخولي", "CUST-75": "عبد" + "\u200c" + "الله"}
    assert totals == {"CUST-73": 30000, "CUST-75": 10000}
    assert sum(totals.values()) == 40000


def test_invisible_character_in_serial_is_refused_named_not_a_second_asset(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    for args in (
        ("depot", "add", "--code", "MAIN9", "--name", "Main depot"),
        ("category", "add", "--code", "LIFTS", "--name", "Lifts"),
    ):
        code, _document = run_cli_json(db, capsys, *args)
        assert code == 0, args
    path = tmp_path / "assets.csv"
    path.write_text(
        "code,name,category_code,depot_code,serial,daily_rate_cents,"
        "deposit_cents,replacement_cents\n"
        "LIFT-9,Lift,LIFTS,MAIN9,SN9-001,2500,10000,45000\n"
        "LIFT-9C,Same Lift Again,LIFTS,MAIN9,SN9-\u200b001,2500,10000,45000\n"
        "LIFT-9D,Word Joiner Serial,LIFTS,MAIN9,SN9-\u2060002,2500,10000,45000\n"
        "LIFT-10,Good Lift,LIFTS,MAIN9,SN9-003,2500,10000,45000\n",
        encoding="utf-8",
    )
    code, document = run_cli_json(db, capsys, "import", "assets", str(path))
    assert code == 1
    assert document["imported"] == 2
    assert [(error["row"], error["code"]) for error in document["errors"]] == [
        (3, "bad_serial"),
        (4, "bad_serial"),
    ]
    first, second = (error["message"] for error in document["errors"])
    assert "serial" in first and "zero-width space" in first and "SN9-001" in first
    assert "serial" in second and "word joiner" in second and "SN9-002" in second
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, serial FROM assets"))
    # Hand total: the first lift and the good lift only; the invisible
    # spellings of a serial never became second assets.
    assert landed == {"LIFT-9": "SN9-001", "LIFT-10": "SN9-003"}
    # A serial stored with an invisible character before this refusal
    # existed still collides with its clean spelling on the next import.
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE assets SET serial = ? WHERE code = 'LIFT-9'", ("SN9-\u200b001",))
    again = tmp_path / "again.csv"
    again.write_text(
        "code,name,category_code,depot_code,serial,daily_rate_cents,"
        "deposit_cents,replacement_cents\n"
        "LIFT-11,Clean Spelling,LIFTS,MAIN9,SN9-001,2500,10000,45000\n",
        encoding="utf-8",
    )
    code, document = run_cli_json(db, capsys, "import", "assets", str(again))
    assert code == 1
    assert document["imported"] == 0
    assert [(error["row"], error["code"]) for error in document["errors"]] == [
        (2, "duplicate_serial")
    ]
    assert "LIFT-9" in document["errors"][0]["message"]


def test_invisible_character_in_customer_code_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\n"
        "DP9-\u200b1,Invisible Code,,300.00\n"
        "DP9-1,Good Row,,300.00\n",
    )
    message = _one_row_error(code, document, "bad_code")
    assert "code" in message and "zero-width space" in message and "DP9-1" in message
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    assert landed == {"DP9-1": 30000}


@pytest.mark.parametrize(
    "separator",
    ["_", "'", "\u202f", "\u200a", "\u2009"],
    ids=["underscore", "swiss-apostrophe", "narrow-nbsp", "hair-space", "thin-space"],
)
def test_thousands_separator_correction_keeps_the_decimal_point(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], separator: str
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\n"
        f"CUST-76,Grouped Thousands,,6{separator}000.85\n"
        "CUST-77,Good Row,,6000.85\n",
    )
    message = _one_row_error(code, document, "bad_money")
    assert "thousands separator" in message
    # The corrected example keeps the decimal point: following it
    # writes 6000.85, never the hundredfold 600085.
    assert "(6000.85)" in message
    assert "(600085)" not in message
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    assert landed == {"CUST-77": 600085}


def test_decimal_comma_with_thousands_separator_names_both(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code;name;contact;credit_limit\n"
        "CUST-78;Grouped Decimal Comma;;6\u202f000,85\n"
        "CUST-79;Good Row;;6000.85\n",
    )
    message = _one_row_error(code, document, "bad_money")
    assert "decimal comma" in message
    assert "thousands separator" in message
    assert "(6000.85)" in message
    assert "(600085)" not in message
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    assert landed == {"CUST-79": 600085}


@pytest.mark.parametrize(
    ("separator", "named"),
    [("^", "caret-delimited"), ("~", "tilde-delimited"), (":", "colon-delimited")],
    ids=["caret-delimited", "tilde-delimited", "colon-delimited"],
)
def test_caret_tilde_and_colon_files_name_the_unsupported_delimiter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], separator: str, named: str
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        separator.join(["code", "name", "contact", "credit_limit"])
        + "\n"
        + separator.join(["CUST-84", "Nile Co", "", "300.00"])
        + "\n",
    )
    assert code == 2
    assert document["error"] == "unsupported_delimiter"
    assert named in document["message"]
    assert "comma" in document["message"]
    assert "re-save" in document["message"]
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    assert landed == {}


def test_colon_inside_a_quoted_comma_name_still_lands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        'code,name,contact,credit_limit\nCUST-85,"Nile: Co ^ Sons ~ Ltd",,300.00\n',
    )
    assert code == 0
    assert document["imported"] == 1
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, name FROM customers"))
    assert landed == {"CUST-85": "Nile: Co ^ Sons ~ Ltd"}


@pytest.mark.parametrize(
    ("lookalike", "named"),
    [
        ("\u00a0", "non-breaking space"),
        ("\u2009", "thin space"),
        ("\u202f", "narrow non-breaking space"),
    ],
    ids=["nbsp", "thin-space", "narrow-nbsp"],
)
def test_lookalike_space_in_serial_is_refused_named_not_a_second_asset(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    lookalike: str,
    named: str,
) -> None:
    db = str(tmp_path / "kitward.db")
    for args in (
        ("depot", "add", "--code", "MAIN10", "--name", "Main depot"),
        ("category", "add", "--code", "LIFTS", "--name", "Lifts"),
    ):
        code, _document = run_cli_json(db, capsys, *args)
        assert code == 0, args
    path = tmp_path / "assets.csv"
    path.write_text(
        "code,name,category_code,depot_code,serial,daily_rate_cents,"
        "deposit_cents,replacement_cents\n"
        "LIFT-20,Lift,LIFTS,MAIN10,SN10-001,2500,10000,45000\n"
        f"LIFT-20C,Same Lift Again,LIFTS,MAIN10,SN10-{lookalike}001,2500,10000,45000\n"
        "LIFT-21,Spaced Serial Lift,LIFTS,MAIN10,SN10 002,2500,10000,45000\n",
        encoding="utf-8",
    )
    code, document = run_cli_json(db, capsys, "import", "assets", str(path))
    assert code == 1
    assert document["imported"] == 2
    assert [(error["row"], error["code"]) for error in document["errors"]] == [(3, "bad_serial")]
    message = document["errors"][0]["message"]
    assert "serial" in message and named in message and "SN10-001" in message
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, serial FROM assets"))
    # Hand total: the first lift and the ordinary-space serial only;
    # the look-alike spelling never became a second asset.
    assert landed == {"LIFT-20": "SN10-001", "LIFT-21": "SN10 002"}


def test_lookalike_space_in_customer_code_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\n"
        "DP10-\u00a01,Lookalike Code,,300.00\n"
        "DP10-1,Good Row,,300.00\n",
    )
    message = _one_row_error(code, document, "bad_code")
    assert "code" in message and "non-breaking space" in message and "DP10-1" in message
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    assert landed == {"DP10-1": 30000}


def test_invisible_only_name_is_refused_as_missing_not_an_invisible_customer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\n"
        "CUST-86,\u200b\u200b,,300.00\n"
        "CUST-87, \u2060 ,,100.00\n"
        "CUST-88,Nile Co,,200.00\n",
    )
    assert code == 1
    assert document["imported"] == 1
    assert [(error["row"], error["code"]) for error in document["errors"]] == [
        (2, "blank"),
        (3, "blank"),
    ]
    first, second = (error["message"] for error in document["errors"])
    assert "name" in first and "zero-width space" in first
    assert "name" in second and "word joiner" in second
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, name FROM customers"))
        totals = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    # Hand total: only the named customer lands, at 200.00.
    assert landed == {"CUST-88": "Nile Co"}
    assert totals == {"CUST-88": 20000}
    assert sum(totals.values()) == 20000


@pytest.mark.parametrize(
    ("separator", "named"),
    [
        ("/", "slash-delimited"),
        ("\\", "backslash-delimited"),
        ("=", "equals-delimited"),
        ("*", "asterisk-delimited"),
        ("#", "hash-delimited"),
    ],
    ids=["slash", "backslash", "equals", "asterisk", "hash"],
)
def test_slash_backslash_equals_asterisk_hash_files_name_the_delimiter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], separator: str, named: str
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        separator.join(["code", "name", "contact", "credit_limit"])
        + "\n"
        + separator.join(["CUST-89", "Nile Co", "", "300.00"])
        + "\n",
    )
    assert code == 2
    assert document["error"] == "unsupported_delimiter"
    assert named in document["message"]
    assert "comma" in document["message"]
    assert "re-save" in document["message"]
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    assert landed == {}


def test_slash_and_hash_inside_a_quoted_comma_name_still_land(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        'code,name,contact,credit_limit\nCUST-90,"Nile / Co #2 = Sons * Ltd",,300.00\n',
    )
    assert code == 0
    assert document["imported"] == 1
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, name FROM customers"))
    assert landed == {"CUST-90": "Nile / Co #2 = Sons * Ltd"}


def test_homoglyph_and_repeated_space_serials_are_refused_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    for args in (
        ("depot", "add", "--code", "MAIN11", "--name", "Main depot"),
        ("category", "add", "--code", "LIFTS", "--name", "Lifts"),
    ):
        code, _document = run_cli_json(db, capsys, *args)
        assert code == 0, args
    path = tmp_path / "assets.csv"
    path.write_text(
        "code,name,category_code,depot_code,serial,daily_rate_cents,"
        "deposit_cents,replacement_cents\n"
        "LIFT-30,Lift,LIFTS,MAIN11,SN11-001,2500,10000,45000\n"
        # Cyrillic capital O (U+041E) where the plate reads 0: the
        # same plate spelled with a look-alike letter.
        "LIFT-30C,Same Lift Again,LIFTS,MAIN11,SN11-0\u041e1,2500,10000,45000\n"
        "LIFT-31,Spaced Serial Lift,LIFTS,MAIN11,SN11 002,2500,10000,45000\n"
        "LIFT-31C,Double Spaced Again,LIFTS,MAIN11,SN11  002,2500,10000,45000\n",
        encoding="utf-8",
    )
    code, document = run_cli_json(db, capsys, "import", "assets", str(path))
    assert code == 1
    assert document["imported"] == 2
    assert [(error["row"], error["code"]) for error in document["errors"]] == [
        (3, "bad_serial"),
        (5, "bad_serial"),
    ]
    first, second = (error["message"] for error in document["errors"])
    assert "serial" in first and "Cyrillic" in first and "U+041E" in first
    assert "SN11-001" in first
    assert "serial" in second and "repeated spaces" in second
    assert "SN11 002" in second
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, serial FROM assets"))
    # Hand total: the first lift and the single-space serial only;
    # neither look-alike spelling became a second asset.
    assert landed == {"LIFT-30": "SN11-001", "LIFT-31": "SN11 002"}


def test_homoglyph_and_repeated_space_codes_are_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\n"
        # Greek capital omicron (U+039F) where the code reads O.
        "DP\u039f-1,Greek Code,,300.00\n"
        "DP  1,Double Spaced Code,,300.00\n"
        "DPO-1,Good Row,,300.00\n",
    )
    assert code == 1
    assert document["imported"] == 1
    assert [(error["row"], error["code"]) for error in document["errors"]] == [
        (2, "bad_code"),
        (3, "bad_code"),
    ]
    first, second = (error["message"] for error in document["errors"])
    assert "code" in first and "Greek" in first and "U+039F" in first
    assert "DPO-1" in first
    assert "code" in second and "repeated spaces" in second
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    assert landed == {"DPO-1": 30000}


def test_mark_only_and_tatweel_only_names_are_refused_as_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\n"
        # Two Arabic vowel marks with no letter under them.
        "CUST-91,\u064b\u064c,,300.00\n"
        # Three tatweel elongation strokes and nothing else.
        "CUST-92,\u0640\u0640\u0640,,100.00\n"
        "CUST-93,سَلْمَى حسن,,200.00\n"
        "CUST-94,3M Co,,50.00\n",
    )
    assert code == 1
    assert document["imported"] == 2
    assert [(error["row"], error["code"]) for error in document["errors"]] == [
        (2, "blank"),
        (3, "blank"),
    ]
    first, second = (error["message"] for error in document["errors"])
    assert "name" in first and "no letter or digit" in first
    assert "fathatan" in first.lower() or "combining" in first.lower()
    assert "name" in second and "no letter or digit" in second
    assert "tatweel" in second.lower()
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, name FROM customers"))
        totals = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    # Hand total: the vocalised Arabic name and the digit name land,
    # 200.00 + 50.00; the mark-only rows land nothing.
    assert landed == {"CUST-93": "سَلْمَى حسن", "CUST-94": "3M Co"}
    assert totals == {"CUST-93": 20000, "CUST-94": 5000}
    assert sum(totals.values()) == 25000


@pytest.mark.parametrize(
    ("separator", "named"),
    [
        ("@", "at-sign-delimited"),
        ("%", "percent-delimited"),
        ("+", "plus-delimited"),
        ("?", "question-mark-delimited"),
        ("$", "dollar-delimited"),
        ("&", "ampersand-delimited"),
    ],
    ids=["at-sign", "percent", "plus", "question-mark", "dollar", "ampersand"],
)
def test_at_percent_plus_question_dollar_ampersand_files_name_the_delimiter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], separator: str, named: str
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        separator.join(["code", "name", "contact", "credit_limit"])
        + "\n"
        + separator.join(["CUST-95", "Nile Co", "", "300.00"])
        + "\n",
    )
    assert code == 2
    assert document["error"] == "unsupported_delimiter"
    assert named in document["message"]
    assert "comma" in document["message"]
    assert "re-save" in document["message"]
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    assert landed == {}


def test_at_dollar_and_ampersand_inside_a_quoted_comma_name_still_land(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        'code,name,contact,credit_limit\nCUST-96,"Nile @ Co $ Sons & Ltd + Co?",,300.00\n',
    )
    assert code == 0
    assert document["imported"] == 1
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, name FROM customers"))
    assert landed == {"CUST-96": "Nile @ Co $ Sons & Ltd + Co?"}


@pytest.mark.parametrize(
    ("serial", "named"),
    [
        ("SN12-\U0001d7ce\U0001d7ce\U0001d7cf", "mathematical bold digit zero"),
        ("\U0001d412\U0001d40d12-001", "mathematical bold capital s"),
        ("SN12-\u055501", "Armenian"),
        ("SN12-\u13be01", "Cherokee"),
        ("SN12\u2010001", "hyphen (U+2010)"),
        ("SN12\u2212001", "minus sign (U+2212)"),
        ("SN12\u2013001", "en dash (U+2013)"),
        ("SN12-\u09e6\u09e6\u09e7", "bengali digit"),
        ("SN12-\u24ea\u24ea\u2460", "circled digit zero"),
        ("SN12\t001", "tab"),
    ],
    ids=[
        "math-digits",
        "math-letters",
        "armenian-o",
        "cherokee-o",
        "hyphen",
        "minus",
        "en-dash",
        "bengali-digits",
        "circled-digits",
        "tab",
    ],
)
def test_wider_lookalike_serial_is_refused_named_not_a_second_asset(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    serial: str,
    named: str,
) -> None:
    db = str(tmp_path / "kitward.db")
    for args in (
        ("depot", "add", "--code", "MAIN12", "--name", "Main depot"),
        ("category", "add", "--code", "LIFTS", "--name", "Lifts"),
    ):
        code, _document = run_cli_json(db, capsys, *args)
        assert code == 0, args
    path = tmp_path / "assets.csv"
    path.write_text(
        "code,name,category_code,depot_code,serial,daily_rate_cents,"
        "deposit_cents,replacement_cents\n"
        "LIFT-12,Lift,LIFTS,MAIN12,SN12-001,2500,10000,45000\n"
        f"LIFT-12X,Same Lift Again,LIFTS,MAIN12,{serial},2500,10000,45000\n",
        encoding="utf-8",
    )
    code, document = run_cli_json(db, capsys, "import", "assets", str(path))
    assert code == 1
    assert document["imported"] == 1
    assert [(error["row"], error["code"]) for error in document["errors"]] == [(3, "bad_serial")]
    message = document["errors"][0]["message"]
    assert named in message and ("SN12-001" in message or "SN12 001" in message)
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, serial FROM assets"))
    assert landed == {"LIFT-12": "SN12-001"}


def test_placeholder_and_control_names_are_refused_as_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\n"
        "EM12-7,null,,10.00\n"
        "EM12-8,N/A,,10.00\n"
        "EM12-9,None,,10.00\n"
        "AR12-6,Name\u2029Break,,10.00\n"
        "AR12-7,Name\u0000Null,,10.00\n"
        "CUST-97,Nile Co,,10.00\n",
    )
    assert code == 1
    assert document["imported"] == 1
    assert [(error["row"], error["code"]) for error in document["errors"]] == [
        (2, "blank"),
        (3, "blank"),
        (4, "blank"),
        (5, "bad_encoding"),
        (6, "bad_encoding"),
    ]
    messages = [error["message"] for error in document["errors"]]
    assert "'null'" in messages[0] and "placeholder" in messages[0]
    assert "'N/A'" in messages[1] and "placeholder" in messages[1]
    assert "'None'" in messages[2] and "placeholder" in messages[2]
    assert "paragraph separator" in messages[3] and "U+2029" in messages[3]
    assert "U+0000" in messages[4]
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    # Hand total: only the real name lands, at 10.00.
    assert landed == {"CUST-97": 1000}


def test_cp720_double_encoded_arabic_name_is_refused_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    garbled = "سعاد حسني البكري".encode().decode("cp720")
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        f"code,name,contact,credit_limit\nAR12-5,{garbled},,734.56\nCUST-98,نورهان سامي,,10.00\n",
    )
    message = _one_row_error(code, document, "bad_encoding")
    assert "double-encoded" in message and "سعاد" in message
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, name FROM customers"))
    assert landed == {"CUST-98": "نورهان سامي"}


@pytest.mark.parametrize(
    ("separator", "named"),
    [
        ("`", "backtick-delimited"),
        ("!", "exclamation-mark-delimited"),
        ("[", "bracket-delimited"),
        ("{", "brace-delimited"),
        ("<", "angle-bracket-delimited"),
        (" ", "space-delimited"),
        ("_", "underscore-delimited"),
        ("-", "hyphen-delimited"),
        (".", "dot-delimited"),
        ('"', "double-quote-delimited"),
        ("'", "single-quote-delimited"),
    ],
    ids=[
        "backtick",
        "exclamation",
        "bracket",
        "brace",
        "angle",
        "space",
        "underscore",
        "hyphen",
        "dot",
        "double-quote",
        "single-quote",
    ],
)
def test_wider_delimiter_files_name_the_unsupported_delimiter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], separator: str, named: str
) -> None:
    code, document = _import_customers(
        tmp_path,
        capsys,
        separator.join(["code", "name", "contact", "credit_limit"])
        + "\n"
        + separator.join(["CUST-99", "Nile Co", "", "300.00"])
        + "\n",
    )
    assert code == 2
    assert document["error"] == "unsupported_delimiter"
    assert named in document["message"]


@pytest.mark.parametrize(
    ("content", "named"),
    [
        (b"PK\x03\x04\x14\x00binary", "spreadsheet"),
        (b"%PDF-1.7\nbinary", "PDF"),
        (b"# exported by hand\ncode,name,contact,credit_limit\n", "comment line"),
        (
            b'code,name,contact,credit_limit\nCUST-1,"Nile Co,,300.00\n',
            "unclosed quoted field",
        ),
        (
            b"code,name,contact,credit_limit\nCUST-1;Nile Co;;300.00\n",
            "mixes comma and semicolon",
        ),
        (
            b"code;name;contact;credit_limit\nCUST-1,Nile Co,,300.00\n",
            "mixes comma and semicolon",
        ),
    ],
    ids=["xlsx", "pdf", "comment", "unclosed-quote", "mixed-comma", "mixed-semicolon"],
)
def test_binary_comment_unclosed_and_mixed_files_are_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: bytes, named: str
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(tmp_path, capsys, content)
    assert code == 2
    assert named in document["message"]
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    assert landed == {}


def test_cr_only_customer_file_lands_exact(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path, capsys, b"code,name,contact,credit_limit\rCUST-100,Nile Co,,300.00\r"
    )
    assert code == 0
    assert document["imported"] == 1
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    assert landed == {"CUST-100": 30000}


@pytest.mark.parametrize(
    "codec",
    ["cp864", "cp1250", "cp1251", "koi8_r", "cp866", "mac_cyrillic"],
)
def test_wider_codec_double_encoded_arabic_is_refused_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], codec: str
) -> None:
    garbled = "ريم حسن".encode().decode(codec)
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\n"
        f"AR13-1,{garbled},,722.22\n"
        "CUST-101,هالة مصطفى النجار,,10.00\n",
    )
    message = _one_row_error(code, document, "bad_encoding")
    assert "double-encoded" in message and "ريم" in message
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    # Hand total: only the clean Arabic name lands, at 10.00.
    assert landed == {"CUST-101": 1000}


@pytest.mark.parametrize(
    ("char", "named"),
    [
        ("\u061c", "U+061C"),
        ("\u00ad", "U+00AD"),
        ("\u034f", "U+034F"),
        ("\U000e0061", "U+E0061"),
        ("\ufffe", "U+FFFE"),
        ("\u200e", "U+200E"),
        ("\u180e", "U+180E"),
    ],
    ids=["alm", "soft-hyphen", "cgj", "tag", "noncharacter", "lrm", "mvs"],
)
def test_invisible_control_in_name_is_refused_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], char: str, named: str
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        f"code,name,contact,credit_limit\nAR13-2,ريم{char} حسن,,733.33\nCUST-102,ريم حسن,,10.00\n",
    )
    message = _one_row_error(code, document, "bad_encoding")
    assert named in message
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, name FROM customers"))
    assert landed == {"CUST-102": "ريم حسن"}


@pytest.mark.parametrize(
    ("serial", "named", "cleaned"),
    [
        ("S\u0301N13-001", "combining", "SN13-001"),
        ("SN13\uff0e001", "fullwidth full stop", "SN13.001"),
    ],
    ids=["combining-acute", "fullwidth-stop"],
)
def test_combining_and_fullwidth_stop_serials_are_refused_named(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    serial: str,
    named: str,
    cleaned: str,
) -> None:
    db = str(tmp_path / "kitward.db")
    for args in (
        ("depot", "add", "--code", "MAIN13", "--name", "Main depot"),
        ("category", "add", "--code", "LIFTS", "--name", "Lifts"),
    ):
        code, _document = run_cli_json(db, capsys, *args)
        assert code == 0, args
    path = tmp_path / "assets.csv"
    path.write_text(
        "code,name,category_code,depot_code,serial,daily_rate_cents,"
        "deposit_cents,replacement_cents\n"
        "LIFT-13,Lift,LIFTS,MAIN13,SN13-001,2500,10000,45000\n"
        f"LIFT-13X,Same Lift Again,LIFTS,MAIN13,{serial},2500,10000,45000\n",
        encoding="utf-8",
    )
    code, document = run_cli_json(db, capsys, "import", "assets", str(path))
    assert code == 1
    assert document["imported"] == 1
    assert [(error["row"], error["code"]) for error in document["errors"]] == [(3, "bad_serial")]
    message = document["errors"][0]["message"]
    assert named in message and cleaned in message
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, serial FROM assets"))
    assert landed == {"LIFT-13": "SN13-001"}


def test_unknown_missing_blank_and_arabic_placeholder_names_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\n"
        "EM13-1,unknown,,10.00\n"
        "EM13-2,missing,,10.00\n"
        "EM13-3,(blank),,10.00\n"
        "EM13-4,غير معروف,,10.00\n"
        "CUST-103,Nile Co,,10.00\n",
    )
    assert code == 1
    assert document["imported"] == 1
    assert [(error["row"], error["code"]) for error in document["errors"]] == [
        (2, "blank"),
        (3, "blank"),
        (4, "blank"),
        (5, "blank"),
    ]
    messages = [error["message"] for error in document["errors"]]
    for marker, message in zip(
        ["unknown", "missing", "(blank)", "غير معروف"], messages, strict=True
    ):
        assert marker in message and "placeholder" in message
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    # Hand total: only the real name lands, at 10.00.
    assert landed == {"CUST-103": 1000}


@pytest.mark.parametrize(
    ("content", "named"),
    [
        (bytes.fromhex("d0cf11e0a1b11ae1") + b"\x00" * 64, "OLE"),
        (b"{\\rtf1\\ansi code,name\\par MX13-R,RTF Name}", "RTF"),
        (
            b"<table><tr><td>code</td><td>name</td></tr></table>",
            "HTML",
        ),
    ],
    ids=["ole-xls", "rtf", "html"],
)
def test_ole_rtf_and_html_files_are_named_for_what_they_are(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: bytes, named: str
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(tmp_path, capsys, content)
    assert code == 2
    assert named in document["message"]
    assert "delimited" not in document["message"]
    assert "Windows-1256" not in document["message"]
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    assert landed == {}


@pytest.mark.parametrize(
    ("separator", "named"),
    [
        ("\u00a7", "section-sign-delimited"),
        ("\u2022", "bullet-delimited"),
        ("\u00b7", "middle-dot-delimited"),
        ("\uff1b", "fullwidth-semicolon-delimited"),
        ("\u061b", "Arabic-semicolon-delimited"),
        ("\u060c", "Arabic-comma-delimited"),
        ("\u00a6", "broken-bar-delimited"),
        ("\u00f7", "division-sign-delimited"),
    ],
    ids=[
        "section",
        "bullet",
        "middle-dot",
        "fullwidth-semicolon",
        "arabic-semicolon",
        "arabic-comma",
        "broken-bar",
        "division",
    ],
)
def test_exotic_delimiter_files_name_the_real_delimiter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], separator: str, named: str
) -> None:
    db = tmp_path / "kitward.db"
    code, document = _import_customers(
        tmp_path,
        capsys,
        separator.join(["code", "name", "contact", "credit_limit"])
        + "\n"
        + separator.join(["DL13-1", "Delim Thirteen", "a@x.example", "10.00"])
        + "\n",
    )
    assert code == 2
    assert document["error"] == "unsupported_delimiter"
    assert named in document["message"]
    assert "underscore" not in document["message"]
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    assert landed == {}


@pytest.mark.parametrize(
    "codec",
    [
        "cp737",
        "cp850",
        "cp852",
        "cp855",
        "cp857",
        "cp860",
        "cp861",
        "cp862",
        "cp863",
        "cp865",
        "mac_roman",
    ],
)
def test_more_codec_double_encoded_arabic_is_refused_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], codec: str
) -> None:
    garbled = "هالة مصطفى النجار".encode().decode(codec)
    path = tmp_path / "customers.csv"
    path.write_text(
        "code,name,contact,credit_limit\n"
        f"AR14-1,{garbled},,722.22\n"
        "CUST-104,هالة مصطفى النجار,,10.00\n",
        encoding="utf-8",
    )
    db = tmp_path / "kitward.db"
    code, document = run_cli_json(str(db), capsys, "import", "customers", str(path))
    assert code == 1
    assert document["imported"] == 1
    assert [(error["row"], error["code"]) for error in document["errors"]] == [(2, "bad_encoding")]
    message = document["errors"][0]["message"]
    assert "double-encoded" in message and "هالة" in message
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    # Hand total: only the clean Arabic name lands, at 10.00.
    assert landed == {"CUST-104": 1000}


@pytest.mark.parametrize(
    ("char", "named"),
    [
        ("\u2060", "U+2060"),
        ("\u2064", "U+2064"),
        ("\ufff9", "U+FFF9"),
        ("\ufffb", "U+FFFB"),
        ("\ufe0f", "U+FE0F"),
        ("\U000e0100", "U+E0100"),
        ("\u206a", "U+206A"),
    ],
    ids=[
        "word-joiner",
        "invisible-plus",
        "annotation-anchor",
        "annotation-terminator",
        "variation-selector-16",
        "variation-selector-17",
        "inhibit-symmetric-swapping",
    ],
)
def test_format_and_variation_controls_in_name_are_refused_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], char: str, named: str
) -> None:
    path = tmp_path / "customers.csv"
    path.write_text(
        f"code,name,contact,credit_limit\nAR14-2,ريم{char} حسن,,733.33\nCUST-105,ريم حسن,,10.00\n",
        encoding="utf-8",
    )
    db = tmp_path / "kitward.db"
    code, document = run_cli_json(str(db), capsys, "import", "customers", str(path))
    assert code == 1
    assert document["imported"] == 1
    assert [(error["row"], error["code"]) for error in document["errors"]] == [(2, "bad_encoding")]
    assert named in document["errors"][0]["message"]
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, name FROM customers"))
    assert landed == {"CUST-105": "ريم حسن"}


@pytest.mark.parametrize(
    ("serial", "named"),
    [
        ("\ua731\u0274" + "14-001", "small-capital"),
        ("\u13da" + "N14-001", "Cherokee"),
    ],
    ids=["small-cap-sn", "cherokee-s"],
)
def test_small_cap_and_cherokee_serials_are_refused_named(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    serial: str,
    named: str,
) -> None:
    db = str(tmp_path / "kitward.db")
    for args in (
        ("depot", "add", "--code", "MAIN14", "--name", "Main depot"),
        ("category", "add", "--code", "LIFTS", "--name", "Lifts"),
    ):
        code, _document = run_cli_json(db, capsys, *args)
        assert code == 0, args
    path = tmp_path / "assets.csv"
    path.write_text(
        "code,name,category_code,depot_code,serial,daily_rate_cents,"
        "deposit_cents,replacement_cents\n"
        "LIFT-14,Lift,LIFTS,MAIN14,SN14-001,2500,10000,45000\n"
        f"LIFT-14X,Same Lift Again,LIFTS,MAIN14,{serial},2500,10000,45000\n",
        encoding="utf-8",
    )
    code, document = run_cli_json(db, capsys, "import", "assets", str(path))
    assert code == 1
    assert document["imported"] == 1
    assert [(error["row"], error["code"]) for error in document["errors"]] == [(3, "bad_serial")]
    message = document["errors"][0]["message"]
    assert named in message and "SN14-001" in message
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, serial FROM assets"))
    assert landed == {"LIFT-14": "SN14-001"}


def test_more_placeholder_names_are_refused_as_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    markers = [
        "no name",
        "unnamed",
        "xxx",
        "0",
        "tba",
        "pending",
        "N/A.",
        "بدون اسم",
        "لا يوجد",
        "مجهول",
    ]
    rows = "".join(
        f"EM14-{index},{marker},,10.00\n" for index, marker in enumerate(markers, start=1)
    )
    path = tmp_path / "customers.csv"
    path.write_text(
        "code,name,contact,credit_limit\n" + rows + "CUST-106,Nile Co,,10.00\n",
        encoding="utf-8",
    )
    db = tmp_path / "kitward.db"
    code, document = run_cli_json(str(db), capsys, "import", "customers", str(path))
    assert code == 1
    assert document["imported"] == 1
    assert [(error["row"], error["code"]) for error in document["errors"]] == [
        (row, "blank") for row in range(2, 12)
    ]
    messages = [error["message"] for error in document["errors"]]
    for marker, message in zip(markers, messages, strict=True):
        assert marker in message and "placeholder" in message
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    # Hand total: only the real name lands, at 10.00.
    assert landed == {"CUST-106": 1000}


@pytest.mark.parametrize(
    ("content", "named"),
    [
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 64, "PNG image"),
        (b"\x1f\x8b\x08\x00" + b"\x00" * 64, "gzip"),
        (b"SQLite format 3\x00" + b"\x00" * 84, "SQLite database"),
        (
            b'<?xml version="1.0"?><customers><customer><code>MX14-X</code></customer></customers>',
            "XML document",
        ),
        (
            b"- code: MX14-Y\n  name: Yaml Name\n  credit_limit: 10.00\n",
            "YAML document",
        ),
    ],
    ids=["png", "gzip", "sqlite", "xml", "yaml"],
)
def test_image_archive_database_and_markup_files_are_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: bytes, named: str
) -> None:
    path = tmp_path / "customers.csv"
    path.write_bytes(content)
    db = tmp_path / "kitward.db"
    code, document = run_cli_json(str(db), capsys, "import", "customers", str(path))
    assert code == 2
    assert named in document["message"]
    assert "delimited" not in document["message"]
    assert "Windows-1256" not in document["message"]
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    assert landed == {}


@pytest.mark.parametrize(
    ("amount", "named", "corrected"),
    [
        ("(1.234,56)", "parentheses", "-1234.56"),
        ("1234,56\u20ac", "euro sign", "1234.56"),
        ("\u20ac1234,56", "euro sign", "1234.56"),
        ("1234..56", "two decimal points", "1234.56"),
        ("\u2014", "em dash", "actual amount"),
        ("1234,", "trailing decimal comma", "1234"),
        ("1234,,56", "two decimal commas", "1234.56"),
        ("\u066b50", "Arabic decimal separator", "0.50"),
    ],
    ids=[
        "parentheses",
        "euro-after",
        "euro-before",
        "double-dot",
        "em-dash",
        "trailing-comma",
        "double-comma",
        "arabic-separator-no-whole",
    ],
)
def test_semicolon_amount_shapes_name_the_fault(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    amount: str,
    named: str,
    corrected: str,
) -> None:
    path = tmp_path / "customers.csv"
    path.write_text(
        "code;name;contact;credit_limit\n"
        f"MX14-1;Shape Amount;;{amount}\n"
        "CUST-107;Good Row;;300.00\n",
        encoding="utf-8",
    )
    db = tmp_path / "kitward.db"
    code, document = run_cli_json(str(db), capsys, "import", "customers", str(path))
    assert code == 1
    assert document["imported"] == 1
    assert [(error["row"], error["code"]) for error in document["errors"]] == [(2, "bad_money")]
    message = document["errors"][0]["message"]
    assert named in message and corrected in message
    assert "plain decimal amount" not in message
    import sqlite3

    with sqlite3.connect(db) as conn:
        landed = dict(conn.execute("SELECT code, credit_limit_cents FROM customers"))
    # Hand total: only the good row lands, at 300.00.
    assert landed == {"CUST-107": 30000}
