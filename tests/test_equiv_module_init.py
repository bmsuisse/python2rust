"""Module-level code: Python runs it once at import, so the Rust harness runs `py2rs_module_init`
(idempotent, import-time statements and values only) before any call, and never `py2rs_main`, which
also runs the `if __name__ == "__main__":` body that an import does not run."""

from __future__ import annotations

import shutil

import pytest

from python2rust.verify.equiv.harness import HarnessPlan, harness_source
from tests.conftest import run_cli

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")

STATEFUL = (
    "LIMITS = {'a': 1, 'b': 2}\n"
    "TOTAL: int = sum([1, 2, 3])\n"
    "\n\n"
    "def bump(x: int) -> int:\n"
    "    return x + TOTAL + LIMITS['a']\n"
    "\n\n"
    "print('imported')\n"
    "\n"
    "if __name__ == '__main__':\n"
    "    print(bump(1))\n"
)


def test_the_harness_calls_every_module_init_and_never_the_main_block():
    plan = HarnessPlan(
        modules=["m000", "app::util"],
        init_calls=["m000::py2rs_module_init", "app::util::py2rs_module_init"],
    )
    src = harness_source(plan)
    assert "m000::py2rs_module_init();" in src and "app::util::py2rs_module_init();" in src
    assert src.index("m000::py2rs_module_init") < src.index(
        "app::util::py2rs_module_init"
    )  # module order
    assert "py2rs_main()" not in src and "py2rs_main_block" not in src
    assert "catch_unwind" in src.split("fn module_init")[1].split("fn dispatch")[0]
    assert "use python2rust_check::{app, m000};" in src


def test_without_module_init_the_harness_has_an_empty_init():
    src = harness_source(HarnessPlan(modules=["m000"]))
    assert "fn module_init() -> bool" in src and "py2rs_module_init" not in src


@needs_cargo
def test_a_function_that_reads_module_state_is_equivalent(tmp_path, target_dir):
    py = tmp_path / "stateful.py"
    py.write_text(STATEFUL, encoding="utf-8")
    (tmp_path / "report.toml").write_text('[equivalence]\nbigint = "report"\n', encoding="utf-8")
    r = run_cli(
        "verify", str(py), "--level", "equiv", "--run-python", "--json", "--quiet",
        "--equiv-inputs", "15", "--project", str(tmp_path), "--target-dir", target_dir,
        "--config", str(tmp_path / "report.toml"),
    )  # fmt: skip
    doc = r.json
    fns = {f["function"]: f for f in doc["files"][0]["functions"] if f["kind"] == "function"}
    assert fns["bump"]["equiv"] == "passed", fns["bump"]
    assert fns["bump"]["equiv_inputs"] >= 15


def test_the_harness_crate_gets_the_runtime_with_the_reported_features_even_without_defaults(
    monkeypatch,
):
    """The std-only table (PYTHON2RUST_NO_DEFAULT_DEPS) must still carry what the translation needs."""
    from python2rust.verify import check
    from python2rust.verify.equiv.harness import harness_dependencies

    monkeypatch.setenv(check.NO_DEFAULT_DEPS_ENV, "1")
    mods = [
        check.CheckModule(
            "a.rs",
            "",
            required_crates={"python2rust-rt": {"version": "0.1", "features": ["regex"]}},
        )
    ]
    deps = harness_dependencies(None, mods)
    assert "path" in deps["python2rust-rt"] and deps["python2rust-rt"]["features"] == ["regex"]
    assert "serde_json" in deps and "indexmap" in deps  # what the harness itself needs


@needs_cargo
def test_errors_from_the_runtime_error_type_are_compared_by_their_python_kind(tmp_path, target_dir):
    """Err(rt::PyError) carries the exception kind; its Debug text only starts with the struct name."""
    py = tmp_path / "raises.py"
    py.write_text(
        "def checked(a: int) -> int:\n    if a < 0:\n        raise ValueError('negative')\n    return a\n",
        encoding="utf-8",
    )
    (tmp_path / "report.toml").write_text('[equivalence]\nbigint = "report"\n', encoding="utf-8")
    r = run_cli(
        "verify", str(py), "--level", "equiv", "--run-python", "--json", "--quiet",
        "--equiv-inputs", "20", "--project", str(tmp_path), "--target-dir", target_dir,
        "--config", str(tmp_path / "report.toml"),
    )  # fmt: skip
    fn = next(f for f in r.json["files"][0]["functions"] if f["function"] == "checked")
    assert fn["equiv"] == "passed", fn.get("equiv_counterexample")
