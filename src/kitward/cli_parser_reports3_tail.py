"""Report command group for the CLI parser, third part tail.

Split from kitward.cli_parser_reports3 at the asset-booking-trend
seam; called from there in place, so command order and help output
are unchanged. The fourth part lives in
kitward.cli_parser_reports4 and is registered from here in place.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime

from kitward.cli_parser_reports4 import register_report4
from kitward.cli_parser_support import add_trend_pair

# (command, filters in help order)
_TRENDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("asset-booking-trend", ("depot", "category")),
    ("customer-booking-trend", ("customer", "depot", "category")),
    ("depot-booking-trend", ("category",)),
    ("kit-booking-trend", ("kit",)),
    ("category-booking-trend", ("depot",)),
    ("asset-cancellation-trend", ("depot", "category")),
    ("customer-cancellation-trend", ("customer", "depot", "category")),
    ("depot-cancellation-trend", ("category",)),
    ("kit-cancellation-trend", ("kit",)),
    ("category-cancellation-trend", ("depot",)),
    ("asset-late-trend", ("depot", "category")),
    ("customer-late-trend", ("customer", "depot", "category")),
    ("depot-late-trend", ("category",)),
    ("kit-late-trend", ("kit",)),
    ("category-late-trend", ("depot",)),
    ("asset-damage-trend", ("depot", "category")),
    ("customer-damage-trend", ("customer", "depot", "category")),
    ("depot-damage-trend", ("category",)),
    ("kit-damage-trend", ("kit",)),
    ("category-damage-trend", ("depot",)),
    ("asset-maintenance-trend", ("depot", "category")),
    ("depot-maintenance-trend", ("category",)),
    ("customer-maintenance-trend", ("customer", "depot", "category")),
    ("kit-maintenance-trend", ("kit",)),
    ("category-maintenance-trend", ("depot",)),
    ("asset-payment-trend", ("depot", "category")),
    ("customer-payment-trend", ("customer", "depot", "category")),
    ("depot-payment-trend", ("depot", "category")),
    ("category-payment-trend", ("category", "depot")),
    ("kit-payment-trend", ("kit",)),
)


def register_report3_tail(
    report: argparse._SubParsersAction[argparse.ArgumentParser],
    *,
    _instant: Callable[[str], datetime],
) -> None:
    for name, filters in _TRENDS:
        add_trend_pair(report, name, _instant, *filters)
    register_report4(report, _instant=_instant)
    disposals = report.add_parser("disposals")
    disposals.add_argument("--from", dest="starts_at", type=_instant, default=None)
    disposals.add_argument("--to", dest="ends_at", type=_instant, default=None)
