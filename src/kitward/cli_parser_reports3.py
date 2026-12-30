"""Report command group for the CLI parser, third part.

Split from kitward.cli_parser_reports2 at the
asset-utilization-trend seam; called from
kitward.cli_parser_reports after the second part, so command
order and help output are unchanged. The booking, cancellation,
late, damage, maintenance and payment trend reports that follow
live in kitward.cli_parser_reports3_tail and are registered from
here in place; the fourth part lives in
kitward.cli_parser_reports4 and is registered from there in place.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime

from kitward.cli_parser_reports3_tail import register_report3_tail
from kitward.cli_parser_support import add_trend_pair

# (command, filters in help order, takes --life-years, takes --at)
_TRENDS: tuple[tuple[str, tuple[str, ...], bool, bool], ...] = (
    ("asset-utilization-trend", ("depot", "category"), False, False),
    ("customer-lifetime-trend", ("customer",), False, False),
    ("depot-revenue-trend", ("depot",), False, False),
    ("kit-utilization-trend", ("kit",), False, True),
    ("category-demand-trend", ("depot",), False, False),
    ("asset-revenue-trend", ("depot", "category"), False, False),
    ("customer-revenue-trend", ("customer",), False, False),
    ("depot-utilization-trend", ("depot", "category"), False, False),
    ("kit-revenue-trend", ("kit",), False, False),
    ("category-revenue-trend", ("category",), False, False),
    ("asset-profit-trend", ("depot", "category"), True, False),
    ("customer-profit-trend", ("customer",), True, False),
    ("depot-profit-trend", ("depot",), False, False),
    ("kit-profit-trend", ("kit",), True, False),
    ("category-profit-trend", ("category",), True, False),
    ("asset-demand-trend", ("depot", "category"), False, False),
    ("customer-demand-trend", ("customer", "depot", "category"), False, False),
    ("depot-demand-trend", ("category",), False, False),
    ("kit-demand-trend", ("kit",), False, False),
    ("category-utilization-trend", ("category", "depot"), False, False),
)


def register_report3(
    report: argparse._SubParsersAction[argparse.ArgumentParser],
    *,
    _instant: Callable[[str], datetime],
) -> None:
    for name, filters, life_years, at in _TRENDS:
        add_trend_pair(report, name, _instant, *filters, life_years=life_years, at=at)
    register_report3_tail(report, _instant=_instant)
