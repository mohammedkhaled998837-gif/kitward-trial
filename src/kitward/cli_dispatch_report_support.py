"""Shared mechanics for paired report dispatch.

Most reports come in twins: the report action returns the full
result and its ``-rows`` twin returns the flat rows for the same
result, both with the same exit status. The dispatch modules keep
the action names, the report function and its argument spec, and
the order pairs are tried in; this module only owns the twin
selection and argument building every one of those branches
repeated. No business rules live here.

An argument spec is space-separated tokens: ``W`` passes the
window (``starts_at``, ``ends_at``) positionally, ``@name`` passes
``args.name`` positionally, ``~name`` passes ``args.name`` or the
dispatch clock positionally, ``+name`` passes the JSON object read
from the file ``args.name`` names positionally, ``=True`` and
``=False`` pass that literal positionally, ``name=attr`` passes
``args.attr`` as keyword ``name`` (``name=~attr`` with the same
clock default, ``name=!attr`` negated, ``name=+attr`` the JSON
object in ``args.attr`` or ``None`` when unset, and
``name=attr|default`` or bare ``name|default`` falling back to
``default`` -- ``None`` or a literal string -- when the value is
falsy), and any other token ``name`` passes ``args.name`` as
keyword ``name``.
The common renames have one-letter tokens: ``A`` is
``as_of=args.at``, ``L`` is ``limit``, ``C`` is
``customer_code=args.customer``, ``D`` is ``depot_code=args.depot``,
``G`` is ``category_code=args.category`` and ``K`` is
``kit_code=args.kit``. A callable spec is called with the store and
the parsed arguments instead, for the rare pair whose arguments
need real code. A pair may carry a fourth item naming the result
field (dotted for nested totals) whose truthiness is the exit
status, or a callable computing it from the result.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from kitward.errors import ValidationError

Result = tuple[Any, int]
Now = Callable[[], datetime]
# How a dispatch entry builds its call arguments, and how it
# derives the exit status from the result.
Spec = str | Callable[[Any, argparse.Namespace], Any]
Status = str | Callable[[Any], Any]
# One report pair: the report function, how to flatten its result
# into rows, the argument spec for the report call, and optionally
# the status field or callable.
Pair = (
    tuple[Callable[..., Any], Callable[[Any], Any], Spec]
    | tuple[Callable[..., Any], Callable[[Any], Any], Spec, Status]
)

_RENAMES = {
    "A": ("as_of", "at"),
    "L": ("limit", "limit"),
    "C": ("customer_code", "customer"),
    "D": ("depot_code", "depot"),
    "G": ("category_code", "category"),
    "K": ("kit_code", "kit"),
}


def same_rows(result: Any) -> Any:
    """Rows function for a report with no rows twin."""
    return result


def action_of(args: argparse.Namespace) -> str:
    """The action a dispatch namespace carries, empty when unset."""
    action: str = getattr(args, "action", "")
    return action


def report_pair(
    action: str,
    result: Any,
    rows: Callable[[Any], Any],
    status: int = 0,
    *,
    rows_action: str | None = None,
) -> Result:
    """Return ``result``, or its rows for the rows twin, with ``status``.

    The caller has already matched ``action`` against the pair, so
    the rows twin is the action ending in ``-rows`` unless the twin
    is named differently and given as ``rows_action``.
    """
    if action == rows_action or (rows_action is None and action.endswith("-rows")):
        return rows(result), status
    return result, status


def _default(text: str) -> Any:
    """A spec fallback: ``None`` by name, anything else literal."""
    return None if text == "None" else text


def _build(
    spec: str,
    store: Any,
    args: argparse.Namespace,
    actor: str = "",
    now: Now | None = None,
) -> tuple[list[Any], dict[str, Any]]:
    positional: list[Any] = [store]
    keywords: dict[str, Any] = {}
    for part in spec.split():
        if part == "*":
            positional.append(actor)
        elif part == "W":
            positional += [args.starts_at, args.ends_at]
        elif part.startswith("@"):
            positional.append(getattr(args, part[1:]))
        elif part.startswith("~"):
            assert now is not None  # clock specs are only passed with a clock
            positional.append(getattr(args, part[1:]) or now())
        elif part.startswith("+"):
            positional.append(json_file(getattr(args, part[1:]), dict))
        elif part in {"=True", "=False"}:
            positional.append(part == "=True")
        elif part in _RENAMES:
            name, attr = _RENAMES[part]
            keywords[name] = getattr(args, attr)
        elif "=" in part:
            name, attr = part.split("=", 1)
            if attr.startswith("~"):
                assert now is not None  # clock specs are only passed with a clock
                keywords[name] = getattr(args, attr[1:]) or now()
            elif attr.startswith("!"):
                keywords[name] = not getattr(args, attr[1:])
            elif attr.startswith("+"):
                path = getattr(args, attr[1:])
                keywords[name] = json_file(path, dict) if path else None
            elif "|" in attr:
                attr, default = attr.split("|", 1)
                keywords[name] = getattr(args, attr) or _default(default)
            else:
                keywords[name] = getattr(args, attr)
        elif "|" in part:
            name, default = part.split("|", 1)
            keywords[name] = getattr(args, name) or _default(default)
        else:
            keywords[part] = getattr(args, part)
    return positional, keywords


def _status(result: Any, field: str | Callable[[Any], Any]) -> int:
    if callable(field):
        return 1 if field(result) else 0
    negate = field.startswith("!")
    value: Any = result
    for part in field.lstrip("!").split("."):
        value = value[part]
    return 1 if bool(value) != negate else 0


def trend_pairs(
    *entries: tuple[Any, str] | tuple[Any, str, str, str],
) -> dict[tuple[str, ...], Pair]:
    """Build a pair table for trend modules following the naming rule.

    Each entry is a trend module and its argument spec. The module
    ``kitward.<name>_trend`` owns the actions ``<name>-trend`` and
    ``<name>-trend-rows`` and exposes ``<name>_trend_report`` and
    ``<name>_trend_rows``; entries keep table order. An entry whose
    names break the rule adds the action stem and the function stem
    explicitly, as ``<stem>_trend`` with ``<stem>_trend_report`` and
    ``<stem>_trend_rows`` on the module.
    """
    pairs: dict[tuple[str, ...], Pair] = {}
    for entry in entries:
        module, spec = entry[0], entry[1]
        if len(entry) == 4:
            name, function = entry[2], entry[3]
        else:
            name = module.__name__.rsplit(".", 1)[-1]
            function = name
        action = name.replace("_", "-")
        pairs[(action, f"{action}-rows")] = (
            getattr(module, f"{function}_report"),
            getattr(module, f"{function}_rows"),
            spec,
        )
    return pairs


# One report-pair entry: the report and rows functions, the
# argument spec, and optionally the status field or callable. An
# entry whose actions break the module naming rule names both
# actions first, as a tuple.
ReportEntry = (
    tuple[Callable[..., Any], Callable[[Any], Any], Spec]
    | tuple[Callable[..., Any], Callable[[Any], Any], Spec, Status]
    | tuple[tuple[str, str], Callable[..., Any], Callable[[Any], Any], Spec]
    | tuple[tuple[str, str], Callable[..., Any], Callable[[Any], Any], Spec, Status]
)


def report_pairs(*entries: ReportEntry) -> dict[tuple[str, ...], Pair]:
    """Build a pair table from report entries, in table order.

    The report module ``kitward.<name>`` owns the actions
    ``<name>`` and ``<name>-rows`` with dashes for underscores; an
    entry whose actions break that rule names both explicitly.
    """
    pairs: dict[tuple[str, ...], Pair] = {}
    for entry in entries:
        if isinstance(entry[0], tuple):
            actions = entry[0]
            report, rows, spec = entry[1], entry[2], entry[3]
            status = entry[4] if len(entry) == 5 else None
        else:
            report, rows, spec = entry[0], entry[1], entry[2]
            status = entry[3] if len(entry) == 4 else None
            action = report.__module__.rsplit(".", 1)[-1].replace("_", "-")
            actions = (action, f"{action}-rows")
        if status is None:
            pairs[actions] = (report, rows, spec)
        else:
            pairs[actions] = (report, rows, spec, status)
    return pairs


def dispatch_pairs(
    store: Any,
    args: argparse.Namespace,
    pairs: Mapping[tuple[str, ...], Pair],
    *,
    now: Now | None = None,
) -> Result | None:
    """Try each report pair in table order; None when none owns the action."""
    action = action_of(args)
    for actions, pair in pairs.items():
        if action in actions:
            call, rows, spec = pair[0], pair[1], pair[2]
            if callable(spec):
                result = spec(store, args)
            else:
                positional, keywords = _build(spec, store, args, now=now)
                result = call(*positional, **keywords)
            status = _status(result, pair[3]) if len(pair) == 4 else 0
            rows_action = actions[-1] if len(actions) == 2 else None
            return report_pair(action, result, rows, status, rows_action=rows_action)
    return None


# One command: the function, its argument spec (``*`` passes the
# actor positionally), and optionally the status field/callable.
Command = tuple[Callable[..., Any], Spec] | tuple[Callable[..., Any], Spec, Status]


def dispatch_commands(
    store: Any,
    actor: str,
    args: argparse.Namespace,
    commands: Mapping[str, Command],
    *,
    now: Now | None = None,
) -> Result:
    """Run the command for the action; ``"*"`` is the fallback entry."""
    command = commands.get(action_of(args), commands["*"])
    call, spec = command[0], command[1]
    if callable(spec):
        result = spec(store, args)
    else:
        positional, keywords = _build(spec, store, args, actor, now)
        result = call(*positional, **keywords)
    return result, _status(result, command[2]) if len(command) == 3 else 0


def json_file(path: str, kind: type[list[Any]] | type[dict[str, Any]]) -> Any:
    """A JSON list/object file, refused typed when unreadable or wrong-shaped.

    The list reader keeps its historical split wording: an unreadable
    file is ``cannot read``, malformed JSON is ``is not valid JSON``.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValidationError(f"cannot read {path}: {exc}", code="bad_file") from exc
    except json.JSONDecodeError as exc:
        if kind is list:
            raise ValidationError(f"{path} is not valid JSON: {exc}", code="bad_file") from exc
        raise ValidationError(f"cannot read {path}: {exc}", code="bad_file") from exc
    if not isinstance(data, kind):
        shape = "list" if kind is list else "object"
        raise ValidationError(f"{path} must contain a JSON {shape}", code="bad_file")
    return data
