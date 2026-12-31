"""Case 14: a whole correct month, and every check report on it.

Hand numbers first. March 2026, one generator:

- Hire 1: 2026-03-02 to 2026-03-04, 2 days at 100.00 = 200.00,
  customer discount 10% = -20.00, charged 180.00, deposit 500.00
  cash held, returned on time, paid 180.00 by card in full,
  deposit refunded 500.00 cash.
- Rate rises 2026-03-10 to 120.00.
- Hire 2: 2026-03-12 to 2026-03-14, 2 days at 120.00 = 240.00,
  deposit 500.00 cash held, returned on time, paid 100.00 by card
  (partial), deposit refunded 500.00 cash.

Totals: charges 420.00, payments 280.00, balance owed 140.00,
deposit custody 0.  The registers a check report reads are kept
properly too: authorized pickup, insurance to 2027-03-01, the
certificate and manual documents, a quarterly service plan last
done 2026-03-01, inspections passed, checkout and return photos.

Every check report must stay silent on that month and must catch
a real wrong case.  It found one false alarm: the cash drawer
warned on both deposit days that the deposit movement had no
method recorded, and no command or form could record how a
counter deposit was taken, so the warning could never be
silenced honestly.  Checkout now records ``--deposit-method``
(and the check-out form asks), so a cash deposit proves itself
in the drawer and a card deposit stays out of it.
"""

from __future__ import annotations

import contextlib
import importlib
import io
import json
import pkgutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

import kitward
from kitward.cli import main as cli_main

AT = "2026-04-01T09:00:00Z"
WINDOW = ("--from", "2026-03-01T00:00:00Z", "--to", "2026-04-01T00:00:00Z")


class World:
    """One database driven through the real CLI under a set clock."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.db = str(tmp_path / "case14.db")
        self.clock = {"now": datetime(2026, 3, 1, 9, 0, tzinfo=timezone.utc)}
        clock = self.clock
        for info in pkgutil.iter_modules(kitward.__path__):
            module = importlib.import_module(f"kitward.{info.name}")
            if hasattr(module, "utc_now"):
                monkeypatch.setattr(module, "utc_now", lambda: clock["now"])
        self.requirements = tmp_path / "requirements.json"
        self.requirements.write_text(json.dumps({"TOOLS": ["certificate", "manual"]}))
        self.hours = tmp_path / "hours.json"
        days = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
        self.hours.write_text(
            json.dumps({"MAIN": {"weekly": {day: [["08:00", "17:00"]] for day in days}}})
        )

    def set_clock(self, moment: str) -> None:
        self.clock["now"] = datetime.fromisoformat(moment.replace("Z", "+00:00"))

    def run(self, *args: str) -> tuple[int, Any]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli_main(["--db", self.db, "--actor", "tester", "--json", *args])
            except SystemExit as exit_error:
                code = int(exit_error.code or 0)
        text = out.getvalue().strip() or err.getvalue().strip()
        return code, json.loads(text) if text else None

    def ok(self, *args: str) -> Any:
        code, document = self.run(*args)
        assert code == 0, (args, document)
        return document

    def doc(self, *args: str) -> Any:
        # A check report that finds something may exit 1; the
        # document is the alarm either way.
        code, document = self.run(*args)
        assert code in (0, 1), (args, document)
        return document

    def hire(
        self,
        start: str,
        end: str,
        *,
        discount: str | None = None,
        pay: str | None = None,
        photos: bool = True,
        deposit_method: str = "cash",
    ) -> str:
        self.set_clock(start)
        args = [
            "reservation",
            "create",
            "--customer",
            "CUST-1",
            "--from",
            start,
            "--to",
            end,
            "--asset",
            "GEN-1",
        ]
        if discount:
            args += ["--customer-discount-percent", discount]
        reservation = str(self.ok(*args)["id"])
        self.ok("reservation", "confirm", reservation)
        rental = str(
            self.ok(
                "rental",
                "checkout",
                reservation,
                "--at",
                start,
                "--deposit-held",
                "500.00",
                "--deposit-method",
                deposit_method,
                "--pickup",
                "Sam Driver",
            )["id"]
        )
        if photos:
            self.ok(
                "photo",
                "register",
                "GEN-1",
                "--kind",
                "checkout",
                "--reference",
                f"photos/{rental}-out.jpg",
                "--rental",
                rental,
                "--at",
                start,
            )
        if pay is not None:
            self.set_clock(end)
            self.ok("rental", "return", rental, "--at", end)
            if photos:
                self.ok(
                    "photo",
                    "register",
                    "GEN-1",
                    "--kind",
                    "return",
                    "--reference",
                    f"photos/{rental}-back.jpg",
                    "--rental",
                    rental,
                    "--at",
                    end,
                )
            self.ok("turnaround", "ready", "GEN-1", "--at", end)
            self.ok(
                "rental",
                "pay",
                "--customer",
                "CUST-1",
                "--amount",
                pay,
                "--method",
                "card",
                "--rental",
                rental,
            )
            self.ok("rental", "refund-deposit", rental, "--amount", "500.00", "--method", "cash")
        return rental


def correct_month(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[World, str, str]:
    world = World(tmp_path, monkeypatch)
    world.ok("init")
    world.ok("depot", "add", "--code", "MAIN", "--name", "Main depot")
    world.ok("category", "add", "--code", "TOOLS", "--name", "Power tools")
    world.ok(
        "asset",
        "add",
        "--code",
        "GEN-1",
        "--name",
        "Generator",
        "--category",
        "TOOLS",
        "--depot",
        "MAIN",
        "--daily-rate",
        "100.00",
        "--deposit",
        "500.00",
        "--replacement",
        "5000.00",
    )
    world.ok("customer", "add", "--code", "CUST-1", "--name", "Example Customer")
    world.ok(
        "customer",
        "pickup-add",
        "CUST-1",
        "--name",
        "Sam Driver",
        "--id-kind",
        "driving_licence",
        "--id-expires",
        "2027-03-01",
    )
    world.ok(
        "insurance",
        "record",
        "GEN-1",
        "--insurer",
        "Acme",
        "--policy-number",
        "P1",
        "--premium",
        "100.00",
        "--from",
        "2026-03-01T09:00:00Z",
        "--to",
        "2027-03-01T09:00:00Z",
        "--excess",
        "50.00",
    )
    world.ok(
        "document",
        "register",
        "GEN-1",
        "--kind",
        "certificate",
        "--title",
        "Certificate",
        "--reference",
        "CERT-1",
        "--expires-at",
        "2027-03-01T09:00:00Z",
    )
    world.ok(
        "document",
        "register",
        "GEN-1",
        "--kind",
        "manual",
        "--title",
        "Manual",
        "--reference",
        "MAN-1",
    )
    world.ok(
        "service-plan",
        "create",
        "--asset",
        "GEN-1",
        "--name",
        "Quarterly",
        "--interval-days",
        "90",
        "--last-done-at",
        "2026-03-01T09:00:00Z",
    )
    world.ok("inspection", "record", "--asset", "GEN-1", "--result", "pass")
    first = world.hire("2026-03-02T09:00:00Z", "2026-03-04T09:00:00Z", discount="10", pay="180.00")
    world.set_clock("2026-03-10T09:00:00Z")
    world.ok(
        "asset",
        "rate",
        "GEN-1",
        "--daily-rate",
        "120.00",
        "--reason",
        "spring price",
        "--at",
        "2026-03-10T09:00:00Z",
    )
    second = world.hire("2026-03-12T09:00:00Z", "2026-03-14T09:00:00Z", pay="100.00")
    world.set_clock("2026-03-14T10:00:00Z")
    world.ok("inspection", "record", "--asset", "GEN-1", "--result", "pass")
    world.ok(
        "photo",
        "register",
        "GEN-1",
        "--kind",
        "inspection",
        "--reference",
        "photos/insp.jpg",
        "--at",
        "2026-03-14T10:00:00Z",
    )
    world.set_clock(AT)
    return world, first, second


def check_reports(world: World, first: str, second: str) -> dict[str, tuple[int, Any]]:
    """Every gap/mismatch/drift/missing/over/unbilled/check/overlap
    report, and the check reports like them.  29 reports."""
    commands: dict[str, tuple[str, ...]] = {
        "health": ("health",),
        "doctor": ("doctor", "--at", AT),
        "overdue": ("report", "overdue", "--as-of", AT),
        "aging": ("report", "aging", "--as-of", AT),
        "deposit-aging": ("report", "deposit-aging", "--at", AT),
        "unrefunded-deposits": ("report", "unrefunded-deposits", "--at", AT),
        "late-returns": ("report", "late-returns", *WINDOW),
        "asset-utilization-gap": ("report", "asset-utilization-gap", *WINDOW),
        "asset-health": ("report", "asset-health", "--at", AT),
        "service-compliance": ("report", "service-compliance", "--at", AT),
        "maintenance-backlog": ("report", "maintenance-backlog", "--at", AT),
        "condition": ("report", "condition", "--at", AT),
        "maintenance due": ("maintenance", "due"),
        "service-plan due": ("service-plan", "due"),
        "photo missing": ("photo", "missing", "--rental", first),
        "document missing": (
            "document",
            "missing",
            "--requirements-file",
            str(world.requirements),
        ),
        "document expiring": ("document", "expiring"),
        "insurance expiring": ("insurance", "expiring", "--as-of", AT, "--within-days", "30"),
        "insurance coverage": ("insurance", "coverage", "GEN-1", "--at", AT),
        "contract-rate expiring": ("contract-rate", "expiring", "--at", AT),
        "survey followups": ("survey", "followups"),
        "quote-followup due": ("quote-followup", "due"),
        "maintenance check": (
            "maintenance",
            "check",
            "GEN-1",
            "--from",
            "2026-04-02T09:00:00Z",
            "--to",
            "2026-04-03T09:00:00Z",
        ),
        "depot-hours check": (
            "depot-hours",
            "check",
            "MAIN",
            "--at",
            AT,
            "--hours-file",
            str(world.hours),
        ),
        "delivery-warnings": (
            "depot-hours",
            "delivery-warnings",
            "2026-03-02",
            "--hours-file",
            str(world.hours),
        ),
        "pickup-check": ("customer", "pickup-check", "CUST-1", "--name", "Sam Driver", "--at", AT),
        "cash-drawer reconcile": (
            "cash-drawer",
            "reconcile",
            "--date",
            "2026-03-02",
            "--timezone",
            "UTC",
            "--count",
            "100.00x5",
        ),
        "credit-control": ("credit-control", "report", "--at", AT),
        "handover": ("handover", "show", "--at", AT),
    }
    assert len(commands) == 29
    results = {name: world.run(*args) for name, args in commands.items()}
    # The second rental's photos and the other three drawer days are
    # the same two reports, run on their other rows.
    code, document = world.run("photo", "missing", "--rental", second)
    assert code == 0 and document["incomplete_rentals"] == 0
    for day, opening, count in (
        ("2026-03-04", "500.00", "100.00x0"),
        ("2026-03-12", None, "100.00x5"),
        ("2026-03-14", "500.00", "100.00x0"),
    ):
        args = ["cash-drawer", "reconcile", "--date", day, "--timezone", "UTC"]
        if opening:
            args += ["--opening", opening]
        code, document = world.run(*args, "--count", count)
        assert code == 0, (day, document)
        assert document["balanced"] is True and document["warnings"] == [], (day, document)
        assert document["method_unrecorded_count"] == 0, (day, document)
    return results


def test_correct_month_every_check_report_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, first, second = correct_month(tmp_path, monkeypatch)
    # The month itself, by hand: 180.00 + 240.00 charged,
    # 180.00 + 100.00 paid, 140.00 owed, no deposit held.
    balances = world.ok("report", "balances", "--outstanding")
    assert balances == [
        {
            "balance_cents": 14000,
            "charges_cents": 42000,
            "customer_code": "CUST-1",
            "deposit_held_cents": 0,
            "name": "Example Customer",
            "payments_cents": 28000,
            "tax_cents": 0,
            "tax_status": "before tax",
        }
    ]

    reports = check_reports(world, first, second)
    for name, (code, document) in reports.items():
        assert code == 0, (name, document)

    assert all(check["status"] == "ok" for check in reports["health"][1]["checks"])
    assert all(
        check["status"] == "ok" and check["count"] == 0 for check in reports["doctor"][1]["checks"]
    )
    assert reports["overdue"][1] == []
    aging = reports["aging"][1]["totals"]
    assert aging["balance_cents"] == 14000 and aging["days_1_30_cents"] == 14000
    assert aging["days_31_60_cents"] == aging["days_over_90_cents"] == 0
    deposit_aging = reports["deposit-aging"][1]["totals"]
    assert deposit_aging["awaiting_refund_cents"] == 0
    assert deposit_aging["fully_refunded_count"] == 2
    assert deposit_aging["over_refunded_count"] == 0
    assert reports["unrefunded-deposits"][1]["count"] == 0
    late = {row["bucket"]: row["returned_count"] for row in reports["late-returns"][1]["buckets"]}
    assert late["on_time"] == 2 and sum(late.values()) == 2
    # Idle most of March is a true analytic reading, not an alarm:
    # 4 booked days of 30.63 exposed, at the 120.00 rate.
    gap = reports["asset-utilization-gap"][1]["assets"][0]
    assert gap["booked_days"] == 4.0 and gap["daily_rate_cents"] == 12000
    assert reports["asset-health"][1]["assets"][0]["band"] == "healthy"
    assert reports["service-compliance"][1]["action_required"] == []
    assert reports["maintenance-backlog"][1]["total_entries"] == 0
    condition = reports["condition"][1]["assets"][0]
    assert condition["band"] == "good" and condition["reasons"] == []
    assert reports["maintenance due"][1] == []
    assert reports["service-plan due"][1] == []
    assert reports["photo missing"][1]["incomplete_rentals"] == 0
    assert reports["document missing"][1]["assets_with_gaps"] == 0
    assert reports["document expiring"][1]["count"] == 0
    assert reports["insurance expiring"][1]["policies"] == []
    assert reports["insurance coverage"][1]["covered"] is True
    assert reports["contract-rate expiring"][1]["count"] == 0
    assert reports["survey followups"][1]["count"] == 0
    assert reports["quote-followup due"][1]["count"] == 0
    maintenance = reports["maintenance check"][1]
    assert maintenance["free"] is True and maintenance["conflict_count"] == 0
    assert reports["depot-hours check"][1]["open"] is True
    assert reports["delivery-warnings"][1]["warning_count"] == 0
    assert reports["pickup-check"][1]["authorized"] is True
    drawer = reports["cash-drawer reconcile"][1]
    assert drawer["balanced"] is True and drawer["warnings"] == []
    assert drawer["deposits_in_cents"] == 50000
    assert drawer["method_unrecorded_count"] == 0
    credit = reports["credit-control"][1]
    assert credit["over_limit"] == [] and credit["recommended_holds"] == []
    assert credit["customers"][0]["balance_cents"] == 14000
    assert reports["handover"][1]["summary"]["overdue_rentals"] == 0
    assert reports["handover"][1]["summary"]["deposits_held_cents"] == 0


def test_check_reports_catch_a_wrong_month(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world, first, _second = correct_month(tmp_path, monkeypatch)

    # Drawer counted 100.00 short on a deposit day.
    code, drawer = world.run(
        "cash-drawer",
        "reconcile",
        "--date",
        "2026-03-02",
        "--timezone",
        "UTC",
        "--count",
        "100.00x4",
    )
    assert code != 0 and drawer["balanced"] is False
    assert drawer["variance_cents"] == -10000 and drawer["warnings"] == []

    # A deposit taken by card is not drawer cash, and 'deposit'
    # itself is refused as the method it was taken by.
    code, refused = world.run(
        "rental",
        "checkout",
        "999",
        "--deposit-held",
        "500.00",
        "--deposit-method",
        "deposit",
    )
    assert code != 0 and "deposit_method" in json.dumps(refused)

    # Unknown pickup, closed depot.
    code, pickup = world.run("customer", "pickup-check", "CUST-1", "--name", "Nobody", "--at", AT)
    assert code != 0 and pickup["authorized"] is False
    _code, hours = world.run(
        "depot-hours",
        "check",
        "MAIN",
        "--at",
        "2026-04-01T20:00:00Z",
        "--hours-file",
        str(world.hours),
    )
    assert hours["open"] is False

    # A low survey and a quote left unanswered since 2026-03-20.
    world.ok("survey", "record", first, "--score", "1", "--at", "2026-03-05T09:00:00Z")
    assert world.doc("survey", "followups")["count"] == 1
    world.set_clock("2026-03-20T09:00:00Z")
    world.ok(
        "quote-followup",
        "record",
        "CUST-1",
        "GEN-1",
        "--from",
        "2026-04-10T09:00:00Z",
        "--to",
        "2026-04-12T09:00:00Z",
        "--total",
        "240.00",
        "--sent-at",
        "2026-03-20T09:00:00Z",
    )
    world.set_clock(AT)
    assert world.doc("quote-followup", "due")["count"] == 1

    # A second asset with no documents, no insurance, a service
    # plan long overdue and a maintenance order scheduled past.
    world.set_clock("2026-03-01T09:00:00Z")
    world.ok(
        "asset",
        "add",
        "--code",
        "GEN-2",
        "--name",
        "Old generator",
        "--category",
        "TOOLS",
        "--depot",
        "MAIN",
        "--daily-rate",
        "80.00",
        "--meter-hours",
        "0",
        "--service-interval-hours",
        "100",
        "--deposit",
        "400.00",
        "--replacement",
        "3000.00",
    )
    world.ok("asset", "meter", "GEN-2", "150")
    world.ok(
        "document",
        "register",
        "GEN-2",
        "--kind",
        "certificate",
        "--title",
        "Certificate",
        "--reference",
        "CERT-2",
        "--expires-at",
        "2026-04-10T09:00:00Z",
    )
    world.ok(
        "insurance",
        "record",
        "GEN-2",
        "--insurer",
        "Acme",
        "--policy-number",
        "P2",
        "--premium",
        "80.00",
        "--from",
        "2025-04-10T09:00:00Z",
        "--to",
        "2026-04-10T09:00:00Z",
        "--excess",
        "50.00",
    )
    world.ok(
        "service-plan",
        "create",
        "--asset",
        "GEN-2",
        "--name",
        "Quarterly",
        "--interval-days",
        "30",
        "--last-done-at",
        "2026-01-01T09:00:00Z",
    )
    world.ok(
        "maintenance",
        "schedule",
        "--asset",
        "GEN-2",
        "--kind",
        "service",
        "--from",
        "2026-03-15T09:00:00Z",
        "--to",
        "2026-03-16T09:00:00Z",
    )
    world.ok(
        "contract-rate",
        "record",
        "CUST-1",
        "TOOLS",
        "--from",
        "2026-03-01T09:00:00Z",
        "--to",
        "2026-04-10T09:00:00Z",
        "--percent",
        "5",
    )
    world.set_clock(AT)
    missing = world.doc("document", "missing", "--requirements-file", str(world.requirements))
    assert missing["assets_with_gaps"] == 1
    assert world.doc("document", "expiring")["count"] == 1
    expiring = world.doc("insurance", "expiring", "--as-of", AT, "--within-days", "30")
    assert len(expiring["policies"]) == 1
    code, coverage = world.run("insurance", "coverage", "GEN-2", "--at", "2026-04-11T09:00:00Z")
    assert code != 0 and coverage["covered"] is False
    assert world.doc("contract-rate", "expiring", "--at", AT)["count"] == 1
    assert world.doc("service-plan", "due") != []
    assert world.doc("maintenance", "due") != []
    backlog = world.doc("report", "maintenance-backlog", "--at", AT)
    assert backlog["total_entries"] >= 1
    compliance = world.doc("report", "service-compliance", "--at", AT)
    assert compliance["action_required"] != []
    health = world.doc("report", "asset-health", "--at", AT)
    assert any(row["band"] != "healthy" for row in health["assets"])
    condition = world.doc("report", "condition", "--at", AT)
    assert any(row["reasons"] for row in condition["assets"])
    check = world.doc(
        "maintenance",
        "check",
        "GEN-2",
        "--from",
        "2026-03-15T10:00:00Z",
        "--to",
        "2026-03-15T12:00:00Z",
    )
    assert check["free"] is False and check["conflict_count"] >= 1

    # A hire out past due, no photos, deposit still held, and a
    # credit limit the 140.00 already owed passes.
    third = world.hire("2026-03-20T09:00:00Z", "2026-03-22T09:00:00Z", photos=False)
    world.set_clock(AT)
    world.ok(
        "customer", "trade-apply", "CUST-1", "--requested-limit", "100.00", "--terms-days", "14"
    )
    world.ok(
        "customer", "trade-approve", "CUST-1", "--credit-limit", "100.00", "--terms-days", "14"
    )
    assert len(world.doc("report", "overdue", "--as-of", AT)) == 1
    code, photos = world.run("photo", "missing", "--rental", third)
    assert code != 0 and photos["incomplete_rentals"] == 1
    # Still out, so not yet awaiting refund; deposit-aging names it.
    unrefunded = world.doc("report", "unrefunded-deposits", "--at", AT)
    assert unrefunded["count"] == 0
    deposit_aging = world.doc("report", "deposit-aging", "--at", AT)["totals"]
    assert deposit_aging["still_out_count"] == 1
    doctor = world.doc("doctor", "--at", AT)
    assert any(row["status"] != "ok" for row in doctor["checks"])
    _code, health_doc = world.run("health")
    assert any(row["status"] != "ok" for row in health_doc["checks"])
    handover = world.doc("handover", "show", "--at", AT)
    assert handover["summary"]["overdue_rentals"] == 1
    assert handover["summary"]["deposits_held_cents"] == 50000
    credit = world.doc("credit-control", "report", "--at", AT)
    assert credit["over_limit"] != []
    aging = world.doc("report", "aging", "--as-of", AT)["totals"]
    assert aging["balance_cents"] == 14000 + 24000

    # Returned ten days late: the late report names it, and the
    # deposit is still the customer's money awaiting refund.
    world.set_clock("2026-04-01T09:00:00Z")
    world.ok("rental", "return", third, "--at", AT)
    late = world.doc("report", "late-returns", *WINDOW)
    buckets = {row["bucket"]: row["returned_count"] for row in late["buckets"]}
    assert buckets["on_time"] == 2 and sum(buckets.values()) == 2
    late_april = world.doc(
        "report",
        "late-returns",
        "--from",
        "2026-04-01T00:00:00Z",
        "--to",
        "2026-05-01T00:00:00Z",
    )
    april = {row["bucket"]: row["returned_count"] for row in late_april["buckets"]}
    assert april["on_time"] == 0 and sum(april.values()) == 1
    unrefunded = world.doc("report", "unrefunded-deposits", "--at", AT)
    assert unrefunded["count"] == 1 and unrefunded["total_cents"] == 50000
