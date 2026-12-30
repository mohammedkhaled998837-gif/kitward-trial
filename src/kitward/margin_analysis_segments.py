"""Segment rows behind margin analysis.

The segment layer: per-category and per-depot margin rows built
from the revenue breakdown underneath, with write-offs carried on
the ``unattributed`` row and ranking by exact operating margin.
Validation, cohort loading and report assembly live in
``margin_analysis``; the exact figures live in
``margin_analysis_figures``.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.margin_analysis_figures import comparison, figures, percent

UNATTRIBUTED = "unattributed"


def segment_figures(
    source: Mapping[str, Any],
    maintenance: Mapping[str, int],
    writeoffs: int,
    code: str,
    target: int | None,
) -> dict[str, Any]:
    return figures(
        int(source.get("gross_cents", 0)),
        int(source.get("credits_cents", 0)),
        maintenance.get(code, 0),
        writeoffs if code == UNATTRIBUTED else 0,
        target,
    )


def rank_key(
    row: Mapping[str, Any], profit_key: str, code_key: str
) -> tuple[int, Fraction, int, str]:
    net = int(row["net_revenue_cents"])
    margin = Fraction(int(row[profit_key]), net) if net > 0 else Fraction(0)
    return (0 if net > 0 else 1, -margin, -int(row[profit_key]), str(row[code_key]))


def segment_rows(
    current_rows: list[dict[str, Any]],
    prior_rows: list[dict[str, Any]],
    *,
    code_key: str,
    current_maintenance: Mapping[str, int],
    prior_maintenance: Mapping[str, int],
    current_writeoffs: int,
    prior_writeoffs: int,
    fleet_delta: int,
    target: int | None,
) -> list[dict[str, Any]]:
    current_by = {str(row[code_key]): row for row in current_rows}
    prior_by = {str(row[code_key]): row for row in prior_rows}
    codes = list(current_by)
    if (current_writeoffs or prior_writeoffs) and UNATTRIBUTED not in codes:
        codes.append(UNATTRIBUTED)
    rows: list[dict[str, Any]] = []
    for code in codes:
        current, prior = current_by.get(code, {}), prior_by.get(code, {})
        current_figures = segment_figures(
            current, current_maintenance, current_writeoffs, code, target
        )
        prior_figures = segment_figures(prior, prior_maintenance, prior_writeoffs, code, target)
        compared = comparison(current_figures, prior_figures)
        row: dict[str, Any] = {
            code_key: code,
            "name": str(current.get("name", prior.get("name", "Unattributed"))),
            **current_figures,
            "charge_count": int(current.get("charge_count", 0)),
            "rental_count": int(current.get("rental_count", 0)),
            "prior_net_revenue_cents": prior_figures["net_revenue_cents"],
            "prior_operating_profit_cents": prior_figures["operating_profit_cents"],
            "prior_operating_margin_percent": prior_figures["operating_margin_percent"],
            **compared,
            "share_of_operating_change_percent": percent(
                int(compared["operating_profit_delta_cents"]), fleet_delta
            ),
        }
        if code_key == "depot_code":
            row["active"] = current.get("active", prior.get("active"))
        rows.append(row)
    rows.sort(key=lambda row: rank_key(row, "operating_profit_cents", code_key))
    for position, row in enumerate(rows, start=1):
        row["rank"] = position
    return rows
