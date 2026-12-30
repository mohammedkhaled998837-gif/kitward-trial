"""Exact asset-condition scoring from one asset's evidence."""

from __future__ import annotations

from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import score_band
from kitward.asset_report_support import two_decimals as present
from kitward.timeparse import parse_instant


def band(score: Fraction) -> str:
    return score_band(score, ("good", "fair", "poor", "critical"))


def score_at(
    asset: dict[str, Any],
    inspections: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    returned_lines: list[dict[str, Any]],
    photos: list[dict[str, Any]],
    moment: datetime,
    window_days: int,
) -> tuple[dict[str, Any], Fraction]:
    """One asset's condition entry and exact score at ``moment``."""
    start = moment - timedelta(days=window_days)

    def in_window(stamp: str) -> bool:
        return start < parse_instant(stamp) <= moment

    seen = [row for row in inspections if in_window(str(row["created_at"]))]
    fails = [row for row in seen if row["result"] == "fail"]
    latest = seen[-1] if seen else None
    if latest is None:
        inspection_deduction = Fraction(15)
    else:
        inspection_deduction = Fraction(30) if latest["result"] == "fail" else Fraction(0)
        inspection_deduction += Fraction(len(fails) * 15, len(seen))

    inspection_damage = sum(int(row["damage_cents"]) for row in seen)
    claim_damage = sum(
        int(row["assessed_cents"] if row["assessed_cents"] is not None else row["claimed_cents"])
        for row in claims
        if row["status"] != "rejected" and in_window(str(row["created_at"]))
    )
    damage_cents = max(inspection_damage, claim_damage)
    replacement_cents = int(asset["replacement_cents"])
    damage_ratio: Fraction | None = None
    if replacement_cents > 0:
        damage_ratio = Fraction(damage_cents * 100, replacement_cents)
        damage_deduction = min(Fraction(35), damage_ratio * 2)
    else:
        damage_deduction = Fraction(35) if damage_cents > 0 else Fraction(0)

    usable = [
        photo
        for photo in photos
        if photo["readable"]
        and parse_instant(str(photo["taken_at"])) <= moment
        and parse_instant(str(photo["registered_at"])) <= moment
    ]
    lines = [line for line in returned_lines if in_window(str(line["returned_at"]))]
    sides = 2 * len(lines)
    missing_sides = 0
    for line in lines:
        for kind in ("checkout", "return"):
            if not any(
                photo["rental_id"] == line["rental_id"] and photo["kind"] == kind
                for photo in usable
            ):
                missing_sides += 1
    photo_deduction = Fraction(missing_sides * 15, sides) if sides else Fraction(0)
    inspection_photos = [
        photo
        for photo in usable
        if photo["kind"] == "inspection" and start < parse_instant(str(photo["taken_at"]))
    ]
    if not inspection_photos:
        photo_deduction += 5

    score = max(
        Fraction(0),
        Fraction(100) - inspection_deduction - damage_deduction - photo_deduction,
    )
    reasons: list[str] = []
    if latest is None:
        reasons.append("no_recent_inspection")
    elif latest["result"] == "fail":
        reasons.append("latest_inspection_failed")
    if fails:
        reasons.append("inspection_failures_in_window")
    if damage_cents > 0:
        reasons.append("damage_in_window")
    if missing_sides:
        reasons.append("missing_condition_photos")
    if not inspection_photos:
        reasons.append("no_inspection_photo")
    entry = {
        "asset_code": asset["code"],
        "depot_code": asset["depot_code"],
        "category_code": asset["category_code"],
        "status": asset["status"],
        "condition_score": present(score),
        "band": band(score),
        "inspection_count": len(seen),
        "inspection_failures": len(fails),
        "latest_inspection_result": latest["result"] if latest else None,
        "latest_inspection_at": latest["created_at"] if latest else None,
        "inspection_deduction": present(inspection_deduction),
        "inspection_damage_cents": inspection_damage,
        "claim_damage_cents": claim_damage,
        "damage_cents": damage_cents,
        "replacement_cents": replacement_cents,
        "damage_ratio_percent": present(damage_ratio) if damage_ratio is not None else None,
        "damage_deduction": present(damage_deduction),
        "returned_lines": len(lines),
        "missing_photo_sides": missing_sides,
        "photo_sides": sides,
        "inspection_photos": len(inspection_photos),
        "photo_deduction": present(photo_deduction),
        "reasons": reasons,
    }
    return entry, score
