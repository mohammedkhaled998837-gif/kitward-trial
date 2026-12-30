"""Property depot hours: seeded schedules against first-principles models."""

# fmt: off
from __future__ import annotations

import copy
import random
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from cli_drivers import run_cli_json, write_json_file
from conftest import BrokenTz, OffsetlessTz, WideTz, audit_count, raises_code, seed_fleet
from kitward import depot_hours
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
Interval = tuple[int, int]
Entry = dict[str, Any]


def clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def merged(intervals: list[Interval]) -> list[Interval]:
    out: list[Interval] = []
    for opens, closes in sorted(intervals):
        if out and opens == out[-1][1]:
            out[-1] = (out[-1][0], closes)
        else:
            out.append((opens, closes))
    return out


def intervals_on(entry: Entry, day: date) -> tuple[list[Interval], bool]:
    if day in entry["exceptions"]:
        return entry["exceptions"][day], True
    return entry["weekly"][day.weekday()], False


def instants(day: date, interval: Interval) -> tuple[datetime, datetime]:
    midnight = datetime.combine(day, time.min, tzinfo=UTC)
    return midnight + timedelta(minutes=interval[0]), midnight + timedelta(minutes=interval[1])


def status_model(code: str, entry: Entry, active: bool, moment: datetime) -> dict[str, Any]:
    intervals, is_exception = intervals_on(entry, moment.date())
    current = next(
        (pair for pair in (instants(moment.date(), i) for i in intervals)
         if pair[0] <= moment < pair[1]),
        None,
    )
    is_open = active and current is not None
    if not active:
        reason = "depot_inactive"
    elif current is not None:
        reason = "open"
    elif not intervals:
        reason = "closed_exception" if is_exception else "closed_day"
    else:
        reason = "outside_hours"
    nxt = None
    if not is_open:
        for offset in range(372):
            day = moment.date() + timedelta(days=offset)
            found = [instants(day, i)[0] for i in intervals_on(entry, day)[0]]
            later = [opening for opening in found if opening > moment]
            if later:
                nxt = later[0]
                break
    return {
        "depot_code": code, "depot_active": active, "at": stamp(moment),
        "open": is_open, "reason": reason, "exception_day": is_exception,
        "opens_at": stamp(current[0]) if current else None,
        "closes_at": stamp(current[1]) if current else None,
        "seconds_until_close": int((current[1] - moment).total_seconds())
        if is_open and current else None,
        "next_opening_at": stamp(nxt) if nxt else None,
        "seconds_until_opening": int((nxt - moment).total_seconds()) if nxt else None,
    }


def random_intervals(rng: random.Random, counters: dict[str, int]) -> list[Interval]:
    intervals: list[Interval] = []
    cursor = rng.choice([0, 0, 300, 420, 480])
    for _ in range(rng.randint(0, 3)):
        if cursor >= 1440:
            break
        closes = min(1440, cursor + rng.choice([30, 60, 120, 240, 480]))
        if closes <= cursor:
            break
        intervals.append((cursor, closes))
        gap = rng.choice([0, 0, 30, 60, 180])
        counters["touching"] += gap == 0 and closes < 1440
        counters["midnight"] += closes == 1440
        cursor = closes + gap
    counters["split"] += len(intervals) > 1
    counters["empty"] += not intervals
    return intervals


def spell(rng: random.Random, intervals: list[Interval]) -> list[Any]:
    pairs: list[Any] = []
    for opens, closes in intervals:
        pair = [clock(opens), clock(closes)]
        if rng.random() < 0.3:
            pair = [f" {pair[0]} ", pair[1]]
        pairs.append(tuple(pair) if rng.random() < 0.3 else pair)
    rng.shuffle(pairs)
    return pairs


@pytest.fixture()
def yard(store: Store) -> Store:
    seed_fleet(store)
    return store


def test_seeded_validate_model() -> None:
    rng = random.Random(20260202)  # noqa: S311 - seeded test data
    counters = {"touching": 0, "midnight": 0, "split": 0, "empty": 0, "exceptions": 0}
    for _ in range(120):
        hours: dict[str, Any] = {}
        model: dict[str, Any] = {}
        for code in rng.sample(["NORTH", "SOUTH", "EAST", "WEST-1"], rng.randint(0, 3)):
            weekly = [merged(random_intervals(rng, counters)) for _ in range(7)]
            exceptions: dict[date, list[Interval]] = {}
            for _ in range(rng.randint(0, 4)):
                day = date(2026, 1, 1) + timedelta(days=rng.randint(0, 364))
                exceptions[day] = merged(random_intervals(rng, counters))
                counters["exceptions"] += 1
            entry: dict[str, Any] = {"weekly": {}}
            for index, day_name in enumerate(WEEKDAYS):
                if rng.random() < 0.85 or weekly[index]:
                    entry["weekly"][day_name] = spell(rng, weekly[index])
                else:
                    weekly[index] = []
            if exceptions or rng.random() < 0.5:
                entry["exceptions"] = {
                    (day if rng.random() < 0.5 else day.isoformat()): spell(rng, ivs)
                    for day, ivs in exceptions.items()
                }
            hours[f" {code} " if rng.random() < 0.2 else code] = entry
            model[code] = {
                "weekly": {name: [[clock(o), clock(c)] for o, c in weekly[i]]
                           for i, name in enumerate(WEEKDAYS)},
                "exceptions": {day.isoformat(): [[clock(o), clock(c)] for o, c in ivs]
                               for day, ivs in sorted(exceptions.items())},
                "weekly_open_minutes": sum(c - o for day in weekly for o, c in day),
            }
        before = copy.deepcopy(hours)
        assert depot_hours.validate_hours(hours) == {
            "depots": dict(sorted(model.items())), "depot_count": len(model)}
        assert hours == before
    assert all(counters[key] >= 5 for key in counters), counters


def rich_schedule() -> tuple[dict[str, Any], dict[str, Entry]]:
    weekly_north = [[(480, 1020)], [(480, 720), (780, 1020)], [(0, 360), (1200, 1440)],
                    [], [(540, 780)], [(600, 840)], []]
    weekly_south = [[(420, 900)]] * 5 + [[(480, 720)], [(600, 720)]]
    entries: dict[str, Entry] = {
        "NORTH": {"weekly": weekly_north, "exceptions": {
            date(2026, 2, 8): [(600, 840)], date(2026, 2, 9): [],
            date(2026, 2, 10): [(700, 800), (900, 1000)]}},
        "SOUTH": {"weekly": weekly_south, "exceptions": {date(2026, 2, 7): []}},
    }
    hours = {
        code: {
            "weekly": {name: [[clock(o), clock(c)] for o, c in entry["weekly"][i]]
                       for i, name in enumerate(WEEKDAYS)},
            "exceptions": {day.isoformat(): [[clock(o), clock(c)] for o, c in ivs]
                           for day, ivs in entry["exceptions"].items()},
        }
        for code, entry in entries.items()
    }
    return hours, entries


def test_seeded_status_day_and_fleet_models(yard: Store) -> None:
    hours, entries = rich_schedule()
    rng = random.Random(20260203)  # noqa: S311 - seeded test data
    moments: list[datetime] = []
    for offset in range(14):
        day = date(2026, 2, 2) + timedelta(days=offset)
        for entry in entries.values():
            for interval in intervals_on(entry, day)[0]:
                for edge in instants(day, interval):
                    moments += [edge - timedelta(seconds=1), edge, edge + timedelta(seconds=1)]
    moments += [datetime(2026, 2, 1, tzinfo=UTC) + timedelta(seconds=rng.randint(0, 45 * 86400))
                for _ in range(200)]
    reasons: dict[str, int] = {}
    audit_before = audit_count(yard)
    for active_south in (True, False):
        if not active_south:
            with yard.transaction() as conn:
                conn.execute("UPDATE depots SET active = 0 WHERE code = 'SOUTH'")
        for moment in moments:
            for code, entry in entries.items():
                active = code == "NORTH" or active_south
                expected = status_model(code, entry, active, moment)
                reasons[expected["reason"]] = reasons.get(expected["reason"], 0) + 1
                assert depot_hours.check_open(yard, hours, f" {code} ", moment) == expected
                nxt = depot_hours.next_opening(yard, hours, code, stamp(moment))
                keys = ("depot_code", "at", "open", "reason", "closes_at",
                        "next_opening_at", "seconds_until_opening")
                assert nxt == {**{k: expected[k] for k in keys}, "search_horizon_days": 371}
            if moment.second == 0 and moment.minute == 0:
                rows = [status_model(code, entries[code], code == "NORTH" or active_south, moment)
                        for code in sorted(entries)]
                assert depot_hours.all_depot_statuses(yard, hours, moment) == {
                    "at": stamp(moment), "depots": rows,
                    "open_count": sum(r["open"] for r in rows),
                    "closed_count": sum(not r["open"] for r in rows),
                    "unconfigured_count": 0}
    for offset in range(21):
        day = date(2026, 2, 1) + timedelta(days=offset)
        for code, entry in entries.items():
            intervals, is_exception = intervals_on(entry, day)
            assert depot_hours.day_schedule(yard, hours, code, day) == {
                "depot_code": code, "depot_active": code == "NORTH",
                "date": day.isoformat(), "weekday": WEEKDAYS[day.weekday()],
                "exception_day": is_exception,
                "intervals": [{"opens": clock(o), "closes": clock(c),
                               "opens_at": stamp(instants(day, (o, c))[0]),
                               "closes_at": stamp(instants(day, (o, c))[1]),
                               "minutes": c - o} for o, c in intervals],
                "open_minutes": sum(c - o for o, c in intervals)}
    # Offset spelling of an opening instant judges identically.
    assert depot_hours.check_open(yard, hours, "NORTH", "2026-02-02T10:00:00+02:00") == \
        status_model("NORTH", entries["NORTH"], True, datetime(2026, 2, 2, 8, tzinfo=UTC))
    assert audit_count(yard) == audit_before
    assert all(reasons.get(r, 0) >= 5 for r in
               ("open", "outside_hours", "closed_day", "closed_exception", "depot_inactive"))


def test_validation_precedence_and_boundaries(yard: Store) -> None:
    good = {"weekly": {"monday": [["08:00", "17:00"]]}}
    bad_schedules: list[tuple[Any, str]] = [
        ([], "bad_hours"), ("x", "bad_hours"), (None, "bad_hours"),
        ({"bad code!": good}, "bad_code"), ({"": good}, "blank"),
        ({"NORTH": [], " SOUTH ": []}, "bad_hours"),
        ({"NORTH": good, " NORTH ": good}, "bad_hours"),
        ({"NORTH": {"extra": 1}}, "unknown_field"),
        ({"NORTH": {"weekly": [], "extra": 1}}, "unknown_field"),
        ({"NORTH": {}}, "bad_hours"), ({"NORTH": {"weekly": []}}, "bad_hours"),
        ({"NORTH": {"weekly": {"funday": [["99:99", "99:99"]]}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"Monday": []}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": "08:00-17:00"}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": (i for i in [])}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": [["08:00"]]}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": [["08:00", "17:00", "18:00"]]}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": ["08:00-17:00"]}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": [["8:00", "17:00"]]}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": [["08:00:00", "17:00"]]}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": [[800, "17:00"]]}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": [["24:00", "24:00"]]}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": [["08:00", "24:01"]]}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": [["08:60", "17:00"]]}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": [["17:00", "08:00"]]}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": [["08:00", "08:00"]]}}}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": [["08:00", "12:00"], ["08:00", "12:00"]]}}},
         "hours_overlap"),
        ({"NORTH": {"weekly": {"monday": [["12:00", "17:00"], ["08:00", "12:01"]]}}},
         "hours_overlap"),
        ({"NORTH": {"weekly": {}, "exceptions": []}}, "bad_hours"),
        ({"NORTH": {"weekly": {}, "exceptions": {"2026-02-30": []}}}, "bad_date"),
        ({"NORTH": {"weekly": {}, "exceptions": {datetime(2026, 2, 2, tzinfo=UTC): []}}},
         "bad_date"),
        ({"NORTH": {"weekly": {}, "exceptions": {20260202: []}}}, "bad_date"),
        ({"NORTH": {"weekly": {}, "exceptions": {"2026-02-02": [], date(2026, 2, 2): []}}},
         "bad_hours"),
        ({f"D{i}": good for i in range(1001)}, "bad_hours"),
        ({"NORTH": {"weekly": {"monday": [["00:00", "00:30"]] * 25}}}, "bad_hours"),
        ({"NORTH": {"weekly": {}, "exceptions": {
            date(2000, 1, 1) + timedelta(days=i): [] for i in range(3661)}}}, "bad_hours"),
    ]
    for hours, code in bad_schedules:
        with raises_code(ValidationError, code):
            depot_hours.validate_hours(hours)
    for hours, code in [({"NORTH": {1: {}, "weekly": {}}}, "unknown_field"),  # mixed/huge keys
                        ({"NORTH": {"weekly": {1: [], "funday": []}}}, "bad_hours"),
                        ({"NORTH": {"weekly": {"monday": [["x" * 5000, "17:00"]]}}}, "bad_hours"),
                        ({"NORTH": {"x" * 5000: 1, "weekly": {}}}, "unknown_field")]:
        with pytest.raises(ValidationError) as caught:
            depot_hours.validate_hours(hours)
        assert caught.value.code == code and len(str(caught.value)) < 300
    # Exact caps and clock edges are admitted.
    assert depot_hours.validate_hours({f"D{i}": good for i in range(1000)})["depot_count"] == 1000
    full = depot_hours.validate_hours({"NORTH": {"weekly": {"monday": [["00:00", "24:00"]]},
                                       "exceptions": {date(2000, 1, 1) + timedelta(days=i): []
                                                      for i in range(3660)}}})
    assert full["depots"]["NORTH"]["weekly_open_minutes"] == 1440
    monday = datetime(2026, 2, 2, 10, tzinfo=UTC)
    checks: list[tuple[Any, Any, Any, type[Exception], str]] = [
        ([], "EAST", monday, ValidationError, "bad_hours"),
        ({"EAST": good}, "bad code!", monday, NotFoundError, "depot_not_found"),
        ({"NORTH": good}, "bad code!", monday, ValidationError, "bad_code"),
        ({"NORTH": good}, "EAST", "garbage", NotFoundError, "depot_not_found"),
        ({"NORTH": good}, "SOUTH", "garbage", ValidationError, "hours_not_configured"),
        ({"NORTH": good}, "NORTH", datetime(2026, 2, 2, 10), ValidationError, "bad_time"),
        ({"NORTH": good}, "NORTH", monday + timedelta(microseconds=1),
         ValidationError, "bad_time"),
        ({"NORTH": good}, "NORTH", "2026-02-02T10:00:00.500Z", ValidationError, "bad_time"),
        ({"NORTH": good}, "NORTH", "2026-02-02T10:00:00", ValidationError, "bad_time"),
        ({"NORTH": good}, "NORTH", "", ValidationError, "bad_time"),
        ({"NORTH": good}, "NORTH", 20260202, ValidationError, "bad_time"),
        ({"NORTH": good}, "NORTH", 10**5000, ValidationError, "bad_time"),
        *[({"NORTH": good}, "NORTH", datetime(2026, 2, 2, 10, tzinfo=tz),
           ValidationError, "bad_time") for tz in (OffsetlessTz(), BrokenTz(), WideTz())],
        ({"NORTH": good}, "NORTH", "garbage", ValidationError, "bad_time"),
    ]
    for hours, depot, at, error, code in checks:
        with raises_code(error, code):  # type: ignore[arg-type]
            depot_hours.check_open(yard, hours, depot, at)
    with raises_code(NotFoundError, "depot_not_found"):
        depot_hours.day_schedule(yard, {"NORTH": good}, "EAST", "garbage")
    with raises_code(ValidationError, "hours_not_configured"):
        depot_hours.day_schedule(yard, {"NORTH": good}, "SOUTH", "garbage")
    with raises_code(ValidationError, "bad_date"):
        depot_hours.day_schedule(yard, {"NORTH": good}, "NORTH", monday)  # type: ignore[arg-type]
    assert depot_hours.day_schedule(yard, {"NORTH": good}, "NORTH", " 2026-02-02 ")["date"] == \
        "2026-02-02"
    for lead in (-1, 1441, True, 1.5, "60", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            depot_hours.delivery_warnings(yard, [], "2026-02-02", closing_lead_minutes=lead)  # type: ignore[arg-type]
    with raises_code(NotFoundError, "depot_not_found"):
        depot_hours.delivery_warnings(yard, {"NORTH": good}, "garbage", depot_code="EAST")
    with raises_code(ValidationError, "bad_code"):
        depot_hours.delivery_warnings(yard, {"NORTH": good}, "2026-02-02", depot_code="bad!")


def test_horizon_inactive_and_midnight_exact(yard: Store) -> None:
    at = datetime(2026, 2, 2, 10, tzinfo=UTC)
    for days, expected in ((371, "2027-02-08T09:00:00Z"), (372, None)):
        hours = {"NORTH": {"weekly": {}, "exceptions": {
            (date(2026, 2, 2) + timedelta(days=days)).isoformat(): [["09:00", "10:00"]]}}}
        result = depot_hours.next_opening(yard, hours, "NORTH", at)
        assert result["next_opening_at"] == expected
        assert result["seconds_until_opening"] == (
            int((datetime(2027, 2, 8, 9, tzinfo=UTC) - at).total_seconds()) if expected else None)
    hours = {"NORTH": {"weekly": {"monday": [["08:00", "12:00"], ["13:00", "17:00"]]}}}
    with yard.transaction() as conn:
        conn.execute("UPDATE depots SET active = 0 WHERE code = 'NORTH'")
    during = depot_hours.check_open(yard, hours, "NORTH", at)
    assert during == {
        "depot_code": "NORTH", "depot_active": False, "at": "2026-02-02T10:00:00Z",
        "open": False, "reason": "depot_inactive", "exception_day": False,
        "opens_at": "2026-02-02T08:00:00Z", "closes_at": "2026-02-02T12:00:00Z",
        "seconds_until_close": None, "next_opening_at": "2026-02-02T13:00:00Z",
        "seconds_until_opening": 3 * 3600}
    before = depot_hours.check_open(yard, hours, "NORTH", datetime(2026, 2, 2, 7, tzinfo=UTC))
    assert before["opens_at"] is None and before["next_opening_at"] == "2026-02-02T08:00:00Z"
    night = {"SOUTH": {"weekly": {"monday": [["20:00", "24:00"]],
                                  "tuesday": [["00:00", "06:00"]]}}}
    late_at = datetime(2026, 2, 2, 23, 59, 59, tzinfo=UTC)
    late = depot_hours.check_open(yard, night, "SOUTH", late_at)
    assert late["open"] is True and late["closes_at"] == "2026-02-03T00:00:00Z"
    midnight = depot_hours.check_open(yard, night, "SOUTH", datetime(2026, 2, 3, tzinfo=UTC))
    assert midnight["open"] is True and midnight["opens_at"] == "2026-02-03T00:00:00Z"
    assert midnight["closes_at"] == "2026-02-03T06:00:00Z"


def make_job(store: Store, assets: list[int], scheduled: str, *, kind: str = "delivery",
             status: str = "scheduled", customer: int = 1) -> tuple[int, int]:
    with store.transaction() as conn:
        reservation = conn.execute(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (?, '2026-02-02T08:00:00Z', '2026-02-05T09:00:00Z', 'fulfilled', "
            "'2026-01-01T00:00:00Z')", (customer,))
        reservation_id = int(reservation.lastrowid or 0)
        for asset in assets:
            conn.execute(
                "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
                "deposit_cents) VALUES (?, ?, 10000, 50000)", (reservation_id, asset))
        rental = conn.execute(
            "INSERT INTO rentals(reservation_id, checked_out_at, due_at, status, created_at) "
            "VALUES (?, '2026-02-02T08:00:00Z', '2026-02-05T09:00:00Z', 'out', "
            "'2026-01-01T00:00:00Z')", (reservation_id,))
        rental_id = int(rental.lastrowid or 0)
        job = conn.execute(
            "INSERT INTO deliveries(rental_id, kind, address, scheduled_at, status, fee_cents, "
            "created_at) VALUES (?, ?, '14 Quarry Road', ?, ?, 1000, '2026-01-01T00:00:00Z')",
            (rental_id, kind, scheduled, status))
    return int(job.lastrowid or 0), rental_id


def test_delivery_warnings_exact_model(yard: Store) -> None:
    hours = {"NORTH": {"weekly": {"monday": [["08:00", "12:00"], ["13:00", "17:00"]]}}}
    specs = [
        ("early", [1], "2026-02-02T07:30:00Z", "delivery", "scheduled", 1),
        ("fine", [1], "2026-02-02T10:59:59Z", "delivery", "scheduled", 1),
        ("lead_edge", [1], "2026-02-02T11:00:00Z", "collection", "en_route", 2),
        ("lunch", [2], "2026-02-02T12:30:00Z", "delivery", "scheduled", 1),
        ("at_close", [1], "2026-02-02T17:00:00Z", "delivery", "scheduled", 1),
        ("south", [3], "2026-02-02T10:00:00Z", "delivery", "scheduled", 1),
        ("mixed", [3, 1], "2026-02-02T10:30:00Z", "delivery", "scheduled", 1),
        ("lineless", [], "2026-02-02T09:00:00Z", "collection", "scheduled", 2),
        ("done", [1], "2026-02-02T07:00:00Z", "delivery", "done", 1),
        ("failed", [1], "2026-02-02T07:05:00Z", "delivery", "failed", 1),
        ("cancelled", [3], "2026-02-02T07:10:00Z", "delivery", "cancelled", 1),
        ("other_day", [1], "2026-02-03T07:00:00Z", "delivery", "scheduled", 1),
    ]
    ids = {name: make_job(yard, assets, when, kind=kind, status=status, customer=customer)
           for name, assets, when, kind, status, customer in specs}

    def warning(name: str, depot: str | None, reason: str, closes: str | None,
                nxt: str | None) -> dict[str, Any]:
        spec = next(s for s in specs if s[0] == name)
        return {"delivery_id": ids[name][0], "rental_id": ids[name][1], "kind": spec[3],
                "status": spec[4], "scheduled_at": spec[2],
                "customer_code": f"CUST-{spec[5]}", "depot_code": depot,
                "reason": reason, "closes_at": closes, "next_opening_at": nxt}

    audit_before = audit_count(yard)
    result = depot_hours.delivery_warnings(yard, hours, date(2026, 2, 2))
    assert result == {
        "date": "2026-02-02", "depot_code": None, "closing_lead_minutes": 60,
        "checked_jobs": 8, "warning_count": 6,
        "warnings": [
            warning("early", "NORTH", "outside_hours", None, "2026-02-02T08:00:00Z"),
            warning("lineless", None, "no_depot", None, None),
            warning("south", "SOUTH", "hours_not_configured", None, None),
            warning("lead_edge", "NORTH", "closes_soon", "2026-02-02T12:00:00Z", None),
            warning("lunch", "NORTH", "outside_hours", None, "2026-02-02T13:00:00Z"),
            warning("at_close", "NORTH", "outside_hours", None, "2026-02-09T08:00:00Z"),
        ],
        "excluded_by_status": {"cancelled": 1, "done": 1, "failed": 1}}
    north = depot_hours.delivery_warnings(
        yard, hours, "2026-02-02", depot_code=" NORTH ", closing_lead_minutes=0)
    assert north["checked_jobs"] == 6  # mixed job attributes to NORTH by first asset id
    assert [w["delivery_id"] for w in north["warnings"]] == [
        ids["early"][0], ids["lunch"][0], ids["at_close"][0]]
    assert north["excluded_by_status"] == {"cancelled": 1, "done": 1, "failed": 1}
    wide = depot_hours.delivery_warnings(yard, hours, "2026-02-02", closing_lead_minutes=1440)
    assert wide["warning_count"] == 8  # every checked job now warns
    with yard.transaction() as conn:
        conn.execute("UPDATE depots SET active = 0 WHERE code = 'NORTH'")
    inactive = depot_hours.delivery_warnings(yard, hours, "2026-02-02", depot_code="NORTH")
    assert inactive["checked_jobs"] == 6
    assert [w["reason"] for w in inactive["warnings"]] == ["depot_inactive"] * 6
    assert inactive["warnings"][1]["next_opening_at"] == "2026-02-02T13:00:00Z"
    assert audit_count(yard) == audit_before


def test_cli_depot_hours_law(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    opened = Store.open(db)
    seed_fleet(opened)
    make_job(opened, [1], "2026-02-02T07:30:00Z")
    opened.close()
    hours_file = write_json_file(tmp_path / "hours.json", {
        "NORTH": {"weekly": {"monday": [["08:00", "17:00"]]}}})
    code, validated = run_cli_json(db, capsys, "depot-hours", "validate",
                                   "--hours-file", hours_file)
    assert code == 0 and validated["depot_count"] == 1
    assert validated["depots"]["NORTH"]["weekly_open_minutes"] == 540
    code, opened_doc = run_cli_json(db, capsys, "depot-hours", "check", "NORTH",
                                    "--at", "2026-02-02T10:00:00Z", "--hours-file", hours_file)
    assert code == 0 and opened_doc["open"] is True
    code, closed = run_cli_json(db, capsys, "depot-hours", "check", "NORTH",
                                "--at", "2026-02-02T07:00:00Z", "--hours-file", hours_file)
    assert code == 1 and closed["next_opening_at"] == "2026-02-02T08:00:00Z"
    code, nxt = run_cli_json(db, capsys, "depot-hours", "next", "NORTH",
                             "--at", "2026-02-02T10:00:00Z", "--hours-file", hours_file)
    assert code == 0 and nxt["next_opening_at"] is None
    code, day = run_cli_json(db, capsys, "depot-hours", "day", "NORTH", "2026-02-02",
                             "--hours-file", hours_file)
    assert code == 0 and day["open_minutes"] == 540
    code, status = run_cli_json(db, capsys, "depot-hours", "status",
                                "--at", "2026-02-02T10:00:00Z", "--hours-file", hours_file)
    assert code == 1 and status["unconfigured_count"] == 1  # SOUTH has no hours
    code, warnings = run_cli_json(db, capsys, "depot-hours", "delivery-warnings",
                                  "2026-02-02", "--hours-file", hours_file)
    assert code == 1 and warnings["warning_count"] == 1
    assert warnings["warnings"][0]["reason"] == "outside_hours"
    code, error = run_cli_json(db, capsys, "depot-hours", "check", "EAST",
                               "--at", "2026-02-02T10:00:00Z", "--hours-file", hours_file)
    assert code == 1 and error["error"] == "depot_not_found"
    code, error = run_cli_json(db, capsys, "depot-hours", "check", "SOUTH",
                               "--at", "2026-02-02T10:00:00Z", "--hours-file", hours_file)
    assert code == 2 and error["error"] == "hours_not_configured"
    bad_file = write_json_file(tmp_path / "bad.json", {"NORTH": {"weekly": {"monday": []},
                                                                 "extra": 1}})
    code, error = run_cli_json(db, capsys, "depot-hours", "validate", "--hours-file", bad_file)
    assert code == 2 and error["error"] == "unknown_field"
    code, error = run_cli_json(db, capsys, "depot-hours", "validate",
                               "--hours-file", str(tmp_path / "missing.json"))
    assert code == 2 and error["error"] == "bad_file"
# fmt: on
