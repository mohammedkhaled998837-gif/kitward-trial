"""Ordinary-file import faults a clerk can hit on the first day.

Each fault is named in plain words with the fix, never a traceback,
a guessed value, or a silent success.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from cli_drivers import run_cli, run_cli_json, write_import_file


def _import_customers(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    content: str | bytes,
    *,
    filename: str = "customers.csv",
) -> tuple[int, Any]:
    path = write_import_file(tmp_path, filename, content)
    return run_cli_json(str(tmp_path / "kitward.db"), capsys, "import", "customers", path)


def _one_row_error(code: int, document: Any, error: str, *, imported: int = 1, row: int = 2) -> str:
    assert code == 1
    assert document["imported"] == imported
    assert [(item["row"], item["code"]) for item in document["errors"]] == [(row, error)]
    return str(document["errors"][0]["message"])


def _landed(tmp_path: Path, query: str) -> dict[Any, Any]:
    import sqlite3

    with sqlite3.connect(tmp_path / "kitward.db") as conn:
        return dict(conn.execute(query))


def _import_bookings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str | bytes
) -> tuple[int, Any]:
    path = write_import_file(tmp_path, "bookings.csv", content)
    return run_cli_json(str(tmp_path / "kitward.db"), capsys, "bookings", "import", "--file", path)


def _customer_cents(tmp_path: Path) -> dict[Any, Any]:
    return _landed(tmp_path, "SELECT code, credit_limit_cents FROM customers")


def _customer_names(tmp_path: Path) -> dict[Any, Any]:
    return _landed(tmp_path, "SELECT code, name FROM customers")


def _import_assets(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    depot: str,
    rows: str,
    category: str = "LIFTS",
    setup: bool = True,
) -> tuple[int, Any]:
    db = str(tmp_path / "kitward.db")
    if setup:
        for args in (
            ("depot", "add", "--code", depot, "--name", "Main depot"),
            ("category", "add", "--code", category, "--name", category.title()),
        ):
            code, _document = run_cli_json(db, capsys, *args)
            assert code == 0, args
    path = write_import_file(
        tmp_path,
        "assets.csv",
        "code,name,category_code,depot_code,serial,daily_rate_cents,"
        "deposit_cents,replacement_cents\n" + rows,
    )
    return run_cli_json(db, capsys, "import", "assets", path)


@pytest.mark.parametrize("kind", ["customers", "bookings"], ids=["customers", "bookings"])
def test_windows_1256_file_is_a_named_refusal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    if kind == "customers":
        code, document = _import_customers(
            tmp_path,
            capsys,
            "code,name,contact,credit_limit\nCUST-9,أحمد,ops@example.com,300.00\n".encode(
                "windows-1256"
            ),
        )
    else:
        code, document = _import_bookings(
            tmp_path,
            capsys,
            "customer_code,asset_code,starts_on,ends_on\nCUST-9,DRILL-1,2027-12-27,2027-12-29\n".encode(
                "windows-1256"
            )
            + "أ".encode("windows-1256"),
        )
    assert code == 2
    assert document["error"] == "bad_encoding"
    assert "not UTF-8" in document["message"]
    assert "re-save" in document["message"]
    if kind == "customers":
        assert "UTF-8" in document["message"]


def test_windows_1256_refusal_prints_only_the_named_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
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


@pytest.mark.parametrize(
    ("content", "filename", "imported", "row", "words", "landed"),
    [
        (
            "code,name,contact,credit_limit\nCUST-10,Blank Limit,,\n"
            "CUST-11,Explicit Zero,,0\nCUST-12,Good Row,,300.00\n",
            "customers.csv",
            2,
            2,
            ("credit_limit is empty", "0", "no credit limit"),
            None,
        ),
        (
            '[{"code": "CUST-94", "name": "Absent Limit"},'
            ' {"code": "CUST-95", "name": "Explicit Zero", "credit_limit": 0},'
            ' {"code": "CUST-96", "name": "Good Row", "credit_limit": 300.00}]',
            "customers.json",
            2,
            1,
            ("credit_limit", "0", "no credit limit"),
            {"CUST-95": 0, "CUST-96": 30000},
        ),
        (
            "code,name,contact\nCUST-97,No Credit Column,\n",
            "customers.csv",
            0,
            2,
            ("credit_limit",),
            None,
        ),
    ],
    ids=["empty", "json-absent", "no-column"],
)
def test_missing_credit_limit_is_refused_not_guessed_as_no_limit(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    content: str,
    filename: str,
    imported: int,
    row: int,
    words: tuple[str, ...],
    landed: dict[str, int] | None,
) -> None:
    code, document = _import_customers(tmp_path, capsys, content, filename=filename)
    message = _one_row_error(code, document, "missing_field", imported=imported, row=row)
    for word in words:
        assert word in message
    if landed is not None:
        # Hand total: explicit 0 plus 300.00; the absent row never landed.
        assert _customer_cents(tmp_path) == landed
        assert sum(landed.values()) == 30000


@pytest.mark.parametrize(
    ("kind", "content", "count_key", "count", "error_row"),
    [
        ("customers", "code,name,contact,credit_limit\n", "imported", 0, None),
        ("bookings", "customer_code,asset_code,starts_on,ends_on\n", "booked", 0, None),
        (
            "customers",
            "code,name,contact,credit_limit\nCUST-70,Good Row,,300.00\n"
            ",,,\nCUST-71,Also Good,,300.00\n",
            "imported",
            2,
            3,
        ),
        ("customers", "code,name,contact,credit_limit\n,,,\n", "imported", 0, 2),
        ("bookings", "customer_code,asset_code,starts_on,ends_on\n,,,\n", "booked", 0, 2),
    ],
    ids=[
        "header-customers",
        "header-bookings",
        "all-commas-between-good",
        "all-commas-alone",
        "all-commas-bookings",
    ],
)
def test_header_only_and_all_commas_files_are_named(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    kind: str,
    content: str,
    count_key: str,
    count: int,
    error_row: int | None,
) -> None:
    if kind == "customers":
        code, document = _import_customers(tmp_path, capsys, content)
    else:
        code, document = _import_bookings(tmp_path, capsys, content)
    assert code == 1
    assert document[count_key] == count
    if error_row is None:
        assert document["errors"] == []
        assert any("nothing imported" in warning for warning in document["warnings"])
    else:
        assert [(e["row"], e["code"]) for e in document["errors"]] == [(error_row, "empty_row")]
        assert "empty" in document["errors"][0]["message"]


@pytest.mark.parametrize(
    ("amount", "corrected", "named_semicolon", "landed_cents"),
    [
        ("300,00", "300.00", True, None),
        ("1.250,75", "1250.75", True, None),
        ("2 750,50", "2750.50", True, None),
        ("2\u00a0750,50", "2750.50", True, None),
        ("3\u2009125,25", "3125.25", False, None),
        ("3'125,25", "3125.25", False, None),
        ("3\u2019125,25", "3125.25", False, None),
        ("4\u2007500,75", "4500.75", False, None),
        ("4\u200a500,75", "4500.75", False, None),
        ("4_500,75", "4500.75", False, None),
        ("5\u205f600,85", "5600.85", False, 560085),
        ("5\u2006600,85", "5600.85", False, 560085),
        ("5\u2003600,85", "5600.85", False, 560085),
        ("5\u1680600,85", "5600.85", False, 560085),
        ("5\u3000600,85", "5600.85", False, 560085),
        ("5\t600,85", "5600.85", False, 560085),
    ],
    ids=[
        "decimal-comma",
        "thousands-dot",
        "space",
        "nbsp",
        "thin-space",
        "apostrophe",
        "right-single-quote",
        "figure-space",
        "hair-space",
        "underscore",
        "medium-math-space",
        "six-per-em-space",
        "em-space",
        "ogham-space",
        "ideographic-space",
        "tab",
    ],
)
def test_semicolon_thousands_decimal_comma_names_the_cause(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    amount: str,
    corrected: str,
    named_semicolon: bool,
    landed_cents: int | None,
) -> None:
    good = corrected if landed_cents is not None else "300.00"
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code;name;contact;credit_limit\n"
        f"CUST-20;Grouped Thousands;;{amount}\n"
        f"CUST-21;Good Row;;{good}\n",
    )
    message = _one_row_error(code, document, "bad_money")
    assert "decimal comma" in message
    if named_semicolon:
        assert "semicolon" in message
    assert corrected in message
    if landed_cents is not None:
        assert _customer_cents(tmp_path) == {"CUST-21": landed_cents}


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
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\nCUST-62,ريم الحداد,,300.00\nCUST-63,Øyvind,,300.00\n",
    )
    assert code == 0
    assert document["imported"] == 2
    assert document["errors"] == []
    names = _customer_names(tmp_path)
    assert names == {"CUST-62": "ريم الحداد", "CUST-63": "Øyvind"}


def test_json_null_credit_limit_is_refused_not_guessed_as_no_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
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
    landed = _customer_cents(tmp_path)
    # Hand total: explicit 0 plus 300.00; the null rows never landed.
    assert landed == {"CUST-92": 0, "CUST-93": 30000}
    assert sum(landed.values()) == 30000


@pytest.mark.parametrize(
    ("content", "named", "not_named", "full_message"),
    [
        (
            "code,name,contact,credit_limit\nCUST-95,نادية لطفي,,300.00\n".encode("utf-16-le"),
            "UTF-16",
            None,
            True,
        ),
        (
            "code,name,contact,credit_limit\nCUST-95,نادية لطفي,,300.00\n".encode("utf-16-be"),
            "UTF-16",
            None,
            True,
        ),
        (
            "code,name,contact,credit_limit\nCUST-95,نادية لطفي,,300.00\n".encode("utf-16"),
            "UTF-16",
            None,
            True,
        ),
        (
            "code,name,contact,credit_limit\nCUST-98,نادية لطفي,,300.00\n".encode("utf-32-le"),
            "UTF-32",
            "UTF-16",
            True,
        ),
        (
            "code,name,contact,credit_limit\nCUST-98,نادية لطفي,,300.00\n".encode("utf-32-be"),
            "UTF-32",
            "UTF-16",
            True,
        ),
        (
            "code,name,contact,credit_limit\nCUST-98,نادية لطفي,,300.00\n".encode("utf-32"),
            "UTF-32",
            "UTF-16",
            True,
        ),
        (
            b"\x00\x00\xfe\xff"
            + "code,name,contact,credit_limit\nCUST-99,نادية لطفي,,300.00\n".encode("utf-32-be"),
            "UTF-32",
            "UTF-16",
            False,
        ),
    ],
    ids=[
        "utf16-le-no-bom",
        "utf16-be-no-bom",
        "utf16-with-bom",
        "utf32-le-no-bom",
        "utf32-be-no-bom",
        "utf32-le-with-bom",
        "utf32-be-with-bom",
    ],
)
def test_utf_customer_file_is_named_not_letter_soup(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    content: bytes,
    named: str,
    not_named: str | None,
    full_message: bool,
) -> None:
    code, document = _import_customers(tmp_path, capsys, content)
    assert code == 2
    assert document["error"] == "bad_encoding"
    assert named in document["message"]
    if not_named is not None:
        assert not_named not in document["message"]
    if full_message:
        assert "re-save" in document["message"]
        assert "UTF-8" in document["message"]
        assert _landed(tmp_path, "SELECT code, code FROM customers") == {}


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
    code, document = run_cli_json(
        str(tmp_path / "kitward.db"), capsys, "import", "customers", str(path)
    )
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
        "code,name,contact,credit_limit\nDp7-1,Third Spelling,,300.00\n", encoding="utf-8"
    )
    code, document = run_cli_json(
        str(tmp_path / "kitward.db"), capsys, "import", "customers", str(again)
    )
    assert code == 1
    assert document["imported"] == 0
    assert [(error["row"], error["code"]) for error in document["errors"]] == [
        (2, "duplicate_code")
    ]
    landed = _customer_cents(tmp_path)
    # Hand total: the first spelling and the good row only.
    assert landed == {"DP7-1": 30000, "DP7-2": 10000}
    assert sum(landed.values()) == 40000


def test_asset_serial_reused_on_another_asset_is_a_named_duplicate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, document = _import_assets(
        tmp_path,
        capsys,
        "MAIN",
        "DRILL-1,Drill,TOOLS,MAIN,SN7-001,2500,10000,45000\n"
        "DRILL-2,Same Drill Again,TOOLS,MAIN,SN7-001,2500,10000,45000\n"
        "DRILL-3,Lowercase Serial,TOOLS,MAIN,sn7-001,2500,10000,45000\n"
        "SAW-1,Saw Without Serial,TOOLS,MAIN,,1500,5000,20000\n"
        "SAW-2,Another Without Serial,TOOLS,MAIN,,1500,5000,20000\n",
        category="TOOLS",
    )
    assert code == 1
    assert document["imported"] == 3
    assert [(error["row"], error["code"]) for error in document["errors"]] == [
        (3, "duplicate_serial"),
        (4, "duplicate_serial"),
    ]
    first, second = (error["message"] for error in document["errors"])
    assert "SN7-001" in first and "DRILL-1" in first
    assert "sn7-001" in second and "DRILL-1" in second
    landed = _landed(tmp_path, "SELECT code, serial FROM assets")
    # Hand total: one drill carrying the serial, both serial-less saws.
    assert landed == {"DRILL-1": "SN7-001", "SAW-1": "", "SAW-2": ""}


@pytest.mark.parametrize(
    ("amount", "named", "corrected", "landed_cents"),
    [
        ("5600\u066b85", "Arabic decimal separator", "5600.85", 560085),
        (
            "\u0665\u066c\u0666\u0660\u0660\u066b\u0668\u0665",
            "Arabic decimal separator",
            "5600.85",
            560085,
        ),
        ("\u0665\u0666\u0660\u0660.\u0668\u0665", "Eastern Arabic digits", "5600.85", 560085),
        ("\u06f5\u06f6\u06f0\u06f0\u066b\u06f8\u06f5", "Eastern Arabic digits", "5600.85", 560085),
        ("5,600.85", "thousands comma", "5600.85", 560085),
        ("6\u200b000,85", "zero-width space", "6000.85", 600085),
        ("6\u2060000,85", "word joiner", "6000.85", 600085),
        ("6\u066c000,85", "Arabic thousands separator", "6000.85", 600085),
        ("6\u066c000.85", "Arabic thousands separator", "6000.85", 600085),
        ("\uff16\uff10\uff10\uff10.\uff18\uff15", "fullwidth digits", "6000.85", 600085),
        ("\uff16\uff10\uff10\uff10,\uff18\uff15", "fullwidth digits", "6000.85", 600085),
    ],
    ids=[
        "arabic-decimal-separator",
        "arabic-thousands-and-decimal",
        "arabic-indic-digits",
        "extended-arabic-indic-digits",
        "us-thousands-comma",
        "zero-width-space-thousands",
        "word-joiner-thousands",
        "arabic-thousands-separator-decimal-comma",
        "arabic-thousands-separator-decimal-point",
        "fullwidth-digits-decimal-point",
        "fullwidth-digits-decimal-comma",
    ],
)
def test_foreign_money_formats_are_named_with_the_correction(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    amount: str,
    named: str,
    corrected: str,
    landed_cents: int,
) -> None:
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code;name;contact;credit_limit\n"
        f"CUST-98;Foreign Format;;{amount}\n"
        f"CUST-99;Good Row;;{corrected}\n",
    )
    message = _one_row_error(code, document, "bad_money")
    assert named in message
    assert corrected in message
    # Hand total: only the good row, at the corrected amount.
    assert _customer_cents(tmp_path) == {"CUST-99": landed_cents}


def test_json_lone_surrogate_name_is_refused_by_row_not_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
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
    landed = _customer_cents(tmp_path)
    # Hand total: the good row and the whole-emoji row land, 300.00 + 20.00;
    # the lone-surrogate row lands nothing.
    assert landed == {"CUST-80": 30000, "CUST-82": 2000}


@pytest.mark.parametrize(
    ("separator", "named", "customer", "full_message", "check_landed", "not_in"),
    [
        ("\t", "tab-delimited", "CUST-70", True, True, None),
        ("|", "pipe-delimited", "CUST-70", True, True, None),
        ("^", "caret-delimited", "CUST-84", True, True, None),
        ("~", "tilde-delimited", "CUST-84", True, True, None),
        (":", "colon-delimited", "CUST-84", True, True, None),
        ("/", "slash-delimited", "CUST-89", True, True, None),
        ("\\", "backslash-delimited", "CUST-89", True, True, None),
        ("=", "equals-delimited", "CUST-89", True, True, None),
        ("*", "asterisk-delimited", "CUST-89", True, True, None),
        ("#", "hash-delimited", "CUST-89", True, True, None),
        ("@", "at-sign-delimited", "CUST-95", True, True, None),
        ("%", "percent-delimited", "CUST-95", True, True, None),
        ("+", "plus-delimited", "CUST-95", True, True, None),
        ("?", "question-mark-delimited", "CUST-95", True, True, None),
        ("$", "dollar-delimited", "CUST-95", True, True, None),
        ("&", "ampersand-delimited", "CUST-95", True, True, None),
        ("`", "backtick-delimited", "CUST-99", False, False, None),
        ("!", "exclamation-mark-delimited", "CUST-99", False, False, None),
        ("[", "bracket-delimited", "CUST-99", False, False, None),
        ("{", "brace-delimited", "CUST-99", False, False, None),
        ("<", "angle-bracket-delimited", "CUST-99", False, False, None),
        (" ", "space-delimited", "CUST-99", False, False, None),
        ("_", "underscore-delimited", "CUST-99", False, False, None),
        ("-", "hyphen-delimited", "CUST-99", False, False, None),
        (".", "dot-delimited", "CUST-99", False, False, None),
        ('"', "double-quote-delimited", "CUST-99", False, False, None),
        ("'", "single-quote-delimited", "CUST-99", False, False, None),
        ("\u00a7", "section-sign-delimited", "DL13-1", False, True, "underscore"),
        ("\u2022", "bullet-delimited", "DL13-1", False, True, "underscore"),
        ("\u00b7", "middle-dot-delimited", "DL13-1", False, True, "underscore"),
        ("\uff1b", "fullwidth-semicolon-delimited", "DL13-1", False, True, "underscore"),
        ("\u061b", "Arabic-semicolon-delimited", "DL13-1", False, True, "underscore"),
        ("\u060c", "Arabic-comma-delimited", "DL13-1", False, True, "underscore"),
        ("\u00a6", "broken-bar-delimited", "DL13-1", False, True, "underscore"),
        ("\u00f7", "division-sign-delimited", "DL13-1", False, True, "underscore"),
    ],
    ids=[
        "tab-delimited",
        "pipe-delimited",
        "caret-delimited",
        "tilde-delimited",
        "colon-delimited",
        "slash-delimited",
        "backslash-delimited",
        "equals-delimited",
        "asterisk-delimited",
        "hash-delimited",
        "at-sign-delimited",
        "percent-delimited",
        "plus-delimited",
        "question-mark-delimited",
        "dollar-delimited",
        "ampersand-delimited",
        "backtick-delimited",
        "exclamation-mark-delimited",
        "bracket-delimited",
        "brace-delimited",
        "angle-bracket-delimited",
        "space-delimited",
        "underscore-delimited",
        "hyphen-delimited",
        "dot-delimited",
        "double-quote-delimited",
        "single-quote-delimited",
        "section-sign-delimited",
        "bullet-delimited",
        "middle-dot-delimited",
        "fullwidth-semicolon-delimited",
        "Arabic-semicolon-delimited",
        "Arabic-comma-delimited",
        "broken-bar-delimited",
        "division-sign-delimited",
    ],
)
def test_delimiter_files_name_the_unsupported_delimiter(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    separator: str,
    named: str,
    customer: str,
    full_message: bool,
    check_landed: bool,
    not_in: str | None,
) -> None:
    contact = "a@x.example" if customer == "DL13-1" else ""
    amount = "10.00" if customer == "DL13-1" else "300.00"
    name = "Delim Thirteen" if customer == "DL13-1" else "Nile Co"
    code, document = _import_customers(
        tmp_path,
        capsys,
        separator.join(["code", "name", "contact", "credit_limit"])
        + "\n"
        + separator.join([customer, name, contact, amount])
        + "\n",
    )
    assert code == 2
    assert document["error"] == "unsupported_delimiter"
    assert named in document["message"]
    if full_message:
        assert "comma" in document["message"]
        assert "re-save" in document["message"]
    if not_in is not None:
        assert not_in not in document["message"]
    if check_landed:
        assert _customer_cents(tmp_path) == {}


@pytest.mark.parametrize(
    ("content", "customer", "name"),
    [
        ('code,name,contact,credit_limit\nCUST-71,"Nile | Co",,300.00\n', "CUST-71", "Nile | Co"),
        (
            'code,name,contact,credit_limit\nCUST-85,"Nile: Co ^ Sons ~ Ltd",,300.00\n',
            "CUST-85",
            "Nile: Co ^ Sons ~ Ltd",
        ),
        (
            'code,name,contact,credit_limit\nCUST-90,"Nile / Co #2 = Sons * Ltd",,300.00\n',
            "CUST-90",
            "Nile / Co #2 = Sons * Ltd",
        ),
        (
            'code,name,contact,credit_limit\nCUST-96,"Nile @ Co $ Sons & Ltd + Co?",,300.00\n',
            "CUST-96",
            "Nile @ Co $ Sons & Ltd + Co?",
        ),
        (b"code,name,contact,credit_limit\rCUST-100,Nile Co,,300.00\r", "CUST-100", "Nile Co"),
    ],
    ids=[
        "pipe",
        "colon-caret-tilde",
        "slash-hash-equals-asterisk",
        "at-dollar-ampersand",
        "cr-only",
    ],
)
def test_quoted_comma_name_still_lands_exact(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    content: str | bytes,
    customer: str,
    name: str,
) -> None:
    code, document = _import_customers(tmp_path, capsys, content)
    assert code == 0
    assert document["imported"] == 1
    assert _customer_names(tmp_path) == {customer: name}
    assert _customer_cents(tmp_path) == {customer: 30000}


def test_cp1256_double_encoded_arabic_and_bidi_controls_are_refused_by_row(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # سارة الخولي saved as UTF-8, read back as Windows-1256 and saved
    # again: each Arabic letter arrives as a ط/ظ pair such as ط³.
    garbled = "سارة الخولي".encode().decode("cp1256")
    assert garbled == "ط³ط§ط±ط© ط§ظ„ط®ظˆظ„ظٹ"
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
    landed = _customer_names(tmp_path)
    totals = _customer_cents(tmp_path)
    # Hand total: the clean Arabic name and the ZWNJ name land exact,
    # 300.00 + 100.00; the garbled and bidi rows land nothing.
    assert landed == {"CUST-73": "سارة الخولي", "CUST-75": "عبد" + "\u200c" + "الله"}
    assert totals == {"CUST-73": 30000, "CUST-75": 10000}
    assert sum(totals.values()) == 40000


def test_invisible_character_in_serial_is_refused_named_not_a_second_asset(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    code, document = _import_assets(
        tmp_path,
        capsys,
        "MAIN9",
        "LIFT-9,Lift,LIFTS,MAIN9,SN9-001,2500,10000,45000\n"
        "LIFT-9C,Same Lift Again,LIFTS,MAIN9,SN9-\u200b001,2500,10000,45000\n"
        "LIFT-9D,Word Joiner Serial,LIFTS,MAIN9,SN9-\u2060002,2500,10000,45000\n"
        "LIFT-10,Good Lift,LIFTS,MAIN9,SN9-003,2500,10000,45000\n",
    )
    assert code == 1
    assert document["imported"] == 2
    assert [(error["row"], error["code"]) for error in document["errors"]] == [
        (3, "bad_serial"),
        (4, "bad_serial"),
    ]
    first, second = (error["message"] for error in document["errors"])
    assert "serial" in first and "zero-width space" in first and "SN9-001" in first
    assert "serial" in second and "word joiner" in second and "SN9-002" in second
    landed = _landed(tmp_path, "SELECT code, serial FROM assets")
    # Hand total: the first lift and the good lift only; the invisible
    # spellings of a serial never became second assets.
    assert landed == {"LIFT-9": "SN9-001", "LIFT-10": "SN9-003"}
    # A serial stored with an invisible character before this refusal
    # existed still collides with its clean spelling on the next import.
    import sqlite3

    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE assets SET serial = ? WHERE code = 'LIFT-9'", ("SN9-\u200b001",))
    code, document = _import_assets(
        tmp_path,
        capsys,
        "MAIN9",
        "LIFT-11,Clean Spelling,LIFTS,MAIN9,SN9-001,2500,10000,45000\n",
        setup=False,
    )
    assert code == 1
    assert document["imported"] == 0
    assert [(error["row"], error["code"]) for error in document["errors"]] == [
        (2, "duplicate_serial")
    ]
    assert "LIFT-9" in document["errors"][0]["message"]


@pytest.mark.parametrize(
    ("bad_code", "named", "good_code"),
    [
        ("DP9-\u200b1", "zero-width space", "DP9-1"),
        ("DP10-\u00a01", "non-breaking space", "DP10-1"),
    ],
    ids=["invisible", "lookalike-space"],
)
def test_bad_character_in_customer_code_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], bad_code: str, named: str, good_code: str
) -> None:
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\n"
        f"{bad_code},Bad Code,,300.00\n"
        f"{good_code},Good Row,,300.00\n",
    )
    message = _one_row_error(code, document, "bad_code")
    assert "code" in message and named in message and good_code in message
    assert _customer_cents(tmp_path) == {good_code: 30000}


@pytest.mark.parametrize(
    ("separator", "decimal_comma"),
    [
        ("_", False),
        ("'", False),
        ("\u202f", False),
        ("\u200a", False),
        ("\u2009", False),
        ("\u202f", True),
    ],
    ids=[
        "underscore",
        "swiss-apostrophe",
        "narrow-nbsp",
        "hair-space",
        "thin-space",
        "decimal-comma-and-thousands",
    ],
)
def test_thousands_separator_correction_keeps_the_decimal_point(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], separator: str, decimal_comma: bool
) -> None:
    if decimal_comma:
        content = (
            "code;name;contact;credit_limit\n"
            f"CUST-78;Grouped Decimal Comma;;6{separator}000,85\n"
            "CUST-79;Good Row;;6000.85\n"
        )
    else:
        content = (
            "code,name,contact,credit_limit\n"
            f"CUST-76,Grouped Thousands,,6{separator}000.85\n"
            "CUST-77,Good Row,,6000.85\n"
        )
    code, document = _import_customers(tmp_path, capsys, content)
    message = _one_row_error(code, document, "bad_money")
    assert "thousands separator" in message
    if decimal_comma:
        assert "decimal comma" in message
    # The corrected example keeps the decimal point: following it
    # writes 6000.85, never the hundredfold 600085.
    assert "(6000.85)" in message
    assert "(600085)" not in message
    assert list(_customer_cents(tmp_path).values()) == [600085]


@pytest.mark.parametrize(
    ("depot", "bad_serial", "named", "cleaned", "extra"),
    [
        ("MAIN10", "SN10-\u00a0001", "non-breaking space", "SN10-001", True),
        ("MAIN10", "SN10-\u2009001", "thin space", "SN10-001", True),
        ("MAIN10", "SN10-\u202f001", "narrow non-breaking space", "SN10-001", True),
        (
            "MAIN12",
            "SN12-\U0001d7ce\U0001d7ce\U0001d7cf",
            "mathematical bold digit zero",
            "SN12-001",
            False,
        ),
        ("MAIN12", "\U0001d412\U0001d40d12-001", "mathematical bold capital s", "SN12-001", False),
        ("MAIN12", "SN12-\u055501", "Armenian", "SN12-001", False),
        ("MAIN12", "SN12-\u13be01", "Cherokee", "SN12-001", False),
        ("MAIN12", "SN12\u2010001", "hyphen (U+2010)", "SN12-001", False),
        ("MAIN12", "SN12\u2212001", "minus sign (U+2212)", "SN12-001", False),
        ("MAIN12", "SN12\u2013001", "en dash (U+2013)", "SN12-001", False),
        ("MAIN12", "SN12-\u09e6\u09e6\u09e7", "bengali digit", "SN12-001", False),
        ("MAIN12", "SN12-\u24ea\u24ea\u2460", "circled digit zero", "SN12-001", False),
        ("MAIN12", "SN12\t001", "tab", "SN12 001", False),
        ("MAIN13", "S\u0301N13-001", "combining", "SN13-001", False),
        ("MAIN13", "SN13\uff0e001", "fullwidth full stop", "SN13.001", False),
        ("MAIN14", "\ua731\u027414-001", "small-capital", "SN14-001", False),
        ("MAIN14", "\u13daN14-001", "Cherokee", "SN14-001", False),
    ],
    ids=[
        "nbsp",
        "thin-space",
        "narrow-nbsp",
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
        "combining-acute",
        "fullwidth-stop",
        "small-cap-sn",
        "cherokee-s",
    ],
)
def test_lookalike_serial_is_refused_named_not_a_second_asset(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    depot: str,
    bad_serial: str,
    named: str,
    cleaned: str,
    extra: bool,
) -> None:
    number = depot.removeprefix("MAIN")
    rows = (
        f"LIFT-{number},Lift,LIFTS,{depot},SN{number}-001,2500,10000,45000\n"
        f"LIFT-{number}X,Same Lift Again,LIFTS,{depot},{bad_serial},2500,10000,45000\n"
    )
    landed = {f"LIFT-{number}": f"SN{number}-001"}
    if extra:
        rows += f"LIFT-21,Spaced Serial Lift,LIFTS,{depot},SN{number} 002,2500,10000,45000\n"
        landed["LIFT-21"] = f"SN{number} 002"
    code, document = _import_assets(tmp_path, capsys, depot, rows)
    assert code == 1
    assert document["imported"] == len(landed)
    assert [(e["row"], e["code"]) for e in document["errors"]] == [(3, "bad_serial")]
    message = document["errors"][0]["message"]
    assert "serial" in message and named in message and cleaned in message
    # Hand total: the look-alike spelling never became a second asset.
    assert _landed(tmp_path, "SELECT code, serial FROM assets") == landed


@pytest.mark.parametrize(
    ("rows", "checks", "landed_names", "landed_cents"),
    [
        (
            "CUST-86,\u200b\u200b,,300.00\nCUST-87, \u2060 ,,100.00\nCUST-88,Nile Co,,200.00\n",
            [("name", "zero-width space"), ("name", "word joiner")],
            {"CUST-88": "Nile Co"},
            {"CUST-88": 20000},
        ),
        (
            # Two Arabic vowel marks with no letter under them, then
            # three tatweel elongation strokes and nothing else.
            "CUST-91,\u064b\u064c,,300.00\nCUST-92,\u0640\u0640\u0640,,100.00\n"
            "CUST-93,سَلْمَى حسن,,200.00\nCUST-94,3M Co,,50.00\n",
            [("name", "no letter or digit"), ("name", "no letter or digit", "tatweel")],
            {"CUST-93": "سَلْمَى حسن", "CUST-94": "3M Co"},
            {"CUST-93": 20000, "CUST-94": 5000},
        ),
    ],
    ids=["invisible-only", "mark-and-tatweel-only"],
)
def test_letterless_name_is_refused_as_missing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    rows: str,
    checks: list[tuple[str, ...]],
    landed_names: dict[str, str],
    landed_cents: dict[str, int],
) -> None:
    code, document = _import_customers(tmp_path, capsys, "code,name,contact,credit_limit\n" + rows)
    assert code == 1
    assert document["imported"] == len(landed_names)
    assert [(e["row"], e["code"]) for e in document["errors"]] == [(2, "blank"), (3, "blank")]
    messages = [e["message"] for e in document["errors"]]
    for words, message in zip(checks, messages, strict=True):
        for word in words:
            assert word in message.lower() if word.islower() else word in message
    if "CUST-91" in rows:
        assert "fathatan" in messages[0].lower() or "combining" in messages[0].lower()
    # Hand total: only the real names land.
    assert _customer_names(tmp_path) == landed_names
    assert _customer_cents(tmp_path) == landed_cents
    assert sum(landed_cents.values()) == sum(_customer_cents(tmp_path).values())


def test_homoglyph_and_repeated_space_serials_are_refused_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, document = _import_assets(
        tmp_path,
        capsys,
        "MAIN11",
        "LIFT-30,Lift,LIFTS,MAIN11,SN11-001,2500,10000,45000\n"
        # Cyrillic capital O (U+041E) where the plate reads 0: the
        # same plate spelled with a look-alike letter.
        "LIFT-30C,Same Lift Again,LIFTS,MAIN11,SN11-0\u041e1,2500,10000,45000\n"
        "LIFT-31,Spaced Serial Lift,LIFTS,MAIN11,SN11 002,2500,10000,45000\n"
        "LIFT-31C,Double Spaced Again,LIFTS,MAIN11,SN11  002,2500,10000,45000\n",
    )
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
    landed = _landed(tmp_path, "SELECT code, serial FROM assets")
    # Hand total: the first lift and the single-space serial only;
    # neither look-alike spelling became a second asset.
    assert landed == {"LIFT-30": "SN11-001", "LIFT-31": "SN11 002"}


def test_homoglyph_and_repeated_space_codes_are_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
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
    landed = _customer_cents(tmp_path)
    assert landed == {"DPO-1": 30000}


@pytest.mark.parametrize(
    ("rows", "errors", "checks", "good_code"),
    [
        (
            "EM12-7,null,,10.00\nEM12-8,N/A,,10.00\nEM12-9,None,,10.00\n"
            "AR12-6,Name\u2029Break,,10.00\nAR12-7,Name\u0000Null,,10.00\n",
            [(2, "blank"), (3, "blank"), (4, "blank"), (5, "bad_encoding"), (6, "bad_encoding")],
            [
                ("'null'", "placeholder"),
                ("'N/A'", "placeholder"),
                ("'None'", "placeholder"),
                ("paragraph separator", "U+2029"),
                ("U+0000",),
            ],
            "CUST-97",
        ),
        (
            "EM13-1,unknown,,10.00\nEM13-2,missing,,10.00\n"
            "EM13-3,(blank),,10.00\nEM13-4,غير معروف,,10.00\n",
            [(2, "blank"), (3, "blank"), (4, "blank"), (5, "blank")],
            [
                ("unknown", "placeholder"),
                ("missing", "placeholder"),
                ("(blank)", "placeholder"),
                ("غير معروف", "placeholder"),
            ],
            "CUST-103",
        ),
        (
            "".join(
                f"EM14-{index},{marker},,10.00\n"
                for index, marker in enumerate(
                    [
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
                    ],
                    start=1,
                )
            ),
            [(row, "blank") for row in range(2, 12)],
            [
                (marker, "placeholder")
                for marker in [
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
            ],
            "CUST-106",
        ),
    ],
    ids=["placeholder-and-control", "unknown-missing-blank-arabic", "more-placeholders"],
)
def test_placeholder_names_are_refused_as_missing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    rows: str,
    errors: list[tuple[int, str]],
    checks: list[tuple[str, ...]],
    good_code: str,
) -> None:
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\n" + rows + f"{good_code},Nile Co,,10.00\n",
    )
    assert code == 1
    assert document["imported"] == 1
    assert [(error["row"], error["code"]) for error in document["errors"]] == errors
    messages = [error["message"] for error in document["errors"]]
    for words, message in zip(checks, messages, strict=True):
        for word in words:
            assert word in message
    # Hand total: only the real name lands, at 10.00.
    assert _customer_cents(tmp_path) == {good_code: 1000}


@pytest.mark.parametrize(
    ("codec", "name", "good_code", "good_name", "marker"),
    [("cp720", "سعاد حسني البكري", "CUST-98", "نورهان سامي", "سعاد")]
    + [
        (c, "ريم حسن", "CUST-101", "هالة مصطفى النجار", "ريم")
        for c in ["cp864", "cp1250", "cp1251", "koi8_r", "cp866", "mac_cyrillic"]
    ]
    + [
        (c, "هالة مصطفى النجار", "CUST-104", "هالة مصطفى النجار", "هالة")
        for c in [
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
        ]
    ],
)
def test_codec_double_encoded_arabic_is_refused_named(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    codec: str,
    name: str,
    good_code: str,
    good_name: str,
    marker: str,
) -> None:
    garbled = name.encode().decode(codec)
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\n"
        f"AR12-5,{garbled},,734.56\n"
        f"{good_code},{good_name},,10.00\n",
    )
    message = _one_row_error(code, document, "bad_encoding")
    assert "double-encoded" in message and marker in message
    # Hand total: only the clean Arabic name lands, at 10.00.
    assert _customer_names(tmp_path) == {good_code: good_name}
    assert _customer_cents(tmp_path) == {good_code: 1000}


@pytest.mark.parametrize(
    ("content", "named", "not_named"),
    [
        (b"PK\x03\x04\x14\x00binary", "spreadsheet", ()),
        (b"%PDF-1.7\nbinary", "PDF", ()),
        (b"# exported by hand\ncode,name,contact,credit_limit\n", "comment line", ()),
        (b'code,name,contact,credit_limit\nCUST-1,"Nile Co,,300.00\n', "unclosed quoted field", ()),
        (
            b"code,name,contact,credit_limit\nCUST-1;Nile Co;;300.00\n",
            "mixes comma and semicolon",
            (),
        ),
        (
            b"code;name;contact;credit_limit\nCUST-1,Nile Co,,300.00\n",
            "mixes comma and semicolon",
            (),
        ),
        (bytes.fromhex("d0cf11e0a1b11ae1") + b"\x00" * 64, "OLE", ("delimited", "Windows-1256")),
        (b"{\\rtf1\\ansi code,name\\par MX13-R,RTF Name}", "RTF", ("delimited", "Windows-1256")),
        (
            b"<table><tr><td>code</td><td>name</td></tr></table>",
            "HTML",
            ("delimited", "Windows-1256"),
        ),
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 64, "PNG image", ("delimited", "Windows-1256")),
        (b"\x1f\x8b\x08\x00" + b"\x00" * 64, "gzip", ("delimited", "Windows-1256")),
        (b"SQLite format 3\x00" + b"\x00" * 84, "SQLite database", ("delimited", "Windows-1256")),
        (
            b'<?xml version="1.0"?><customers><customer><code>MX14-X</code></customer></customers>',
            "XML document",
            ("delimited", "Windows-1256"),
        ),
        (
            b"- code: MX14-Y\n  name: Yaml Name\n  credit_limit: 10.00\n",
            "YAML document",
            ("delimited", "Windows-1256"),
        ),
    ],
    ids=[
        "xlsx",
        "pdf",
        "comment",
        "unclosed-quote",
        "mixed-comma",
        "mixed-semicolon",
        "ole-xls",
        "rtf",
        "html",
        "png",
        "gzip",
        "sqlite",
        "xml",
        "yaml",
    ],
)
def test_binary_and_markup_files_are_named_for_what_they_are(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    content: bytes,
    named: str,
    not_named: tuple[str, ...],
) -> None:
    code, document = _import_customers(tmp_path, capsys, content)
    assert code == 2
    assert named in document["message"]
    for word in not_named:
        assert word not in document["message"]
    assert _customer_cents(tmp_path) == {}


@pytest.mark.parametrize(
    ("char", "named", "good_code"),
    [
        ("\u061c", "U+061C", "CUST-102"),
        ("\u00ad", "U+00AD", "CUST-102"),
        ("\u034f", "U+034F", "CUST-102"),
        ("\U000e0061", "U+E0061", "CUST-102"),
        ("\ufffe", "U+FFFE", "CUST-102"),
        ("\u200e", "U+200E", "CUST-102"),
        ("\u180e", "U+180E", "CUST-102"),
        ("\u2060", "U+2060", "CUST-105"),
        ("\u2064", "U+2064", "CUST-105"),
        ("\ufff9", "U+FFF9", "CUST-105"),
        ("\ufffb", "U+FFFB", "CUST-105"),
        ("\ufe0f", "U+FE0F", "CUST-105"),
        ("\U000e0100", "U+E0100", "CUST-105"),
        ("\u206a", "U+206A", "CUST-105"),
    ],
    ids=[
        "alm",
        "soft-hyphen",
        "cgj",
        "tag",
        "noncharacter",
        "lrm",
        "mvs",
        "word-joiner",
        "invisible-plus",
        "annotation-anchor",
        "annotation-terminator",
        "variation-selector-16",
        "variation-selector-17",
        "inhibit-symmetric-swapping",
    ],
)
def test_invisible_control_in_name_is_refused_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], char: str, named: str, good_code: str
) -> None:
    code, document = _import_customers(
        tmp_path,
        capsys,
        "code,name,contact,credit_limit\n"
        f"AR13-2,ريم{char} حسن,,733.33\n{good_code},ريم حسن,,10.00\n",
    )
    message = _one_row_error(code, document, "bad_encoding")
    assert named in message
    assert _customer_names(tmp_path) == {good_code: "ريم حسن"}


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
    tmp_path: Path, capsys: pytest.CaptureFixture[str], amount: str, named: str, corrected: str
) -> None:
    path = tmp_path / "customers.csv"
    path.write_text(
        "code;name;contact;credit_limit\n"
        f"MX14-1;Shape Amount;;{amount}\n"
        "CUST-107;Good Row;;300.00\n",
        encoding="utf-8",
    )
    code, document = run_cli_json(
        str(tmp_path / "kitward.db"), capsys, "import", "customers", str(path)
    )
    assert code == 1
    assert document["imported"] == 1
    assert [(error["row"], error["code"]) for error in document["errors"]] == [(2, "bad_money")]
    message = document["errors"][0]["message"]
    assert named in message and corrected in message
    assert "plain decimal amount" not in message
    landed = _customer_cents(tmp_path)
    # Hand total: only the good row lands, at 300.00.
    assert landed == {"CUST-107": 30000}
