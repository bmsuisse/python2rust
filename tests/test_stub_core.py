"""The few tests that run the CLI's operations against the stand-in core (tests/_stub_core.py).

They prove the CLI only relies on the published core contract. Everything else in the suite runs
against the real translator.
"""

from __future__ import annotations

import dataclasses

import jsonschema
import pytest

from python2rust import _core
from python2rust.cli import ops
from python2rust.cli.inputs import Source
from python2rust.core import Diagnostic, Todo
from python2rust.report.schemas import SCHEMAS
from tests import _stub_core

pytestmark = pytest.mark.stub


@pytest.fixture(autouse=True)
def stub_core():
    _core.set_core(_stub_core)
    yield
    _core.set_core(None)


def src(text: str) -> Source:
    return Source("m.py", "m.py", text, None)


def test_the_stub_speaks_the_real_contract():
    names = lambda cls: [f.name for f in dataclasses.fields(cls)]  # noqa: E731
    assert names(_stub_core.Diagnostic) == names(Diagnostic)
    assert names(_stub_core.Todo) == names(Todo)


def test_translate_document_from_the_stub_validates():
    clean = "def add(a: int, b: int) -> int:\n    return a + b\n"
    dynamic = "def get(o, n: str):\n    return getattr(o, n)\n"
    entries = ops.run_translate([src(clean), Source("d.py", "d.py", dynamic, None)], None)
    assert [e["status"] for e in entries] == ["clean", "todo"]
    doc, code = ops.translate_doc(entries)
    jsonschema.validate(doc, SCHEMAS["translate"])
    assert code == 1 and doc["summary"]["todo_count"] == 1 and doc["summary"]["drift_count"] == 0
    assert _core.core_name() == "tests._stub_core"


def test_constructs_come_from_whatever_core_is_active():
    from python2rust.report import constructs

    doc = constructs.constructs_doc()
    jsonschema.validate(doc, SCHEMAS["constructs"])
    assert doc["constructs"] == _stub_core.CONSTRUCTS
