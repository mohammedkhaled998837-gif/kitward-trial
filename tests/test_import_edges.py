"""Import edge cases: hostile values, huge inputs and round trips.

Split from test_reports_io.py; the seeded fixture and its world stay
there and are imported so the seeding is defined exactly once.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kitward.errors import ValidationError
from kitward.importing import import_records, parse_import_text
from kitward.store import Store
from kitward.transfer_io import export_csv, export_records
from test_reports_io import NOW, seeded

__all__ = ["seeded"]


def test_import_huge_numbers_are_row_errors_not_crashes(seeded: Store, actor: str) -> None:
    huge = 10**30
    result = import_records(
        seeded,
        actor,
        "customers",
        [
            {"code": "HUGE-CREDIT", "name": "Huge", "credit_limit_cents": huge},
            {"code": "HUGE-ID", "name": "Huge id", "id": huge},
            {"code": "FINE", "name": "Fine", "credit_limit_cents": 100},
        ],
    )
    assert result["imported"] == 1
    assert [(error["row"], error["code"]) for error in result["errors"]] == [
        (1, "bad_money"),
        (2, "bad_int"),
    ]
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
            {**base, "code": "HUGE-RATE", "daily_rate_cents": huge},
            {**base, "code": "HUGE-METER", "meter_hours": huge},
            {**base, "code": "HUGE-INTERVAL", "service_interval_hours": huge},
            {**base, "code": "FINE-1"},
        ],
    )
    assert result["imported"] == 1
    assert [(error["row"], error["code"]) for error in result["errors"]] == [
        (1, "bad_money"),
        (2, "bad_int"),
        (3, "bad_int"),
    ]


def test_parse_import_text_huge_digit_count_is_row_error(seeded: Store, actor: str) -> None:
    digits = "9" * 5000
    records = parse_import_text(
        f"code,name,credit_limit_cents\nBIG,Big,{digits}\nSMALL,Small,100\n", "csv"
    )
    result = import_records(seeded, actor, "customers", records)
    assert result["imported"] == 1
    assert [(error["row"], error["code"]) for error in result["errors"]] == [(1, "bad_money")]


def test_import_refuses_unbounded_row_counts(seeded: Store, actor: str) -> None:
    records = [{"code": f"C-{index}", "name": "Bulk"} for index in range(10_001)]
    with pytest.raises(ValidationError) as raised:
        import_records(seeded, actor, "customers", records)
    assert raised.value.code == "too_many_rows"
    assert len(export_records(seeded, "customers")) == 3
    text = "code,name\n" + "".join(f"C-{index},Bulk\n" for index in range(10_001))
    with pytest.raises(ValidationError) as raised:
        parse_import_text(text, "csv")
    assert raised.value.code == "too_many_rows"


def test_absurd_table_and_format_inputs_are_typed(seeded: Store, actor: str) -> None:
    huge = 10**5000
    for bad_table in (huge, ["assets"], None):
        with pytest.raises(ValidationError) as raised:
            export_records(seeded, bad_table)  # type: ignore[arg-type]
        assert raised.value.code == "unknown_table"
        with pytest.raises(ValidationError) as raised:
            import_records(seeded, actor, bad_table, [])  # type: ignore[arg-type]
        assert raised.value.code == "not_importable"
    with pytest.raises(ValidationError) as raised:
        parse_import_text("[]", huge)  # type: ignore[arg-type]
    assert raised.value.code == "bad_import_format"


def test_import_absurd_row_values_are_row_errors_not_crashes(seeded: Store, actor: str) -> None:
    huge = 10**5000
    result = import_records(
        seeded,
        actor,
        "customers",
        [
            {
                "code": "BLOCKED-HUGE",
                "name": "Huge",
                "credit_limit_cents": 0,
                "blocked": huge,
            },
            {"code": "CREDIT-NEG-HUGE", "name": "Huge", "credit_limit_cents": -huge},
            {"code": "CREDIT-LIST", "name": "List", "credit_limit_cents": [huge]},
            {"code": "UNKNOWN-KEY", "name": "Keys", 1: "x", "surprise": "y"},
            {"code": "FINE", "name": "Fine", "credit_limit_cents": 0},
        ],
    )
    assert result["imported"] == 1
    assert [(error["row"], error["code"]) for error in result["errors"]] == [
        (1, "bad_flag"),
        (2, "bad_money"),
        (3, "bad_money"),
        (4, "unknown_field"),
    ]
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
            {**base, "code": "STATUS-HUGE", "status": huge},
            {**base, "code": "METER-LIST", "meter_hours": [huge]},
            {**base, "code": "FINE-1"},
        ],
    )
    assert result["imported"] == 1
    assert [(error["row"], error["code"]) for error in result["errors"]] == [
        (1, "bad_choice"),
        (2, "bad_int"),
    ]


def test_parse_import_text_bom_and_nonstandard_json() -> None:
    assert parse_import_text("\ufeffcode,name\nBOM-1,Bom Customer\n", "csv") == [
        {"code": "BOM-1", "name": "Bom Customer"}
    ]
    assert parse_import_text('\ufeff[{"code": "BOM-2", "name": "Bom"}]', "json") == [
        {"code": "BOM-2", "name": "Bom"}
    ]
    for text in (
        '[{"code": "NAN", "name": "Nan", "credit_limit_cents": NaN}]',
        '[{"code": "INF", "name": "Inf", "credit_limit_cents": Infinity}]',
        "[" * 100_000 + "]" * 100_000,
    ):
        with pytest.raises(ValidationError) as raised:
            parse_import_text(text, "json")
        assert raised.value.code == "bad_import"


def test_csv_apostrophe_formula_round_trip(seeded: Store, tmp_path: Path) -> None:
    with seeded.transaction() as conn:
        conn.executemany(
            "INSERT INTO customers(code, name, contact, credit_limit_cents, created_at) "
            "VALUES (?, ?, ?, 0, ?)",
            [
                ("APOS-1", "'=2+5", "''@SUM(A1:A9)", NOW),
                # A tab inside a name is a refused control character on
                # import, so the seeded row uses a space: the apostrophe
                # plus formula shape is what must round-trip, and only
                # storable names can be seeded for that.
                ("APOS-2", "' =2+5", "'  -2+5", NOW),
                ("APOS-3", "'ordinary", "''ordinary", NOW),
            ],
        )
    text = export_csv(seeded, "customers")
    with Store.open(tmp_path / "fresh.db") as fresh:
        records = parse_import_text(text, "csv")
        assert import_records(fresh, "tester", "customers", records)["errors"] == []
        assert export_records(fresh, "customers") == export_records(seeded, "customers")


def test_import_asset_registry_limits_and_fractional_created_at(seeded: Store, actor: str) -> None:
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
            {**base, "code": "SERIAL-LONG", "serial": "x" * 121},
            {**base, "code": "METER-BACKWARD", "meter_hours": 10, "last_service_meter": 999},
            {**base, "code": "SERIAL-OK", "serial": "x" * 120},
        ],
    )
    assert result["imported"] == 1
    assert [(error["row"], error["code"]) for error in result["errors"]] == [
        (1, "too_long"),
        (2, "bad_meter"),
    ]
    result = import_records(
        seeded,
        actor,
        "customers",
        [
            {
                "code": "FRACTIONAL",
                "name": "Fractional",
                "credit_limit_cents": 0,
                "created_at": "2026-01-01T00:00:00.999Z",
            },
            {
                "code": "WHOLE",
                "name": "Whole",
                "credit_limit_cents": 0,
                "created_at": "2026-01-01T00:00:00Z",
            },
        ],
    )
    assert result["imported"] == 1
    assert [(error["row"], error["code"]) for error in result["errors"]] == [(1, "bad_time")]


def test_import_csv_header_errors_are_typed() -> None:
    # A header field past the csv module's field-size limit must be
    # a typed refusal like data-row CSV errors, not a raw csv.Error
    # escaping the parser.
    for text in ("x" * 200_000 + ",name\nA,B\n",):
        with pytest.raises(ValidationError) as raised:
            parse_import_text(text, "csv")
        assert raised.value.code == "bad_import"


def test_import_json_duplicate_keys_are_refused() -> None:
    # Duplicate keys in one object are ambiguous input: silently
    # keeping the last value would import a different row than the
    # file appears to describe.
    with pytest.raises(ValidationError) as raised:
        parse_import_text('[{"code": "FIRST", "code": "SECOND", "name": "Dup"}]', "json")
    assert raised.value.code == "bad_import"


def test_import_asset_falsy_status_is_not_silently_available(seeded: Store, actor: str) -> None:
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
            {**base, "code": "STATUS-ZERO", "status": 0},
            {**base, "code": "STATUS-FALSE", "status": False},
            {**base, "code": "STATUS-OK", "status": "maintenance"},
        ],
    )
    assert result["imported"] == 1
    assert [(error["row"], error["code"]) for error in result["errors"]] == [
        (1, "bad_choice"),
        (2, "bad_choice"),
    ]
