"""Compile checks: every zero-TODO golden output must pass `cargo check` (scratch crate)."""

from __future__ import annotations

from pathlib import Path

import pytest
from rustcheck import check_modules

from conftest import DATA, config_for
from python2rust.core import ir, render_api_docs, translate_source
from python2rust.core.emit import render_module
from python2rust.core.rtypes import INT, STR, T

pytestmark = pytest.mark.rustc


def _clean_outputs() -> tuple[dict[str, str], dict[str, tuple[str, ...]]]:
    modules: dict[str, str] = {}
    schemas: dict[str, tuple[str, ...]] = {}
    for py in sorted(DATA.glob("*.py")):
        if py.stem.startswith("hostile_huge"):
            continue
        r = translate_source(py.read_text(encoding="utf-8"), py.name, config_for(py.stem))
        if not r.todos:
            modules[py.stem] = r.rust
            if r.schemas:
                schemas[py.stem] = r.schemas
    return modules, schemas


def test_zero_todo_outputs_compile(tmp_path: Path, target_dir: Path) -> None:
    modules, schemas = _clean_outputs()
    assert len(modules) >= 40
    modules["api_docs"] = render_api_docs(schemas)
    errors = check_modules(modules, tmp_path, target_dir)
    failed = {name: errs[:4] for name, errs in errors.items() if errs}
    assert not failed, (
        f"{len(failed)} of {len(modules)} zero-TODO outputs fail cargo check: {failed}"
    )


def test_checker_detects_errors(tmp_path: Path, target_dir: Path) -> None:
    bad = "pub fn f() -> i64 { let x: String = 1; 2 }\n"
    good = "pub fn g() -> i64 { 1 }\n"
    errors = check_modules({"bad": bad, "good": good}, tmp_path, target_dir)
    assert errors["bad"] and not errors["good"]


def test_operation_attribute_compiles(tmp_path: Path, target_dir: Path) -> None:
    op = ir.Operation(
        "get", "/items/{id}", "get_item", "items",
        [ir.OperationParam("id", INT, "path", True, "Item id"), ir.OperationParam("q", STR, "query", False)],
        None, [ir.Response(200, "OK", STR), ir.Response(404, "Not found")], ["bearer"],
    )  # fmt: skip
    fn = ir.Function("get_item", [], T("()"), [], vis="pub ", operation=op)
    text = render_module(ir.Module(items=[fn]), "synthetic")
    assert '#[utoipa::path(get, path = "/items/{id}"' in text
    assert not check_modules({"ops": text}, tmp_path, target_dir)["ops"]


def test_vendored_runtime_is_self_contained(tmp_path: Path, target_dir: Path) -> None:
    from python2rust.core import Config

    src = (DATA / "fn_floordiv_mod.py").read_text(encoding="utf-8")
    result = translate_source(src, "fn_floordiv_mod.py", Config(vendor_runtime=True))
    assert "mod python2rust_rt" in result.rust and not result.todos
    errors = check_modules(
        {"vendored": result.rust}, tmp_path, target_dir, with_runtime_crate=False
    )
    assert not errors["vendored"]
