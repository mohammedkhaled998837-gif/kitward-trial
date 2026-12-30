#!/usr/bin/env python3
"""Measure duplicated Python code without modifying anything.

The checker is deliberately small and deterministic. It reports:

* exact duplicate lines, both raw and after removing boilerplate lines;
* distinct repeated blocks of six filtered lines; and
* near-duplicate functions, using Jaccard similarity over token sets
  extracted from each function body with :mod:`ast`.

A duplicate line is every occurrence after the first occurrence of the
same stripped line. Thus a line appearing three times contributes two
duplicate lines. Percentages use that count as the numerator. The raw
percentage uses every non-blank, non-comment line as its denominator;
the filtered percentage excludes boilerplate from both the numerator
and the denominator.

Only the Python standard library is used.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_PATHS = ("src", "tests")
BLOCK_SIZE = 6
SIMILARITY_THRESHOLD = 0.80
MIN_FUNCTION_TOKENS = 10
MIN_FUNCTION_STATEMENTS = 3
MAX_BLOCK_EXAMPLES = 20

# Lines whose repetition says nothing about copied logic. Imports and
# decorators are recognised by pattern below; this set covers the short
# structural lines that recur in almost every Python module.
BOILERPLATE_LINES = frozenset(
    {
        '"""',
        "'''",
        "break",
        "continue",
        "else:",
        "finally:",
        "pass",
        "raise",
        "return",
        "return False",
        "return None",
        "return True",
        "try:",
    }
)

_BRACKET_ONLY = re.compile(r"^[)\]}(\[{]+,?$")
_MAIN_GUARD = re.compile(r"^if __name__ == (['\"])__main__\1:$")
_FROM_IMPORT = re.compile(r"^from\s+\S+\s+import\s+")


@dataclass(frozen=True)
class CountedLine:
    """One non-blank, non-comment source line."""

    path: str
    number: int
    text: str
    boilerplate: bool


@dataclass(frozen=True)
class FunctionTokens:
    """The token set extracted from one function body."""

    label: str
    tokens: frozenset[str]


class DuplicationError(Exception):
    """Raised when an input cannot be measured."""


def is_boilerplate(line: str) -> bool:
    """Return whether a stripped line is structural boilerplate."""

    if line in BOILERPLATE_LINES:
        return True
    if _BRACKET_ONLY.fullmatch(line):
        return True
    if line.startswith("import ") or _FROM_IMPORT.match(line):
        return True
    if line.startswith("@"):
        return True
    return bool(_MAIN_GUARD.fullmatch(line))


def collect_files(paths: Sequence[str | Path]) -> list[Path]:
    """Expand files and directories into a sorted list of Python files."""

    files: list[Path] = []
    for raw_path in paths:
        path = Path(raw_path)
        if path.is_file():
            if path.suffix != ".py":
                raise DuplicationError(f"not a Python file: {path}")
            files.append(path)
        elif path.is_dir():
            files.extend(sorted(path.rglob("*.py")))
        else:
            raise DuplicationError(f"path does not exist: {path}")
    # Sorting by the displayed path makes every report reproducible,
    # regardless of the order in which roots were supplied.
    return sorted(set(files), key=lambda item: str(item))


def read_counted_lines(path: Path) -> list[CountedLine]:
    """Read the lines from one file that participate in the measurement."""

    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise DuplicationError(f"cannot read {path}: {exc}") from exc

    counted: list[CountedLine] = []
    for number, raw_line in enumerate(source.splitlines(), start=1):
        text = raw_line.strip()
        if not text or text.startswith("#"):
            continue
        counted.append(
            CountedLine(
                path=str(path),
                number=number,
                text=text,
                boilerplate=is_boilerplate(text),
            )
        )
    return counted


def _duplicate_count(lines: Iterable[CountedLine]) -> int:
    counts = Counter(line.text for line in lines)
    return sum(count - 1 for count in counts.values() if count > 1)


def _percent(part: int, whole: int) -> float:
    if whole == 0:
        return 0.0
    return round(part * 100.0 / whole, 4)


def _repeated_blocks(
    lines_by_file: dict[str, list[CountedLine]],
    block_size: int,
) -> dict[str, Any]:
    occurrences: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    for path in sorted(lines_by_file):
        filtered = [line for line in lines_by_file[path] if not line.boilerplate]
        for index in range(len(filtered) - block_size + 1):
            window = filtered[index : index + block_size]
            key = tuple(line.text for line in window)
            occurrences[key].append({"path": path, "line": window[0].number})

    repeated = {key: places for key, places in occurrences.items() if len(places) > 1}
    ordered = sorted(repeated.items(), key=lambda item: (-len(item[1]), item[0]))
    examples = [
        {
            "count": len(places),
            "locations": sorted(places, key=lambda place: (place["path"], place["line"])),
            "lines": list(key),
        }
        for key, places in ordered[:MAX_BLOCK_EXAMPLES]
    ]
    occurrence_count = sum(len(places) for places in repeated.values())
    return {
        "block_size": block_size,
        "distinct": len(repeated),
        "occurrences": occurrence_count,
        "extra_occurrences": occurrence_count - len(repeated),
        "examples": examples,
    }


def _is_docstring(statement: ast.stmt) -> bool:
    return (
        isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Constant)
        and isinstance(statement.value.value, str)
    )


def _body_tokens(statements: Sequence[ast.stmt]) -> frozenset[str]:
    tokens: set[str] = set()
    stack: list[ast.AST] = list(statements)
    while stack:
        node = stack.pop()
        # A nested definition is measured as its own function; folding
        # its body into the enclosing function would double-count it.
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            tokens.add(f"nested:{type(node).__name__}:{node.name}")
            continue
        tokens.add(type(node).__name__)
        if isinstance(node, ast.Name):
            tokens.add(f"name:{node.id}")
        elif isinstance(node, ast.Attribute):
            tokens.add(f"attr:{node.attr}")
        elif isinstance(node, ast.arg):
            tokens.add(f"arg:{node.arg}")
        elif isinstance(node, ast.keyword) and node.arg is not None:
            tokens.add(f"keyword:{node.arg}")
        elif isinstance(node, ast.Constant):
            tokens.add(f"const:{type(node.value).__name__}:{node.value!r}")
        stack.extend(ast.iter_child_nodes(node))
    return frozenset(tokens)


def _functions_in_tree(
    tree: ast.Module,
    path: str,
) -> list[FunctionTokens]:
    found: list[FunctionTokens] = []

    def visit(node: ast.AST, scope: tuple[str, ...]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                visit(child, (*scope, child.name))
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qualified = ".".join((*scope, child.name))
                body = [stmt for stmt in child.body if not _is_docstring(stmt)]
                tokens = _body_tokens(body)
                if len(body) >= MIN_FUNCTION_STATEMENTS and len(tokens) >= MIN_FUNCTION_TOKENS:
                    found.append(
                        FunctionTokens(
                            label=f"{path}:{child.lineno}:{qualified}",
                            tokens=tokens,
                        )
                    )
                visit(child, (*scope, child.name))
            else:
                visit(child, scope)

    visit(tree, ())
    return found


def _near_duplicate_functions(
    files: Sequence[Path],
    threshold: float,
) -> dict[str, Any]:
    functions: list[FunctionTokens] = []
    for path in files:
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(path))
        except (OSError, UnicodeDecodeError, SyntaxError) as exc:
            raise DuplicationError(f"cannot parse {path}: {exc}") from exc
        functions.extend(_functions_in_tree(tree, str(path)))

    functions.sort(key=lambda function: function.label)
    pairs: list[dict[str, Any]] = []
    for index, first in enumerate(functions):
        for second in functions[index + 1 :]:
            union = first.tokens | second.tokens
            if not union:
                continue
            similarity = len(first.tokens & second.tokens) / len(union)
            if similarity >= threshold:
                pairs.append(
                    {
                        "first": first.label,
                        "second": second.label,
                        "similarity": round(similarity, 4),
                    }
                )
    pairs.sort(key=lambda pair: (-pair["similarity"], pair["first"], pair["second"]))
    return {
        "threshold": threshold,
        "functions_considered": len(functions),
        "count": len(pairs),
        "pairs": pairs,
    }


def measure(
    paths: Sequence[str | Path] = DEFAULT_PATHS,
    *,
    block_size: int = BLOCK_SIZE,
    similarity_threshold: float = SIMILARITY_THRESHOLD,
) -> dict[str, Any]:
    """Measure duplication below the supplied files or directories."""

    if block_size < 1:
        raise DuplicationError("block size must be at least 1")
    if not 0.0 <= similarity_threshold <= 1.0:
        raise DuplicationError("similarity threshold must be between 0 and 1")

    files = collect_files(paths)
    lines_by_file = {str(path): read_counted_lines(path) for path in files}
    all_lines = [line for path in sorted(lines_by_file) for line in lines_by_file[path]]
    filtered_lines = [line for line in all_lines if not line.boilerplate]

    duplicate_lines = _duplicate_count(all_lines)
    filtered_duplicate_lines = _duplicate_count(filtered_lines)
    return {
        "files": len(files),
        "total_lines": len(all_lines),
        "duplicate_lines": duplicate_lines,
        "raw_duplicate_percent": _percent(duplicate_lines, len(all_lines)),
        "filtered_lines": len(filtered_lines),
        "filtered_duplicate_lines": filtered_duplicate_lines,
        "filtered_duplicate_percent": _percent(
            filtered_duplicate_lines,
            len(filtered_lines),
        ),
        "repeated_blocks": _repeated_blocks(lines_by_file, block_size),
        "near_duplicate_functions": _near_duplicate_functions(
            files,
            similarity_threshold,
        ),
    }


def render_text(report: dict[str, Any]) -> str:
    """Render a measurement report as plain text."""

    blocks = report["repeated_blocks"]
    functions = report["near_duplicate_functions"]
    lines = [
        f"files: {report['files']}",
        f"counted lines: {report['total_lines']}",
        (
            f"duplicate lines (raw): {report['duplicate_lines']} "
            f"({report['raw_duplicate_percent']:.4f}%)"
        ),
        f"filtered lines: {report['filtered_lines']}",
        (
            f"duplicate lines (filtered): {report['filtered_duplicate_lines']} "
            f"({report['filtered_duplicate_percent']:.4f}%)"
        ),
        (
            f"repeated {blocks['block_size']}-line blocks: {blocks['distinct']} distinct, "
            f"{blocks['occurrences']} occurrences"
        ),
        (
            f"near-duplicate function pairs (>={functions['threshold']:.2f}): "
            f"{functions['count']} of {functions['functions_considered']} functions"
        ),
    ]
    for pair in functions["pairs"]:
        lines.append(f"  {pair['similarity']:.4f}  {pair['first']}  <->  {pair['second']}")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Measure exact and near duplication in Python source."
    )
    parser.add_argument(
        "paths",
        nargs="*",
        default=list(DEFAULT_PATHS),
        help="Python files or directories to measure (default: src tests)",
    )
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="output format (default: text)",
    )
    parser.add_argument(
        "--max-filtered-percent",
        type=float,
        default=None,
        metavar="PERCENT",
        help="exit 1 when filtered duplication is above this ceiling",
    )
    parser.add_argument(
        "--block-size",
        type=int,
        default=BLOCK_SIZE,
        help=f"repeated-block size in filtered lines (default: {BLOCK_SIZE})",
    )
    parser.add_argument(
        "--similarity-threshold",
        type=float,
        default=SIMILARITY_THRESHOLD,
        help=f"function similarity threshold (default: {SIMILARITY_THRESHOLD})",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the checker and return its process exit code."""

    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.max_filtered_percent is not None and not (0.0 <= args.max_filtered_percent <= 100.0):
        parser.error("--max-filtered-percent must be between 0 and 100")
    if args.block_size < 1:
        parser.error("--block-size must be at least 1")
    if not 0.0 <= args.similarity_threshold <= 1.0:
        parser.error("--similarity-threshold must be between 0 and 1")

    try:
        report = measure(
            args.paths,
            block_size=args.block_size,
            similarity_threshold=args.similarity_threshold,
        )
    except DuplicationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.format == "json":
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(render_text(report))

    if (
        args.max_filtered_percent is not None
        and report["filtered_duplicate_percent"] > args.max_filtered_percent
    ):
        print(
            "filtered duplication "
            f"{report['filtered_duplicate_percent']:.4f}% exceeds ceiling "
            f"{args.max_filtered_percent:.4f}%",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
