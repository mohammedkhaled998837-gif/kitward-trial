from __future__ import annotations

import importlib.util
import json
import sys
import textwrap
from pathlib import Path
from types import ModuleType

import pytest

TOOL_PATH = Path(__file__).resolve().parents[1] / "tools" / "duplication.py"


def load_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("duplication_tool", TOOL_PATH)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Dataclass processing looks the module up in sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


tool = load_tool()


def write(path: Path, source: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return path


def test_exact_raw_and_filtered_percentages(tmp_path: Path) -> None:
    write(
        tmp_path / "a.py",
        """\
        import os
        from helpers import thing
        value = 1
        value = 2
        try:
            # A comment is not counted.
            value = 1
        finally:
            pass
        unique_a = 10
        """,
    )
    write(
        tmp_path / "b.py",
        """\
        import sys
        value = 1
        value = 2
        try:
            pass
        finally:
            pass
        unique_b = 20
        """,
    )

    report = tool.measure([tmp_path])

    assert report["files"] == 2
    assert report["total_lines"] == 17
    # value=1 and "pass" each occur three times (two duplicates
    # each); value=2, "try:" and "finally:" each occur twice.
    assert report["duplicate_lines"] == 7
    assert report["raw_duplicate_percent"] == 41.1765
    # Imports, "try:", "finally:" and "pass" leave the filtered set.
    assert report["filtered_lines"] == 7
    assert report["filtered_duplicate_lines"] == 3
    assert report["filtered_duplicate_percent"] == 42.8571


def test_boilerplate_recognition() -> None:
    assert tool.is_boilerplate("import os")
    assert tool.is_boilerplate("from pathlib import Path")
    assert tool.is_boilerplate(")")
    assert tool.is_boilerplate("],")
    assert tool.is_boilerplate("@dataclass(frozen=True)")
    assert tool.is_boilerplate('if __name__ == "__main__":')
    assert tool.is_boilerplate("else:")
    assert not tool.is_boilerplate("value = compute()")
    assert not tool.is_boilerplate("return value")


def test_repeated_six_line_block(tmp_path: Path) -> None:
    shared = """\
        alpha = 1
        bravo = 2
        charlie = 3
        delta = 4
        echo = 5
        foxtrot = 6
        """
    write(tmp_path / "a.py", shared + "unique_a = 7\n")
    write(tmp_path / "b.py", shared + "unique_b = 8\n")

    report = tool.measure([tmp_path])
    blocks = report["repeated_blocks"]

    assert blocks["block_size"] == 6
    assert blocks["distinct"] == 1
    assert blocks["occurrences"] == 2
    assert blocks["extra_occurrences"] == 1
    assert blocks["examples"][0]["count"] == 2
    assert [place["line"] for place in blocks["examples"][0]["locations"]] == [1, 1]
    assert blocks["examples"][0]["lines"][0] == "alpha = 1"


def test_five_repeated_lines_are_not_a_block(tmp_path: Path) -> None:
    shared = """\
        alpha = 1
        bravo = 2
        charlie = 3
        delta = 4
        echo = 5
        """
    write(tmp_path / "a.py", shared + "unique_a = 6\n")
    write(tmp_path / "b.py", shared + "unique_b = 7\n")

    report = tool.measure([tmp_path])

    assert report["repeated_blocks"]["distinct"] == 0
    assert report["repeated_blocks"]["occurrences"] == 0


def test_near_duplicate_function_detection(tmp_path: Path) -> None:
    write(
        tmp_path / "sample.py",
        """\
        def first(value):
            total = value + 1
            doubled = total * 2
            return doubled - 3


        def second(value):
            total = value + 1
            doubled = total * 2
            return doubled - 3


        def different(value):
            text = str(value)
            parts = text.split("-")
            return ",".join(parts)
        """,
    )

    report = tool.measure([tmp_path])
    functions = report["near_duplicate_functions"]

    assert functions["functions_considered"] == 3
    assert functions["count"] == 1
    pair = functions["pairs"][0]
    assert pair["similarity"] == 1.0
    assert pair["first"].endswith(":first")
    assert pair["second"].endswith(":second")


def test_ceiling_exit_codes_and_json_output(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write(tmp_path / "a.py", "value = 1\nunique_a = 2\n")
    write(tmp_path / "b.py", "value = 1\nunique_b = 3\n")
    # One of the four filtered lines is a duplicate, so duplication
    # is exactly 25%.
    assert tool.main([str(tmp_path), "--max-filtered-percent", "25"]) == 0
    capsys.readouterr()

    assert tool.main([str(tmp_path), "--max-filtered-percent", "24.9999"]) == 1
    captured = capsys.readouterr()
    assert "exceeds ceiling" in captured.err

    assert tool.main([str(tmp_path), "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["filtered_duplicate_percent"] == 25.0
    assert report["repeated_blocks"]["block_size"] == 6


def test_missing_path_and_bad_ceiling(tmp_path: Path) -> None:
    assert tool.main([str(tmp_path / "missing")]) == 2
    with pytest.raises(SystemExit) as raised:
        tool.main([str(tmp_path), "--max-filtered-percent", "101"])
    assert raised.value.code == 2


def test_empty_tree_measures_zero(tmp_path: Path) -> None:
    report = tool.measure([tmp_path])

    assert report["files"] == 0
    assert report["total_lines"] == 0
    assert report["raw_duplicate_percent"] == 0.0
    assert report["filtered_duplicate_percent"] == 0.0
    assert report["near_duplicate_functions"]["count"] == 0
    assert tool.main([str(tmp_path), "--max-filtered-percent", "0"]) == 0
