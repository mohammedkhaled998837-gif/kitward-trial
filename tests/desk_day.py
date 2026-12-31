"""The one test clock: the suite must pass on any day.

The desk clock starts on a fixed day, 2026-12-31, and then runs at
normal speed: ``now()`` is the start instant plus the real time
elapsed since this module was imported, never a frozen instant and
never the machine's date. The autouse session fixture in conftest
installs it as the program's one time source, so a test world with
hardcoded dates reads the same "now" whenever the suite runs:

- ``kitward.store.utc_now`` and every module-level binding of it
  (``from kitward.store import utc_now`` in 53 modules) read the
  desk clock. A module imported later binds the desk clock from
  ``kitward.store`` directly.
- The few modules that call ``datetime.now`` themselves instead of
  ``utc_now`` (cash_drawer, cli, kit_availability, lost_property,
  observability_render, trade_accounts, webui) read the desk clock
  too, through ``DeskDateTime`` or a thin wrapper where a subclass
  would change an ``isinstance`` answer.
- Test code reads ``desk_day.now()`` / ``desk_day.today()``; no
  ``datetime.now`` or ``date.today`` lives outside this file.

The shop day is the one deliberate exception. Test worlds record
money events on fixed dates that are in the future relative to the
desk day (a checkout typed 2027-12-27 in test_webui), and the
future-money-event rule would refuse them all if the shop day were
the desk day, changing expected behaviour across the suite. So the
shop day stays pinned far ahead, from this same file, exactly as
the old conftest pin did. A test of the future-refusal rule itself
overrides the pin with its own day by mock, and that override wins
because it is applied after this install and restored to the pin.
There is no in-program setting, environment variable or flag to
bypass the rule; this is test-base mocking only, and no program
code changes.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from datetime import date, datetime, timezone, tzinfo
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kitward.store import Store

UTC = timezone.utc

START_DAY = date(2026, 12, 31)
_START_INSTANT = datetime(2026, 12, 31, tzinfo=UTC)
_REAL_START = datetime.now(UTC)

# The pinned shop day for test worlds; see the module docstring.
SHOP_TODAY = date(9999, 12, 31)


def now() -> datetime:
    """The desk instant: start day plus real elapsed time, whole seconds."""
    elapsed = datetime.now(UTC) - _REAL_START
    return (_START_INSTANT + elapsed).replace(microsecond=0)


def today(zone: tzinfo = UTC) -> date:
    """The desk day in ``zone``."""
    return now().astimezone(zone).date()


def shop_today(store: Store) -> date:
    """The pinned shop day; future-refusal tests override it by mock."""
    return SHOP_TODAY


class DeskDateTime(datetime):
    """``datetime`` whose ``now`` reads the desk clock.

    Installed as the ``datetime`` name in program modules that call
    ``datetime.now`` directly and never test ``isinstance`` against
    it, so construction, ``combine`` and ``fromisoformat`` keep
    their usual behaviour and only ``now`` changes source.
    """

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> DeskDateTime:
        desk = now()
        moment = desk if tz is None else desk.astimezone(tz)
        return cls(
            moment.year,
            moment.month,
            moment.day,
            moment.hour,
            moment.minute,
            moment.second,
            moment.microsecond,
            tzinfo=moment.tzinfo,
            fold=moment.fold,
        )


def _install_cash_drawer() -> None:
    """Desk-clock the cash drawer's two direct ``datetime.now`` calls.

    A ``DeskDateTime`` subclass cannot go here: ``reconcile_cash_drawer``
    tests ``isinstance(day, datetime)``, and a plain ``datetime`` day
    passed by a caller is not an instance of the subclass. Thin
    wrappers supply the desk day and the desk local zone instead and
    leave every other line of the original functions in charge.
    """
    from kitward import cash_drawer

    original_timezone = cash_drawer._timezone
    original_reconcile = cash_drawer.reconcile_cash_drawer

    def desk_timezone(tz: str | tzinfo) -> tuple[tzinfo, str]:
        name = tz.strip() if isinstance(tz, str) else ""
        if not isinstance(tz, tzinfo) and (not name or name.lower() == "local"):
            local = now().astimezone().tzinfo
            assert local is not None  # astimezone() always attaches one
            return local, "local"
        return original_timezone(tz)

    def desk_reconcile(
        store: Store,
        *,
        day: date | str | None = None,
        tz: str | tzinfo = "local",
        opening_cents: int = 0,
        counts: Mapping[int, int] | None = None,
    ) -> dict[str, Any]:
        if day is None:
            zone, _zone_name = desk_timezone(tz)
            day = today(zone)
        return original_reconcile(store, day=day, tz=tz, opening_cents=opening_cents, counts=counts)

    cash_drawer._timezone = desk_timezone
    # Modules that imported the function by name before this install
    # (test modules do, at collection) hold their own binding of it.
    for module in list(sys.modules.values()):
        if getattr(module, "reconcile_cash_drawer", None) is original_reconcile:
            module.reconcile_cash_drawer = desk_reconcile  # type: ignore[attr-defined]


def install() -> None:
    """Point the program's one time source at the desk clock.

    Called once by the autouse session fixture in conftest, before
    any test runs. Modules imported afterwards bind the desk clock
    from ``kitward.store``; the direct-``datetime.now`` modules are
    imported here so their patch is in place whenever they load.
    """
    from kitward import (
        cli,
        kit_availability,
        lost_property,
        observability_render,
        store,
        trade_accounts,
        webui,
    )

    original_utc_now = store.utc_now
    if original_utc_now is not now:
        for module in list(sys.modules.values()):
            if module is None or not getattr(module, "__name__", "").startswith("kitward"):
                continue
            if getattr(module, "utc_now", None) is original_utc_now:
                module.utc_now = now  # type: ignore[attr-defined]
        store.utc_now = now
    store.shop_today = shop_today

    cli._now = now
    for module in (kit_availability, lost_property, observability_render, trade_accounts, webui):
        module.datetime = DeskDateTime  # type: ignore[attr-defined]
    _install_cash_drawer()


__all__ = [
    "SHOP_TODAY",
    "START_DAY",
    "DeskDateTime",
    "install",
    "now",
    "shop_today",
    "today",
]
