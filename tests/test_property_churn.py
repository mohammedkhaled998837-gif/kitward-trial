"""Property churn bands: whole-report first-principles model."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
# fmt: off
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    BrokenTz,
    OffsetlessTz,
    WideTz,
    hire_cli,
    insert_customer,
    raises_code,
    report_cli,
    return_rental_cli,
    run_cli_json,
    seed_cli,
)
from kitward.customer_churn import churn_report, churn_rows, customer_churn
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
BASE = datetime(2026, 7, 1, 9, tzinfo=UTC)
DAY = timedelta(days=1)
SEC = timedelta(seconds=1)

def _text(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")

def _two(value: Fraction) -> float:
    return float((Decimal(value.numerator) / Decimal(value.denominator)).quantize(
        Decimal("0.01"), ROUND_HALF_UP))

class World:
    """Seeded customers plus the exact data the model judges from."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.customers: dict[str, dict[str, Any]] = {}

    def customer(self, code: str, *, name: str | None = None, contact: str = "",
                 blocked: int = 0, registered: datetime | None = None) -> int:
        cid = insert_customer(self.store, code, blocked=blocked,
                              name=name if name is not None else f"Customer {code}")
        reg = registered or datetime(2026, 1, 1, tzinfo=UTC)
        self.store.connection.execute(
            "UPDATE customers SET name = ?, contact = ?, created_at = ? WHERE id = ?",
            (name if name is not None else f"Customer {code}", contact, _text(reg), cid))
        self.customers[code] = {"id": cid, "name": name if name is not None else f"Customer {code}",
            "contact": contact, "blocked": bool(blocked), "registered": reg,
            "rentals": [], "bookings": []}
        return cid

    def rental(self, code: str, checkout: datetime, returned: datetime | None,
               charges: list[tuple[datetime, int]] | None = None, *, deposit: int = 0) -> int:
        cid = self.customers[code]["id"]
        cur = self.store.connection.execute(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, "
            "deposit_cents, created_at) VALUES (?, ?, ?, 'fulfilled', 0, ?, ?)",
            (cid, _text(checkout), _text(returned or checkout + 7 * DAY), deposit, _text(checkout)))
        rid = int(cur.lastrowid or 0)
        cur = self.store.connection.execute(
            "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
            "deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (rid, _text(checkout), _text(returned or checkout + 7 * DAY),
             _text(returned) if returned else None, "returned" if returned else "out",
             deposit, _text(checkout)))
        rental_id = int(cur.lastrowid or 0)
        kinds = ("rental", "late", "damage", "cleaning", "delivery", "other")
        for index, (created, amount) in enumerate(charges or []):
            self.store.connection.execute(
                "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
                "VALUES (?, ?, ?, '', ?)",
                (rental_id, kinds[index % len(kinds)], amount, _text(created)))
        self.customers[code]["rentals"].append(
            {"checkout": checkout, "returned": returned, "charges": charges or []})
        return rental_id

    def booking(self, code: str, starts: datetime, status: str) -> None:
        self.store.connection.execute(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, quoted_cents, "
            "deposit_cents, created_at) VALUES (?, ?, ?, ?, 10000, 0, ?)",
            (self.customers[code]["id"], _text(starts), _text(starts + 2 * DAY), status,
             "2026-06-01T09:00:00Z"))
        self.customers[code]["bookings"].append((starts, status))

    def payment(self, code: str, rental_id: int, kind: str, amount: int, created: datetime) -> None:
        self.store.connection.execute(
            "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, method, note, "
            "created_at) VALUES (?, ?, ?, ?, '', '', ?)",
            (self.customers[code]["id"], rental_id, kind, amount, _text(created)))

    def model(self, as_of: datetime, at_risk: int = 90, churned: int = 180) -> dict[str, Any]:
        rows = []
        for code in sorted(self.customers):
            cust = self.customers[code]
            rentals = [r for r in cust["rentals"] if r["checkout"] <= as_of]
            returns = sorted(r["returned"] for r in rentals
                             if r["returned"] is not None and r["returned"] <= as_of)
            completed = len(returns)
            out = sum(1 for r in rentals if r["returned"] is None or r["returned"] > as_of)
            upcoming = sorted(s for s, status in cust["bookings"]
                              if status == "confirmed" and s > as_of)
            last = returns[-1] if returns else None
            recency = int((as_of - last).total_seconds()) if last else None
            gaps = sorted(int((b - a).total_seconds()) for a, b in pairwise(returns))
            median = None
            if gaps:
                mid = len(gaps) // 2
                median = (Fraction(gaps[mid]) if len(gaps) % 2
                          else Fraction(gaps[mid - 1] + gaps[mid], 2))
            ratio = _two(Fraction(recency) / median) if recency is not None and median else None
            window = at_risk * DAY
            recent = sum(1 for t in returns if as_of - window < t <= as_of)
            prior = sum(1 for t in returns if as_of - 2 * window < t <= as_of - window)
            reasons: list[str] = []
            if out:
                status, reasons = "active", ["currently_out"]
            elif upcoming:
                status, reasons = "active", ["upcoming_booking"]
            elif completed == 0:
                status, reasons = "never_rented", ["never_rented"]
            elif recency is not None and recency // 86400 >= churned:
                status, reasons = "churned", ["recency_churned"]
            elif recency is not None and recency // 86400 >= at_risk:
                status, reasons = "at_risk", ["recency_at_risk"]
            else:
                status, reasons = "active", ["recent_return"]
            if ratio is not None and ratio >= 2 and status != "active":
                reasons.append("overdue_vs_typical_gap")
            if prior > 0 and recent < prior and status != "active":
                reasons.append("declining_frequency")
            if cust["blocked"]:
                reasons.append("blocked")
            spend = sum(amount for r in rentals for created, amount in r["charges"]
                        if created <= as_of)
            rows.append({
                "customer_code": code, "name": cust["name"], "contact": cust["contact"],
                "blocked": cust["blocked"], "registered_at": _text(cust["registered"]),
                "status": status, "reasons": reasons, "completed_rentals": completed,
                "rentals_out": out, "upcoming_bookings": len(upcoming),
                "next_booking_at": _text(upcoming[0]) if upcoming else None,
                "first_rental_at": _text(min(r["checkout"] for r in rentals)) if rentals else None,
                "last_checkout_at": _text(max(r["checkout"] for r in rentals)) if rentals else None,
                "last_returned_at": _text(last) if last else None,
                "recency_seconds": recency,
                "recency_days": recency // 86400 if recency is not None else None,
                "median_gap_days": _two(median / 86400) if median is not None else None,
                "overdue_ratio": ratio, "completed_recent_window": recent,
                "completed_prior_window": prior, "spend_cents": spend})
        def band(status: str) -> list[dict[str, Any]]:
            members = [r for r in rows if r["status"] == status]
            members.sort(key=lambda r: (
                -(r["recency_seconds"] if r["recency_seconds"] is not None else -1),
                -r["spend_cents"], r["customer_code"]))
            return [{key: r[key] for key in ("customer_code", "name", "contact", "blocked",
                    "last_returned_at", "recency_days", "completed_rentals", "spend_cents",
                    "overdue_ratio", "reasons")} for r in members]
        counts = {s: sum(1 for r in rows if r["status"] == s)
                  for s in ("active", "at_risk", "churned", "never_rented")}
        spend = {s: sum(r["spend_cents"] for r in rows if r["status"] == s) for s in counts}
        history = sum(1 for r in rows if r["completed_rentals"] > 0)
        def rate(part: int) -> float | None:
            return _two(Fraction(part * 100, history)) if history else None
        return {"as_of": _text(as_of), "at_risk_days": at_risk, "churned_days": churned,
            "customers": rows, "at_risk": band("at_risk"), "churned": band("churned"),
            "totals": {"customer_count": len(rows), "customers_with_history": history,
                "active_count": counts["active"], "at_risk_count": counts["at_risk"],
                "churned_count": counts["churned"], "never_rented_count": counts["never_rented"],
                "churn_rate_percent": rate(counts["churned"]),
                "at_risk_rate_percent": rate(counts["at_risk"]),
                "completed_rentals": sum(r["completed_rentals"] for r in rows),
                "rentals_out": sum(r["rentals_out"] for r in rows),
                "spend_cents": sum(spend.values()), "active_spend_cents": spend["active"],
                "at_risk_spend_cents": spend["at_risk"], "churned_spend_cents": spend["churned"],
                "never_rented_spend_cents": spend["never_rented"]}}

def _seed(store: Store) -> World:
    world = World(store)
    world.customer("ACTIVE-1", name="Active Hire", contact="a@example.com")
    for back, amount in ((71, 10000), (41, 12000), (11, -2000)):
        out_at = BASE - (back + 2) * DAY
        world.rental("ACTIVE-1", out_at, BASE - back * DAY,
                     [(out_at, amount), (BASE + DAY, 999999)], deposit=50000)
    world.customer("FADING-1", name="Fading\n=SUM(A1) Hire", contact="f@example.com")
    for back in (170, 140, 108):
        world.rental("FADING-1", BASE - (back + 2) * DAY, BASE - back * DAY,
                     [(BASE - back * DAY, 10000)])
    world.customer("GONE-1", name="Gone Hire", blocked=1)
    for back, amount in ((242, 100000), (212, 100000)):
        world.rental("GONE-1", BASE - (back + 2) * DAY, BASE - back * DAY,
                     [(BASE - back * DAY, amount)])
    world.customer("OUT-1", name="")
    world.rental("OUT-1", BASE - 400 * DAY, BASE - 398 * DAY, [(BASE - 400 * DAY, 7000)])
    out_id = world.rental("OUT-1", BASE - 30 * DAY, BASE + 5 * DAY, [(BASE - 30 * DAY, 9000)],
                          deposit=123456)
    world.payment("OUT-1", out_id, "deposit", 123456, BASE - 30 * DAY)
    world.payment("OUT-1", out_id, "payment", 9000, BASE - 29 * DAY)
    world.customer("BOOKED-1", name="Ünïcode Hire")
    world.rental("BOOKED-1", BASE - 300 * DAY, BASE - 298 * DAY, [(BASE - 300 * DAY, 5000)])
    world.booking("BOOKED-1", BASE + 9 * DAY, "confirmed")
    world.booking("BOOKED-1", BASE + 3 * DAY, "draft")
    world.customer("NEVER-1")
    world.booking("NEVER-1", BASE + 9 * DAY, "cancelled")
    world.booking("NEVER-1", BASE + 10 * DAY, "expired")
    world.customer("FUTURE-1")
    world.rental("FUTURE-1", BASE + 10 * DAY, BASE + 12 * DAY, [(BASE + 10 * DAY, 7777)])
    world.customer("SAME-1")
    for _ in range(3):
        world.rental("SAME-1", BASE - 102 * DAY, BASE - 100 * DAY, [(BASE - 102 * DAY, 1000)])
    world.customer("a-lower")
    world.rental("a-lower", BASE - 92 * DAY, BASE - 90 * DAY, [(BASE - 92 * DAY, 6000)])
    return world

def _audit(store: Store) -> int:
    row = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert row is not None
    return int(row["n"])

def test_seeded_sweep_matches_model_exactly(store: Store) -> None:
    world = _seed(store)
    before = _audit(store)
    rng = random.Random(20260701)
    seen_status: set[str] = set()
    seen_reasons: set[str] = set()
    for _ in range(160):
        as_of = BASE + timedelta(days=rng.randint(-420, 30), seconds=rng.choice((0, 1, 86399)))
        at_risk = rng.choice((1, 7, 30, 90, 120))
        churned = at_risk + rng.choice((1, 30, 90, 300))
        report = churn_report(store, as_of=as_of, at_risk_days=at_risk, churned_days=churned)
        assert report == world.model(as_of, at_risk, churned)
        seen_status.update(row["status"] for row in report["customers"])
        seen_reasons.update(reason for row in report["customers"] for reason in row["reasons"])
    assert seen_status == {"active", "at_risk", "churned", "never_rented"}
    assert {"currently_out", "upcoming_booking", "never_rented", "recency_churned",
            "recency_at_risk", "recent_return", "overdue_vs_typical_gap",
            "declining_frequency", "blocked"} <= seen_reasons
    assert _audit(store) == before

def test_boundaries_windows_median_and_engagement(store: Store) -> None:
    world = World(store)
    world.customer("EDGE-1")
    world.rental("EDGE-1", BASE - 92 * DAY, BASE - 90 * DAY + SEC, [(BASE, 100)])
    for moment, status, days in ((BASE, "active", 89), (BASE + SEC, "at_risk", 90),
                                 (BASE + 90 * DAY, "at_risk", 179),
                                 (BASE + 90 * DAY + SEC, "churned", 180)):
        report = churn_report(store, as_of=moment)
        assert report == world.model(moment)
        assert report["customers"][0]["status"] == status
        assert report["customers"][0]["recency_days"] == days
    # Window edges: at as_of-90d is prior, one second later recent;
    # at as_of-180d is neither, one second later prior.
    world.customer("WIN-1")
    for back in (180, 179, 90, 89, 0):
        returned = BASE - back * DAY + (SEC if back in (179, 89) else timedelta())
        world.rental("WIN-1", returned - 2 * DAY, returned, [(returned, 100)])
    row = churn_report(store, as_of=BASE)["customers"][-1]
    assert (row["completed_recent_window"], row["completed_prior_window"]) == (2, 2)
    # Even median, zero median, single rental: ratio exact or None.
    world.customer("MED-1")
    for back in (60, 50, 30):
        world.rental("MED-1", BASE - (back + 1) * DAY, BASE - back * DAY, [(BASE, 1)])
    world.customer("ZERO-1")
    for _ in range(2):
        world.rental("ZERO-1", BASE - 101 * DAY, BASE - 100 * DAY, [(BASE, 1)])
    rows = {r["customer_code"]: r for r in churn_report(store, as_of=BASE)["customers"]}
    assert (rows["MED-1"]["median_gap_days"], rows["MED-1"]["overdue_ratio"]) == (15.0, 2.0)
    assert (rows["ZERO-1"]["median_gap_days"], rows["ZERO-1"]["overdue_ratio"]) == (0.0, None)
    assert rows["EDGE-1"]["median_gap_days"] is None
    # Engagement: return after as_of rescues, booking exactly at as_of
    # does not, one second later does; draft/cancelled never rescue.
    world.customer("OUT-EDGE")
    world.rental("OUT-EDGE", BASE - 300 * DAY, BASE + SEC, [(BASE, 1)])
    world.customer("BOOK-EDGE")
    world.rental("BOOK-EDGE", BASE - 300 * DAY, BASE - 298 * DAY, [(BASE, 1)])
    world.booking("BOOK-EDGE", BASE, "confirmed")
    world.booking("BOOK-EDGE", BASE + SEC, "draft")
    rows = {r["customer_code"]: r for r in churn_report(store, as_of=BASE)["customers"]}
    assert rows["OUT-EDGE"]["reasons"] == ["currently_out"]
    assert rows["BOOK-EDGE"]["status"] == "churned"
    world.booking("BOOK-EDGE", BASE + SEC, "confirmed")
    rows = {r["customer_code"]: r for r in churn_report(store, as_of=BASE)["customers"]}
    assert rows["BOOK-EDGE"]["reasons"] == ["upcoming_booking"]
    assert churn_report(store, as_of=BASE) == world.model(BASE)

def test_validation_precedence_and_boundaries(store: Store) -> None:
    world = _seed(store)
    cases: list[tuple[dict[str, Any], str]] = [
        ({"at_risk_days": 0, "as_of": "junk"}, "bad_int"),
        ({"at_risk_days": True}, "bad_int"), ({"at_risk_days": 1.5}, "bad_int"),
        ({"at_risk_days": "90"}, "bad_int"), ({"at_risk_days": None}, "bad_int"),
        ({"at_risk_days": 10**5000}, "bad_int"), ({"churned_days": 3651}, "bad_int"),
        ({"churned_days": 0, "as_of": "junk"}, "bad_int"),
        ({"at_risk_days": 90, "churned_days": 90, "as_of": "junk"}, "bad_threshold"),
        ({"at_risk_days": 180, "churned_days": 90}, "bad_threshold"),
        ({"as_of": "2026-07-01T09:00:00"}, "bad_time"),
        ({"as_of": "2026-07-01T09:00:00.500Z"}, "bad_time"),
        ({"as_of": BASE.replace(microsecond=500000)}, "bad_time"),
        ({"as_of": datetime(2026, 7, 1, 9)}, "bad_time"),
        ({"as_of": BASE.replace(tzinfo=OffsetlessTz())}, "bad_time"),
        ({"as_of": BASE.replace(tzinfo=BrokenTz())}, "bad_time"),
        ({"as_of": BASE.replace(tzinfo=WideTz())}, "bad_time"),
        ({"as_of": ""}, "bad_time"), ({"as_of": "2026-07-01"}, "bad_time"),
        ({"as_of": "x" * 5000}, "bad_time"), ({"as_of": 12345}, "bad_time"),
        ({"as_of": b"2026-07-01T09:00:00Z"}, "bad_time"),
    ]
    for kwargs, code in cases:
        with raises_code(ValidationError, code) as caught:
            churn_report(store, **kwargs)
        assert len(str(caught.value)) < 300
    # Exact threshold bounds admitted and model-exact.
    for at_risk, churned in ((1, 2), (3649, 3650)):
        assert churn_report(store, as_of=BASE, at_risk_days=at_risk,
                            churned_days=churned) == world.model(BASE, at_risk, churned)
    # Single view: code shape first, then thresholds, then existence.
    with raises_code(ValidationError, "blank"):
        customer_churn(store, "  ", at_risk_days=0)
    with raises_code(ValidationError, "bad_int"):
        customer_churn(store, "GHOST-1", at_risk_days=0)
    with raises_code(NotFoundError, "customer_not_found"):
        customer_churn(store, "active-1", as_of=BASE)
    assert customer_churn(store, " ACTIVE-1 ", as_of=BASE)["customer_code"] == "ACTIVE-1"

def test_rows_single_bands_and_current_register(store: Store) -> None:
    world = _seed(store)
    report = churn_report(store, as_of=BASE)
    assert report == world.model(BASE)
    single = customer_churn(store, "FADING-1", as_of=BASE)
    assert single == {"as_of": _text(BASE),
                      **next(r for r in report["customers"] if r["customer_code"] == "FADING-1")}
    rows = churn_rows(report)
    assert rows == [{key: r[key] for key in ("customer_code", "name", "blocked", "status",
                    "completed_rentals", "rentals_out", "upcoming_bookings", "last_returned_at",
                    "recency_days", "median_gap_days", "overdue_ratio", "spend_cents")}
                    for r in report["customers"]]
    for foreign in ({}, {"customers": "nope"}, {"customers": [{"customer_code": "X"}]},
                    {"customers": [42]}, [], None):
        with raises_code(ValidationError, "bad_report"):
            churn_rows(foreign)  # type: ignore[arg-type]
    # Band order: longest absent, then spend, then code on exact ties.
    for code in ("TIE-B", "TIE-A", "TIE-C"):
        world.customer(code)
    for code, amount in (("TIE-B", 500), ("TIE-A", 500), ("TIE-C", 900)):
        world.rental(code, BASE - 122 * DAY, BASE - 120 * DAY, [(BASE, amount)])
    band = churn_report(store, as_of=BASE)["at_risk"]
    assert [r["customer_code"] for r in band[:3]] == ["TIE-C", "TIE-A", "TIE-B"]
    # Rename/recode/block/contact are current-register truth at once.
    store.connection.execute(
        "UPDATE customers SET code = 'FADING-2', name = 'Renamed', contact = 'new@example.com', "
        "blocked = 1 WHERE code = 'FADING-1'")
    world.customers["FADING-2"] = world.customers.pop("FADING-1")
    world.customers["FADING-2"].update(name="Renamed", contact="new@example.com", blocked=True)
    assert churn_report(store, as_of=BASE) == world.model(BASE)
    with raises_code(NotFoundError, "customer_not_found"):
        customer_churn(store, "FADING-1", as_of=BASE)
    # Empty and no-history stores invent no rates.
    empty = churn_report(Store.open(":memory:"), as_of=BASE)
    assert empty["customers"] == [] and empty["totals"]["churn_rate_percent"] is None
    assert empty["totals"]["at_risk_rate_percent"] is None

def test_spellings_past_instant_and_default(store: Store) -> None:
    world = _seed(store)
    for spelling in (_text(BASE), "2026-07-01T11:00:00+02:00", "2026-07-01T04:00:00-05:00",
                     BASE, BASE.astimezone(timezone(timedelta(hours=2)))):
        assert churn_report(store, as_of=spelling) == world.model(BASE)
    past = BASE - 200 * DAY
    assert churn_report(store, as_of=past) == world.model(past)
    # Charges recorded after as_of and future checkouts stay invisible.
    row = next(r for r in churn_report(store, as_of=BASE)["customers"]
               if r["customer_code"] == "ACTIVE-1")
    assert row["spend_cents"] == 20000
    default = churn_report(store)
    assert default["totals"]["customer_count"] == len(world.customers)
    assert abs((datetime.now(UTC) - datetime.strptime(
        default["as_of"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)).total_seconds()) < 120

def test_cli_churn_exact_and_refusals(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    _, rental = hire_cli(db, capsys, "CUST-1", "2026-02-02T09:00:00Z",
                         "2026-02-04T09:00:00Z", "DRILL-1", deposit="100.00")
    return_rental_cli(db, capsys, str(rental), at="2026-02-04T09:00:00Z")
    active = report_cli(db, capsys, "churn", "--at", "2026-05-04T09:00:00Z")
    assert active["customers"][0]["status"] == "active"
    assert active["customers"][0]["recency_days"] == 89
    risk = report_cli(db, capsys, "churn", "--at", "2026-05-05T09:00:00Z")
    assert risk["customers"][0]["status"] == "at_risk"
    assert risk["at_risk"][0]["customer_code"] == "CUST-1"
    assert risk["totals"]["at_risk_rate_percent"] == 100.0
    rows = report_cli(db, capsys, "churn-rows", "--at", "2026-05-05T09:00:00Z",
                      "--at-risk-days", "30", "--churned-days", "60")
    assert rows[0]["status"] == "churned" and rows[0]["recency_days"] == 90
    code, document = run_cli_json(db, capsys, "report", "churn", "--at-risk-days", "90",
                                  "--churned-days", "90")
    assert code == 2 and document["error"] == "bad_threshold"
    code, document = run_cli_json(db, capsys, "report", "churn", "--at-risk-days", "0")
    assert code == 2 and document["error"] == "bad_int"
    with pytest.raises(SystemExit) as caught:
        run_cli_json(db, capsys, "report", "churn", "--at", "not-a-time")
    assert caught.value.code == 2
