"""The README's construct status is generated from `python2rust constructs`; it must not drift."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def tool():
    spec = importlib.util.spec_from_file_location(
        "readme_constructs", ROOT / "tools" / "readme_constructs.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_readme_block_equals_what_the_core_reports(tool):
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    start, end = text.index(tool.BEGIN), text.index(tool.END) + len(tool.END)
    assert text[start:end] == tool.render(), "run: uv run python tools/readme_constructs.py --write"


def test_the_block_counts_every_construct_exactly_once(tool):
    from python2rust.report.constructs import constructs_doc

    rows = constructs_doc()["constructs"]
    block = tool.render(rows)
    assert f"{len(rows)} constructs" in block
    assert sum(1 for r in rows if r["status"] == "todo") == int(
        block.split("**")[5].split()[0]
    )  # "<n> explicit TODO"


def test_an_area_the_table_does_not_know_still_shows_up(tool):
    rows = [{"id": "newarea.thing", "name": "Thing", "status": "todo", "phase": "0.2", "codes": []}]
    assert "| newarea | 0 | 0 | 1 |" in tool.render(rows)
