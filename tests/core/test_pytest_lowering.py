"""pytest/unittest/doctest lowering: goldens elsewhere; here the tests must run and agree with Python."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from conftest import DATA, ROOT
from rustcheck import run_cargo_tests

from python2rust.core import Config, translate_source

TRANSLATED = ["pytest_shapes", "unittest_shapes"]


def _translate(stem: str, source: str | None = None):
    text = source if source is not None else (DATA / f"{stem}.py").read_text(encoding="utf-8")
    return translate_source(text, f"{stem}.py", Config())


@pytest.mark.parametrize("stem", TRANSLATED)
def test_synthetic_tests_pass_in_python(stem: str) -> None:
    """The oracle itself is sound: the Python tests pass under their own framework."""
    cmd = (
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(DATA / f"{stem}.py")]
        if stem.startswith("pytest")
        else [sys.executable, "-m", "unittest", "-q", str(DATA / f"{stem}.py")]
    )
    done = subprocess.run(cmd, capture_output=True, text=True, check=False, cwd=ROOT)
    assert done.returncode == 0, done.stdout + done.stderr
    doc = subprocess.run(
        [sys.executable, "-m", "doctest", str(DATA / f"{stem}.py")],
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=False,
    )
    assert doc.returncode == 0, doc.stdout + doc.stderr


@pytest.mark.parametrize("stem", TRANSLATED)
@pytest.mark.parametrize("release", [False, True], ids=["debug", "release"])
@pytest.mark.rustc
def test_translated_tests_run_and_pass(
    stem: str, release: bool, tmp_path: Path, target_dir: Path
) -> None:
    result = _translate(stem)
    assert not result.todos and result.tests
    ok, output = run_cargo_tests({stem: result.rust}, tmp_path, target_dir, release)
    assert ok, output[-3000:]
    for entry in result.tests:
        assert entry["status"] == "translated", entry
        assert f"{stem}::tests::{entry['rust_name']} ... ok" in output, entry


@pytest.mark.rustc
def test_translated_tests_fail_for_wrong_code(tmp_path: Path, target_dir: Path) -> None:
    """The translated tests are a real oracle: a wrong implementation makes them fail."""
    source = (
        (DATA / "pytest_shapes.py")
        .read_text(encoding="utf-8")
        .replace("return a + b", "return a - b")
    )
    result = _translate("pytest_shapes", source)
    ok, output = run_cargo_tests({"pytest_shapes": result.rust}, tmp_path, target_dir)
    assert (
        not ok and "test_add ... FAILED" in output and "test_add_table_case_0 ... FAILED" in output
    )
    assert "assert add(1, 2) == 3" in output  # the failure message names the Python assertion


def test_stable_test_ids_and_rows() -> None:
    r = _translate("pytest_shapes")
    by_id = {e["py_id"]: e for e in r.tests}
    assert by_id["pytest_shapes.py::test_add"]["rust_name"] == "test_add"
    assert by_id["pytest_shapes.py::test_add_table[2]"]["rust_name"] == "test_add_table_case_2"
    assert by_id["pytest_shapes.py::TestMath::test_add"]["rust_name"] == "test_math_test_add"
    assert by_id["pytest_shapes.py::double (doctest)"]["rust_name"] == "doctest_double"
    assert len([i for i in by_id if "::test_product[" in i]) == 4  # stacked parametrize: 2 x 2
    assert r.stats["test.translated"] == len(r.tests) and "test.dropped" not in r.stats


def test_dropped_tests_are_visible() -> None:
    r = _translate("pytest_dropped")
    status = {e["py_id"].split("::")[-1]: e["status"] for e in r.tests}
    assert status["test_tmp"] == status["test_monkey"] == status["test_async"] == "dropped"
    assert status["test_skipped"] == status["test_unknown_param"] == "dropped"
    assert status["test_partial"] == "partial" and status["test_user_exception"] == "translated"
    assert (
        r.stats["test.dropped"] == 5
        and r.stats["test.partial"] >= 3
        and r.stats["test.translated"] >= 2
    )
    dropped = [d for d in r.drift if d["code"] == "PY2RS053"]
    assert any("test.dropped" in (d["construct"] or "") for d in dropped)
    assert any("match=" in (d["construct"] or "") for d in dropped)  # weakened, not dropped
    assert sum(t.code == "PY2RS052" for t in r.todos) >= 5
    assert all(f"fn py2rs_todo_{t.id}" in r.rust for t in r.todos if t.kind == "test")


def test_doctests_with_non_literal_output_are_dropped_not_guessed() -> None:
    r = _translate("doctest_dropped")
    assert {e["status"] for e in r.tests} == {"dropped"} and r.stats["test.dropped"] == 2


def test_tests_flag_off_leaves_test_code_alone() -> None:
    src = (DATA / "pytest_shapes.py").read_text(encoding="utf-8")
    r = translate_source(src, "pytest_shapes.py", Config(tests=False))
    assert "mod tests" not in r.rust and not r.tests
