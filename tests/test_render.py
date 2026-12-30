from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone
from typing import Any

import pytest

from kitward.errors import ValidationError
from kitward.render import render_csv, render_json, render_table, render_text


def test_render_text_and_json_behaviour_is_unchanged() -> None:
    assert (
        render_text([{"code": "GEN-1", "fee_cents": 1250, "active": True, "note": None}])
        == "code=GEN-1  fee_cents=12.50  active=yes  note=-"
    )
    assert render_text([]) == "(none)"
    assert render_text({"a": 1, "rows": [{"b": 2}]}) == "a: 1\nrows:\n  b=2"
    assert render_json({"b": 1, "a": [2]}) == '{\n  "a": [\n    2\n  ],\n  "b": 1\n}'


def test_csv_columns_first_seen_with_money_companion() -> None:
    rows = [
        {"code": "GEN-1", "daily_rate_cents": 12500, "active": True, "note": None},
        {"code": "DRILL-1", "daily_rate_cents": -325, "active": False, "depot": "NORTH"},
    ]
    assert render_csv(rows) == (
        "code,daily_rate_cents,daily_rate,active,note,depot\n"
        "GEN-1,12500,125.00,true,,\n"
        "DRILL-1,-325,-3.25,false,,NORTH\n"
    )


def test_csv_money_companion_name_collision() -> None:
    assert render_csv([{"total": "x", "total_cents": 500}]) == (
        "total,total_cents,total_cents_amount\nx,500,5.00\n"
    )


def test_csv_no_companion_without_integer_cents() -> None:
    assert render_csv([{"fee_cents": None}, {"fee_cents": "n/a"}]) == 'fee_cents\n""\nn/a\n'
    assert render_csv([{"fee_cents": True}]) == "fee_cents\ntrue\n"


def test_csv_companion_cell_empty_when_cents_missing() -> None:
    assert render_csv([{"fee_cents": 100}, {"fee_cents": None}, {}]) == (
        "fee_cents,fee\n100,1.00\n,\n,\n"
    )


def test_csv_nested_values_are_json_cells() -> None:
    rows = [{"code": "KIT-1", "items": ("GEN-1", "DRILL-1"), "meta": {"b": 2, "a": 1}}]
    parsed = list(csv.DictReader(io.StringIO(render_csv(rows))))
    assert parsed[0]["code"] == "KIT-1"
    assert json.loads(parsed[0]["items"]) == ["GEN-1", "DRILL-1"]
    assert json.loads(parsed[0]["meta"]) == {"a": 1, "b": 2}


def test_csv_quoting_and_unicode() -> None:
    rows = [{"name": 'a,"b"\nc', "city": "أسيوط"}]
    assert render_csv(rows) == 'name,city\n"a,""b""\nc",أسيوط\n'
    parsed = list(csv.DictReader(io.StringIO(render_csv(rows))))
    assert parsed == [{"name": 'a,"b"\nc', "city": "أسيوط"}]


def test_csv_scalar_cells() -> None:
    moment = datetime(2026, 1, 10, 9, 30, tzinfo=timezone.utc)
    assert render_csv([{"ratio": 1.5, "at": moment, "count": 3}]) == (
        "ratio,at,count\n1.5,2026-01-10 09:30:00+00:00,3\n"
    )


def test_csv_empty_list_is_empty_string() -> None:
    assert render_csv([]) == ""


def test_table_aligned_with_numeric_money_column() -> None:
    rows = [
        {"code": "GEN-1", "daily_rate_cents": 12500, "active": True},
        {"code": "DRILL-1", "daily_rate_cents": 900, "active": False, "note": "due back\nfriday"},
    ]
    assert render_table(rows) == (
        "code     daily_rate_cents  active  note\n"
        "-------  ----------------  ------  ---------------\n"
        "GEN-1              125.00  yes     -\n"
        "DRILL-1              9.00  no      due back friday"
    )


def test_table_numeric_column_right_aligns_missing_too() -> None:
    assert render_table([{"qty": 2}, {"qty": None}, {"qty": 10}]) == "qty\n---\n  2\n  -\n 10"


def test_table_mixed_column_stays_left_aligned() -> None:
    assert render_table([{"v": 2}, {"v": "x"}]) == "v\n-\n2\nx"


def test_table_truncates_long_cells_and_headers() -> None:
    assert render_table([{"note": "abcdefghijklmnopqrstuvwxyz"}], max_width=10) == (
        "note\n----------\nabcdefghi…"
    )
    assert render_table([{"a_very_long_column_name": "x"}], max_width=8) == (
        "a_very_…\n--------\nx"
    )


def test_table_unicode_cells() -> None:
    expected = "city   code\n-----  ----\nأسيوط  ASY"
    assert render_table([{"city": "أسيوط", "code": "ASY"}]) == expected


def test_table_empty_list_matches_render_text() -> None:
    assert render_table([]) == "(none)"


@pytest.mark.parametrize("max_width", [3, 0, -1, "40", True, 4.5])
def test_table_refuses_bad_max_width(max_width: Any) -> None:
    with pytest.raises(ValidationError) as caught:
        render_table([{"a": 1}], max_width=max_width)
    assert caught.value.code == "bad_render_input"
    assert caught.value.exit_status == 2


@pytest.mark.parametrize(
    "result",
    [{"a": 1}, "text", 42, None, [1, 2], [{"a": 1}, "x"], [{1: "a"}]],
)
@pytest.mark.parametrize("render", [render_csv, render_table])
def test_tabular_renderers_refuse_non_row_results(result: Any, render: Any) -> None:
    with pytest.raises(ValidationError) as caught:
        render(result)
    assert caught.value.code == "bad_render_input"
    assert caught.value.exit_status == 2
