# fmt: off
"""Deep property tests for seasonality indices, exact-model throughout."""
# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
from __future__ import annotations  # noqa: I001
import random
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any
import pytest
from conftest import (
    BrokenTz, OffsetlessTz, WideTz, insert_asset, insert_category, insert_charge,
    insert_customer, insert_depot, insert_reservation, insert_returned_rental,
    raises_code, run_cli_json,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.seasonality import seasonality_report, seasonality_rows
from kitward.store import Store
UTC = timezone.utc
DAY = 86400
MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
def dt(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")
def rounded(value: Fraction) -> float:
    quotient = Decimal(value.numerator) / Decimal(value.denominator)
    return float(quotient.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
# asset code -> (depot, category); EAST and EMPTYCAT hold no assets
ASSETS = {"GEN-1": ("NORTH", "POWER"), "GEN-2": ("NORTH", "LIFT"),
          "SAW-1": ("SOUTH", "LIFT"), "gen-1": ("NORTH", "POWER"),
          "OLD-1": ("SOUTH", "POWER")}
# (codes, status, starts, ends, rental id or None)
BOOKINGS = [
    (("GEN-1",), "fulfilled", "2025-12-30T12:00:00Z", "2026-01-03T12:00:00Z", 101),
    (("GEN-1", "SAW-1"), "fulfilled", "2026-01-10T00:00:00Z", "2026-01-20T00:00:00Z", 102),
    (("GEN-2",), "fulfilled", "2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z", 103),
    (("SAW-1",), "fulfilled", "2026-02-14T06:00:00Z", "2026-02-16T18:00:00Z", 104),
    (("gen-1",), "fulfilled", "2026-03-05T00:00:00Z", "2026-03-12T00:00:00Z", 105),
    (("OLD-1",), "fulfilled", "2026-03-01T00:00:00Z", "2026-04-01T00:00:00Z", 106),
    ((), "fulfilled", "2026-01-15T00:00:00Z", "2026-01-16T00:00:00Z", 90),
    (("GEN-1",), "confirmed", "2026-01-15T00:00:00Z", "2026-01-25T00:00:00Z", None),
    (("GEN-1",), "confirmed", "2026-01-25T00:00:00Z", "2026-01-27T00:00:00Z", None),
    (("SAW-1",), "draft", "2026-01-05T00:00:00Z", "2026-01-25T00:00:00Z", None),
    (("SAW-1",), "cancelled", "2026-02-01T00:00:00Z", "2026-02-21T00:00:00Z", None),
    (("GEN-2",), "expired", "2026-03-01T00:00:00Z", "2026-03-20T00:00:00Z", None),
    (("GEN-2",), "confirmed", "2026-06-01T00:00:00Z", "2026-06-08T00:00:00Z", None),
    (("SAW-1",), "confirmed", "2026-07-01T00:00:00Z", "2026-07-01T01:00:00Z", None),
    (("GEN-1",), "confirmed", "2026-12-24T00:00:00Z", "2027-01-02T00:00:00Z", None),
]
# (rental id, kind, cents, created)
CHARGES = [
    (101, "rental", 100001, "2025-12-31T23:59:59Z"), (101, "damage", -1, "2026-01-01T00:00:00Z"),
    (102, "rental", 10001, "2026-01-11T00:00:00Z"), (102, "damage", -1001, "2026-01-12T00:00:00Z"),
    (103, "rental", 280000, "2026-02-10T00:00:00Z"),
    (103, "other", -300000, "2026-02-20T00:00:00Z"),
    (104, "rental", 9999, "2026-02-15T00:00:00Z"), (105, "rental", 12345, "2026-03-06T00:00:00Z"),
    (106, "rental", 31000, "2026-03-15T00:00:00Z"), (90, "other", 777, "2026-01-15T00:00:00Z"),
    (103, "cleaning", 0, "2026-03-01T00:00:00Z"),
]
def _seed(store: Store) -> None:
    depots = {code: insert_depot(store, code, active=0 if code == "SOUTH" else 1)
              for code in ("NORTH", "SOUTH", "EAST")}
    categories = {code: insert_category(store, code) for code in ("POWER", "LIFT", "EMPTYCAT")}
    customer = insert_customer(store, "CUST-1")
    ids = {code: insert_asset(store, code, depots[depot], categories[category],
                              status="retired" if code == "OLD-1" else "available")
           for code, (depot, category) in ASSETS.items()}
    for codes, status, starts, ends, rental_id in BOOKINGS:
        if rental_id is not None:
            insert_returned_rental(store, rental_id, customer, [ids[code] for code in codes],
                                   checked_out_at=starts, due_at=ends, deposit_held_cents=0)
        else:
            insert_reservation(store, customer, [(ids[code], 10000) for code in codes],
                               starts_at=starts, ends_at=ends, status=status, quoted_cents=1000)
    for rental_id, kind, cents, at in CHARGES:
        insert_charge(store, rental_id, kind, cents, at)
def _day_parts(starts: datetime, ends: datetime) -> list[tuple[datetime, int]]:
    parts, day = [], starts.replace(hour=0, minute=0, second=0)
    while day < ends:
        low, high = max(starts, day), min(ends, day + timedelta(days=1))
        if low < high:
            parts.append((low, int((high - low).total_seconds())))
        day += timedelta(days=1)
    return parts
def _model(starts: datetime, ends: datetime, category: str | None = None,
           depot: str | None = None, assets: dict[str, tuple[str, str]] | None = None,
           bookings: list[Any] | None = None, charges: list[Any] | None = None) -> dict[str, Any]:
    assets = ASSETS if assets is None else assets
    bookings = BOOKINGS if bookings is None else bookings
    charges = CHARGES if charges is None else charges
    def matches(code: str) -> bool:
        home, kind = assets[code]
        return (category is None or kind == category) and (depot is None or home == depot)
    exposure = ([0] * 12, [0] * 7)
    booked = ([0] * 12, [0] * 7)
    revenue = ([0] * 12, [0] * 7)
    for moment, seconds in _day_parts(starts, ends):
        exposure[0][moment.month - 1] += seconds
        exposure[1][moment.weekday()] += seconds
    per_asset: dict[str, list[tuple[datetime, datetime]]] = {}
    for codes, status, begin, finish, _rental in bookings:
        if status not in ("confirmed", "fulfilled"):
            continue
        for code in codes:
            if matches(code):
                clipped = (max(dt(begin), starts), min(dt(finish), ends))
                per_asset.setdefault(code, []).append(clipped)
    for intervals in per_asset.values():
        merged: list[list[datetime]] = []
        for begin, finish in sorted(intervals):
            if begin >= finish:
                continue
            if merged and begin <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], finish)
            else:
                merged.append([begin, finish])
        for begin, finish in merged:
            for moment, seconds in _day_parts(begin, finish):
                booked[0][moment.month - 1] += seconds
                booked[1][moment.weekday()] += seconds
    lines_of = {rental: sorted(codes, key=lambda code: (assets[code][0], code))
                for codes, _s, _b, _e, rental in bookings if rental is not None}
    for rental, _kind, cents, at in charges:
        moment = dt(at)
        if not starts <= moment < ends:
            continue
        if category is None and depot is None:
            shares = [cents]
        else:
            lines = lines_of.get(rental, [])
            if not lines:
                continue
            share = abs(cents) // len(lines) * (1 if cents >= 0 else -1)
            shares = [share + (cents - share * len(lines) if pos == 0 else 0)
                      for pos in range(len(lines))]
            shares = [value for code, value in zip(lines, shares, strict=True) if matches(code)]
        for value in shares:
            revenue[0][moment.month - 1] += value
            revenue[1][moment.weekday()] += value
    window = int((ends - starts).total_seconds())
    total_booked, total_revenue = sum(booked[0]), sum(revenue[0])
    def rows(names: list[str], key: str, slot: int) -> list[dict[str, Any]]:
        out = []
        for pos, name in enumerate(names):
            def share(part: int, total: int) -> float | None:
                return None if total <= 0 else rounded(Fraction(part * 100, total))
            def index(part: int, total: int, pos: int = pos) -> float | None:
                if exposure[slot][pos] <= 0 or total <= 0:
                    return None
                return rounded(Fraction(part * window * 100, exposure[slot][pos] * total))
            out.append({key: pos + 1 if key == "month" else pos, "name": name,
                        "exposure_seconds": exposure[slot][pos],
                        "exposure_days": rounded(Fraction(exposure[slot][pos], DAY)),
                        "booked_seconds": booked[slot][pos],
                        "booked_share_percent": share(booked[slot][pos], total_booked),
                        "booked_index": index(booked[slot][pos], total_booked),
                        "revenue_cents": revenue[slot][pos],
                        "revenue_share_percent": share(revenue[slot][pos], total_revenue),
                        "revenue_index": index(revenue[slot][pos], total_revenue)})
        return out
    def peak_trough(entries: list[dict[str, Any]]) -> tuple[str | None, str | None]:
        exposed = [row for row in entries if row["exposure_seconds"] > 0]
        if not exposed or sum(row["booked_seconds"] for row in exposed) <= 0:
            return None, None
        rates = [(Fraction(row["booked_seconds"], row["exposure_seconds"]), row["name"])
                 for row in exposed]
        return max(rates, key=lambda item: item[0])[1], min(rates, key=lambda item: item[0])[1]
    months, weekdays = rows(MONTHS, "month", 0), rows(WEEKDAYS, "weekday", 1)
    peak_month, trough_month = peak_trough(months)
    peak_weekday, trough_weekday = peak_trough(weekdays)
    return {"starts_at": stamp(starts), "ends_at": stamp(ends), "category_code": category,
            "depot_code": depot, "window_seconds": window, "months": months, "weekdays": weekdays,
            "peak_month": peak_month, "trough_month": trough_month,
            "peak_weekday": peak_weekday, "trough_weekday": trough_weekday,
            "totals": {"booked_seconds": total_booked, "revenue_cents": total_revenue,
                       "booked_seconds_per_day": rounded(Fraction(total_booked * DAY, window)),
                       "revenue_cents_per_day": rounded(Fraction(total_revenue * DAY, window))}}
def _audit(store: Store) -> int:
    row = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert row is not None
    return int(row["n"])
def test_seeded_sweep_exact_model(store: Store) -> None:
    _seed(store)
    audit = _audit(store)
    rng, seen = random.Random(20261227), Counter()
    base = dt("2025-12-01T00:00:00Z")
    for _ in range(160):
        starts = base + timedelta(days=rng.randrange(0, 240), seconds=rng.randrange(0, DAY))
        ends = starts + timedelta(seconds=rng.choice([1, 3600, DAY, 7 * DAY, 40 * DAY, 180 * DAY])
                                  + rng.randrange(0, DAY))
        category = rng.choice([None, None, "POWER", "LIFT", "EMPTYCAT"])
        depot = rng.choice([None, None, "NORTH", "SOUTH", "EAST"])
        report = seasonality_report(store, stamp(starts), stamp(ends),
                                    category_code=category, depot_code=depot)
        assert report == _model(starts, ends, category, depot)
        seen["filtered"] += category is not None or depot is not None
        seen["untouched"] += any(row["exposure_seconds"] == 0 for row in report["months"])
        seen["negative_revenue"] += report["totals"]["revenue_cents"] < 0
        seen["zero_booked"] += report["totals"]["booked_seconds"] == 0
        seen["peak"] += report["peak_month"] is not None
        seen["index_none"] += any(row["revenue_index"] is None for row in report["months"])
    assert seen["filtered"] >= 50 and seen["untouched"] >= 50 and seen["peak"] >= 50
    assert seen["negative_revenue"] >= 3 and seen["zero_booked"] >= 3 and seen["index_none"] >= 50
    assert _audit(store) == audit
def test_boundaries_ties_and_negative_totals(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    gen = insert_asset(store, "GEN-1", north, power)
    # Full January and February at equal daily rate; one March hour is the trough.
    insert_reservation(store, customer, [(gen, 100)], starts_at="2026-01-01T00:00:00Z",
                       ends_at="2026-03-01T00:00:00Z", quoted_cents=1)
    insert_reservation(store, customer, [(gen, 100)], starts_at="2026-02-01T00:00:00Z",
                       ends_at="2026-02-15T00:00:00Z", quoted_cents=1)  # overlap merges
    insert_reservation(store, customer, [(gen, 100)], starts_at="2026-03-01T00:00:00Z",
                       ends_at="2026-03-01T01:00:00Z", quoted_cents=1)  # touching, March hour
    insert_returned_rental(store, 7, customer, [gen], checked_out_at="2026-03-10T00:00:00Z",
                           due_at="2026-03-11T00:00:00Z", deposit_held_cents=0)
    insert_charge(store, 7, "rental", 1, "2026-01-01T00:00:00Z")       # at start: in
    insert_charge(store, 7, "rental", 799, "2026-02-01T00:00:00Z")
    insert_charge(store, 7, "rental", 5000, "2026-04-01T00:00:00Z")    # at end: out
    report = seasonality_report(store, "2026-01-01T00:00:00Z", "2026-04-01T00:00:00Z")
    months = {row["name"]: row for row in report["months"]}
    assert months["January"]["booked_seconds"] == 31 * DAY
    assert months["February"]["booked_seconds"] == 28 * DAY
    assert months["March"]["booked_seconds"] == 3600 + DAY
    assert report["peak_month"] == "January"   # exact-rate tie to the earliest
    assert report["trough_month"] == "March"
    assert months["January"]["revenue_share_percent"] == 0.13  # 1/800 half-up tie
    assert months["April"]["exposure_seconds"] == 0 and months["April"]["booked_index"] is None
    # Negative revenue total: shares and indices are None, cents stay exact.
    insert_charge(store, 7, "damage", -2000, "2026-03-20T00:00:00Z")
    report = seasonality_report(store, "2026-01-01T00:00:00Z", "2026-04-01T00:00:00Z")
    assert report["totals"]["revenue_cents"] == -1200
    assert all(row["revenue_share_percent"] is None for row in report["months"])
    assert all(row["revenue_index"] is None for row in report["weekdays"])
    assert report["totals"]["revenue_cents_per_day"] == -13.33
    # A window with revenue but no bookings names no peak.
    report = seasonality_report(store, "2026-05-01T00:00:00Z", "2026-06-01T00:00:00Z")
    assert report["peak_month"] is None and report["trough_weekday"] is None
    # Three exposed hours: exposure_days rounds 0.125 up to 0.13.
    report = seasonality_report(store, "2026-01-01T00:00:00Z", "2026-01-01T03:00:00Z")
    assert report["months"][0]["exposure_days"] == 0.13
    assert report["months"][0]["booked_index"] == 100.0
def test_validation_precedence_and_boundaries(store: Store) -> None:
    _seed(store)
    start, end = "2026-01-01T00:00:00Z", "2026-04-01T00:00:00Z"
    cases = [
        (("garbage", "also-bad"), {}, "bad_time", "starts_at"),
        ((start, "garbage"), {}, "bad_time", "ends_at"),
        ((end, start), {"category_code": "NOPE"}, "bad_window", None),
        ((start, start), {}, "bad_window", None),
        (("2026-01-01T00:00:00.500Z", end), {}, "bad_time", "starts_at"),
        ((start, "2026-04-01T00:00:00.000Z"), {}, "bad_time", "ends_at"),
        (("2026-01-01T00:00:00", end), {}, "bad_time", None),
        (("2026-01-01", end), {}, "bad_time", None),
        (("", end), {}, "bad_time", None),
        ((123, end), {}, "bad_time", None),
        ((None, end), {}, "bad_time", None),
        ((datetime(2026, 1, 1), end), {}, "bad_time", None),
        ((datetime(2026, 1, 1, 0, 0, 0, 500000, tzinfo=UTC), end), {}, "bad_time", None),
        ((datetime(2026, 1, 1, tzinfo=OffsetlessTz()), end), {}, "bad_time", None),
        ((datetime(2026, 1, 1, tzinfo=BrokenTz()), end), {}, "bad_time", None),
        ((datetime(2026, 1, 1, tzinfo=WideTz()), end), {}, "bad_time", None),
        (("x" * 5000, end), {}, "bad_time", None),
        ((start, "x" * 5000), {}, "bad_time", None),
        ((start, end), {"category_code": "bad code"}, "bad_code", None),
        ((start, end), {"category_code": ""}, "blank", None),
        ((start, end), {"category_code": "x" * 65}, "too_long", None),
        ((start, end), {"depot_code": "bad code"}, "bad_code", None),
    ]
    for bounds, filters, code, field in cases:
        with pytest.raises(ValidationError) as caught:
            seasonality_report(store, bounds[0], bounds[1], **filters)  # type: ignore[arg-type]
        assert caught.value.code == code, (bounds, filters)
        assert len(str(caught.value)) < 300
        if field is not None:
            assert field in str(caught.value)
    with raises_code(NotFoundError, "category_not_found"):  # category judged before depot
        seasonality_report(store, start, end, category_code="NOPE", depot_code="ALSO-NOPE")
    with raises_code(NotFoundError, "depot_not_found"):
        seasonality_report(store, start, end, category_code="POWER", depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):  # codes are case-sensitive
        seasonality_report(store, start, end, category_code="power")
    padded = seasonality_report(store, start, end, category_code=" POWER ", depot_code=" NORTH ")
    assert padded["category_code"] == "POWER" and padded["depot_code"] == "NORTH"
    assert padded == _model(dt(start), dt(end), "POWER", "NORTH")
    # Exactly ten years admitted; one second more refused before filters.
    limit_end = dt(start) + timedelta(days=3660)
    report = seasonality_report(store, start, stamp(limit_end))
    assert report["window_seconds"] == 3660 * DAY
    with raises_code(ValidationError, "bad_window"):
        seasonality_report(store, start, stamp(limit_end + timedelta(seconds=1)),
                           category_code="NOPE")
def test_rows_foreign_and_current_register(store: Store) -> None:
    _seed(store)
    report = seasonality_report(store, "2026-01-01T00:00:00Z", "2026-04-01T00:00:00Z")
    rows = seasonality_rows(report)
    assert len(rows) == 19
    assert list(rows[0]) == ["dimension", "bucket", "name", "exposure_seconds", "exposure_days",
                             "booked_seconds", "booked_share_percent", "booked_index",
                             "revenue_cents", "revenue_share_percent", "revenue_index"]
    for row, entry in zip(rows[:12], report["months"], strict=True):
        assert row == {"dimension": "month", "bucket": entry["month"],
                       **{key: entry[key] for key in list(rows[0])[2:]}}
    for row, entry in zip(rows[12:], report["weekdays"], strict=True):
        assert row["dimension"] == "weekday" and row["bucket"] == entry["weekday"]
        assert row["booked_seconds"] == entry["booked_seconds"]
    for foreign in (None, {}, {"months": []}, {"months": [], "weekdays": "x"},
                    {"months": [{"name": "January"}], "weekdays": []},
                    {"months": [], "weekdays": [{"name": "Monday"}]},
                    {"months": ["January"], "weekdays": []}):
        with raises_code(ValidationError, "bad_report"):
            seasonality_rows(foreign)  # type: ignore[arg-type]
    # Moving SAW-1 to NORTH/POWER restates filtered views at once.
    before = seasonality_report(store, "2026-01-01T00:00:00Z", "2026-04-01T00:00:00Z",
                                category_code="POWER", depot_code="NORTH")
    with store.transaction() as conn:
        conn.execute("UPDATE assets SET depot_id = (SELECT id FROM depots WHERE code = 'NORTH'), "
                     "category_id = (SELECT id FROM categories WHERE code = 'POWER') "
                     "WHERE code = 'SAW-1'")
        conn.execute("UPDATE reservations SET status = 'cancelled' WHERE status = 'confirmed' "
                     "AND starts_at = '2026-01-15T00:00:00Z'")
    moved_assets = {**ASSETS, "SAW-1": ("NORTH", "POWER")}
    flipped = ("confirmed", "2026-01-15T00:00:00Z")
    moved_bookings = [(codes, "cancelled" if (status, begin) == flipped else status,
                       begin, finish, rental)
                      for codes, status, begin, finish, rental in BOOKINGS]
    after = seasonality_report(store, "2026-01-01T00:00:00Z", "2026-04-01T00:00:00Z",
                               category_code="POWER", depot_code="NORTH")
    assert after == _model(dt("2026-01-01T00:00:00Z"), dt("2026-04-01T00:00:00Z"),
                           "POWER", "NORTH", moved_assets, moved_bookings)
    assert after["totals"]["booked_seconds"] != before["totals"]["booked_seconds"]
def test_empty_spellings_and_calendar_aggregation(store: Store) -> None:
    empty = seasonality_report(store, "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z")
    assert empty == _model(dt("2026-01-01T00:00:00Z"), dt("2026-02-01T00:00:00Z"),
                           assets={}, bookings=[], charges=[])
    assert empty["totals"] == {"booked_seconds": 0, "revenue_cents": 0,
                               "booked_seconds_per_day": 0.0, "revenue_cents_per_day": 0.0}
    _seed(store)
    plain = seasonality_report(store, "2025-12-01T00:00:00Z", "2027-02-01T00:00:00Z")
    for starts, ends in (("2025-12-01T02:00:00+02:00", "2027-02-01T02:00:00+02:00"),
                         (" 2025-12-01t00:00:00z ", "2027-02-01T00:00:00Z"),
                         (dt("2025-12-01T00:00:00Z"), dt("2027-02-01T00:00:00Z"))):
        assert seasonality_report(store, starts, ends) == plain
    # January and December each aggregate both years in the window.
    months = {row["name"]: row for row in plain["months"]}
    assert months["January"]["exposure_seconds"] == 62 * DAY
    assert months["December"]["exposure_seconds"] == 62 * DAY
    assert months["February"]["exposure_seconds"] == 28 * DAY
    assert sum(row["exposure_seconds"] for row in plain["weekdays"]) == plain["window_seconds"]
    # Leap February exposes 29 days; a one-second window stays exact.
    leap = seasonality_report(store, "2024-02-01T00:00:00Z", "2024-03-01T00:00:00Z")
    assert leap["months"][1]["exposure_seconds"] == 29 * DAY
    second = seasonality_report(store, "2026-01-01T00:00:00Z", "2026-01-01T00:00:01Z")
    assert second["window_seconds"] == 1 and second["months"][0]["exposure_seconds"] == 1
    assert second["weekdays"][3]["name"] == "Thursday"  # 1 Jan 2026
    assert second["weekdays"][3]["exposure_seconds"] == 1
def test_cli_seasonality_exact_and_refusals(tmp_path: Path,
                                            capsys: pytest.CaptureFixture[str]) -> None:
    seeded = Store.open(db := str(tmp_path / "kitward.db"))
    try:
        _seed(seeded)
        expected = seasonality_report(seeded, "2026-01-01T00:00:00Z", "2026-04-01T00:00:00Z")
        filtered = seasonality_report(seeded, "2026-01-01T00:00:00Z", "2026-04-01T00:00:00Z",
                                      category_code="POWER", depot_code="NORTH")
    finally:
        seeded.close()
    code, document = run_cli_json(db, capsys, "report", "seasonality", "--from",
                                  "2026-01-01T00:00:00Z", "--to", "2026-04-01T00:00:00Z")
    assert code == 0 and document == expected
    code, rows = run_cli_json(db, capsys, "report", "seasonality-rows", "--from",
                              "2026-01-01T00:00:00Z", "--to", "2026-04-01T00:00:00Z")
    assert code == 0 and rows == seasonality_rows(expected)
    code, document = run_cli_json(db, capsys, "report", "seasonality", "--from",
                                  "2026-01-01T02:00:00+02:00", "--to", "2026-04-01T02:00:00+02:00",
                                  "--category", "POWER", "--depot", "NORTH")
    assert code == 0 and document == filtered
    for args, status, error in (
            (("report", "seasonality", "--from", "2026-01-01T00:00:00Z", "--to",
              "2026-04-01T00:00:00Z", "--category", "NOPE"), 1, "category_not_found"),
            (("report", "seasonality", "--from", "2026-01-01T00:00:00Z", "--to",
              "2026-04-01T00:00:00Z", "--depot", "NOPE"), 1, "depot_not_found"),
            (("report", "seasonality", "--from", "2026-04-01T00:00:00Z", "--to",
              "2026-01-01T00:00:00Z"), 2, "bad_window")):
        code, document = run_cli_json(db, capsys, *args)
        assert code == status and document["error"] == error, args
    with pytest.raises(SystemExit) as caught:
        run_cli_json(db, capsys, "report", "seasonality", "--from", "not-a-time",
                     "--to", "2026-04-01T00:00:00Z")
    assert caught.value.code == 2
# fmt: on
