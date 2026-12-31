"""The /trend page: two dropdowns over the scoped trend reports.

Seeded through the screen itself, the way a clerk would: shop setup in
Africa/Cairo, one drill at 75.00 a day, a two-day booking checked
out. By hand: the rental charge is 2 x 7500 = 15000 cents, so the
asset revenue trend for the charge's month nets 15000.
"""

from __future__ import annotations

import ast
import re
import sqlite3
from calendar import monthrange
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import pytest

from kitward.trend_registry import METRICS, SCOPES, entry_for, registered
from kitward.webui import WebApp

HOST = "127.0.0.1:8767"
CAIRO = ZoneInfo("Africa/Cairo")
ROOT = Path(__file__).resolve().parents[1]


class Screen:
    """A WebApp plus the small browser habits this page needs."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.app = WebApp(str(db_path))

    def get(self, path: str) -> tuple[int, str]:
        return self.app.handle("GET", path, {"host": HOST}, b"")

    def post(self, action: str, fields: dict[str, str]) -> None:
        status, page = self.get("/")
        assert status == 200, page
        token = re.search(r'name="token" value="([^"]+)"', page)
        assert token is not None
        body = urlencode({"token": token.group(1), **fields}).encode()
        status, page = self.app.handle(
            "POST",
            action,
            {
                "host": HOST,
                "origin": f"http://{HOST}",
                "content-type": "application/x-www-form-urlencoded",
            },
            body,
        )
        assert status == 200, page
        assert 'role="alert"' not in page, page


def seeded(tmp_path: Path) -> tuple[Screen, str, str]:
    """The hand-calculated shop above; also its charge month's days."""
    screen = Screen(tmp_path / "kitward.db")
    screen.post(
        "/setup",
        {
            "name": "Harbor Hire",
            "timezone": "Africa/Cairo",
            "currency": "EGP",
            "tax_percent": "10",
            "terms_days": "14",
        },
    )
    screen.post("/depot", {"code": "MAIN", "name": "Main depot", "address": ""})
    screen.post("/category", {"code": "TOOLS", "name": "Power tools"})
    screen.post(
        "/asset",
        {
            "code": "DRILL-1",
            "name": "Rotary drill",
            "category_code": "TOOLS",
            "depot_code": "MAIN",
            "serial": "",
            "daily_rate": "75.00",
            "deposit": "100.00",
            "replacement": "450.00",
        },
    )
    screen.post(
        "/customer",
        {"code": "CUST-1", "name": "Harbor Build", "contact": "", "credit_limit": ""},
    )
    today = datetime.now(CAIRO).date()
    screen.post(
        "/booking",
        {
            "customer_code": "CUST-1",
            "asset_codes": "DRILL-1",
            "starts_on": today.isoformat(),
            "ends_on": (today + timedelta(days=2)).isoformat(),
            "note": "",
        },
    )
    screen.post(
        "/reservations/1/checkout",
        {
            "deposit_held": "100.00",
            "pickup_name": "",
            "at": datetime.now(CAIRO).strftime("%Y-%m-%dT%H:%M"),
        },
    )
    connection = sqlite3.connect(f"file:{screen.db_path}?mode=ro", uri=True)
    try:
        charged = connection.execute(
            "SELECT amount_cents, created_at FROM charges WHERE kind = 'rental'"
        ).fetchall()
    finally:
        connection.close()
    assert [row[0] for row in charged] == [15000]
    month = datetime.fromisoformat(charged[0][1].replace("Z", "+00:00")).astimezone(CAIRO)
    first = month.date().replace(day=1)
    last = first.replace(day=monthrange(first.year, first.month)[1])
    return screen, first.isoformat(), last.isoformat()


def trend(screen: Screen, **query: str) -> tuple[int, str]:
    return screen.get(f"/trend?{urlencode(query)}")


def test_trend_page_offers_metric_and_scope_dropdowns(tmp_path: Path) -> None:
    screen, _first, _last = seeded(tmp_path)
    status, page = screen.get("/trend")
    assert status == 200, page
    assert '<select name="metric">' in page
    assert '<select name="scope">' in page
    assert '<select name="view">' in page
    for metric in METRICS:
        assert f'value="{metric}"' in page
    for scope in SCOPES:
        assert f'value="{scope}"' in page
    assert 'value="utilization-weekly"' in page
    # Removed metrics are not offered.
    assert 'value="tax"' not in page
    assert 'value="working-capital"' not in page
    assert 'value="shop"' not in page
    assert 'name="starts_on"' in page
    assert 'name="ends_on"' in page
    # The rental day links here.
    _status, home = screen.get("/")
    assert 'href="/trend"' in home


def test_revenue_rows_show_the_hand_calculated_numbers(tmp_path: Path) -> None:
    screen, first, last = seeded(tmp_path)
    status, page = trend(
        screen, metric="revenue", scope="asset", view="rows", starts_on=first, ends_on=last
    )
    assert status == 200, page
    assert "Revenue trend by asset" in page
    assert "Africa/Cairo" in page
    assert "net_revenue_cents" in page
    assert "DRILL-1" in page
    assert ">15000<" in page
    # The report view is the summary alone, same figures, no rows table.
    status, page = trend(
        screen, metric="revenue", scope="asset", view="report", starts_on=first, ends_on=last
    )
    assert status == 200, page
    assert ">15000<" in page
    assert "<h3>Rows</h3>" not in page


def test_removed_metric_is_refused_with_the_ordinary_report(tmp_path: Path) -> None:
    screen, first, last = seeded(tmp_path)
    status, page = trend(
        screen, metric="tax", scope="asset", view="rows", starts_on=first, ends_on=last
    )
    assert status == 400, page
    assert "revenue, profit, utilization and damage" in page
    assert "report tax" in page


def test_weekly_utilization_renders(tmp_path: Path) -> None:
    screen, first, last = seeded(tmp_path)
    for metric, scope, title in (
        ("utilization-weekly", "category", "Utilization Weekly trend by category"),
        ("utilization-weekly", "kit", "Utilization Weekly trend by kit"),
    ):
        status, page = trend(
            screen, metric=metric, scope=scope, view="rows", starts_on=first, ends_on=last
        )
        assert status == 200, page
        assert title in page
        assert "<h3>Rows</h3>" in page
        assert 'role="alert"' not in page


def test_missing_combination_is_refused_by_name(tmp_path: Path) -> None:
    screen, first, last = seeded(tmp_path)
    status, page = trend(
        screen, metric="utilization", scope="customer", view="rows", starts_on=first, ends_on=last
    )
    assert status == 400, page
    assert "no trend report for metric" in page
    assert "utilization" in page
    assert "by scope" in page
    assert "customer" in page
    assert "utilization is available by: asset, category, depot" in page
    assert "<h3>Rows</h3>" not in page
    # Kit utilization is weekly: the monthly spelling is refused.
    status, page = trend(
        screen, metric="utilization", scope="kit", view="rows", starts_on=first, ends_on=last
    )
    assert status == 400, page
    assert "utilization is available by: asset, category, depot" in page
    status, page = trend(
        screen, metric="nope", scope="asset", view="rows", starts_on=first, ends_on=last
    )
    assert status == 400, page
    assert "&#x27;nope&#x27;" in page or "'nope'" in page
    # User text in a refusal is escaped, never markup.
    status, page = trend(
        screen,
        metric="<script>alert(1)</script>",
        scope="asset",
        view="rows",
        starts_on=first,
        ends_on=last,
    )
    assert status == 400, page
    assert "&lt;script&gt;" in page
    assert "<script>alert(1)</script>" not in page


def test_strict_mode_asks_for_a_read_permission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    screen, first, last = seeded(tmp_path)
    monkeypatch.setenv("KITWARD_REQUIRE_OPERATOR", "1")
    status, page = trend(
        screen, metric="revenue", scope="asset", view="rows", starts_on=first, ends_on=last
    )
    assert status >= 400, page
    assert "counter" in page
    assert ">15000<" not in page


def test_registry_names_a_real_report_and_rows_for_every_pair() -> None:
    """20/20 pairs, each naming functions that exist in its module."""
    pairs = registered()
    assert len(pairs) == 20
    assert ("utilization-weekly", "kit") in pairs
    assert ("utilization-weekly", "category") in pairs
    assert ("utilization-weekly", "kit") in pairs
    assert ("utilization", "kit") not in pairs
    for metric, scope in pairs:
        entry = entry_for(metric, scope)
        source = (ROOT / "src" / "kitward" / (entry.module.replace(".", "/") + ".py")).read_text(
            encoding="utf-8"
        )
        defined: set[str] = set()
        for node in ast.parse(source).body:
            if isinstance(node, ast.FunctionDef):
                defined.add(node.name)
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    for name in ast.walk(target):
                        if isinstance(name, ast.Name):
                            defined.add(name.id)
        assert entry.report in defined, entry
        assert entry.rows in defined, entry
