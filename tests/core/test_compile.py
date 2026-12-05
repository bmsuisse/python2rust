"""Compile checks: every zero-TODO golden output must pass `cargo check` (scratch crate)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from conftest import DATA, ROOT, config_for
from rustcheck import check_modules, check_with_dependencies
from test_programs import KNOWN_FAILING

from python2rust.core import Config, render_api_docs, translate_source
from python2rust.core.emit import render_module
from python2rust.core.ir import nodes as ir
from python2rust.core.ir.rtypes import INT, STR, T

pytestmark = pytest.mark.rustc


def _clean_outputs() -> tuple[dict[str, str], dict[str, tuple[str, ...]]]:
    modules: dict[str, str] = {}
    schemas: dict[str, tuple[str, ...]] = {}
    for py in [*sorted(DATA.glob("*.py")), *sorted((DATA / "programs").glob("*.py"))]:
        if py.stem.startswith("hostile_huge"):
            continue
        if py.parent.name == "programs" and py.stem in KNOWN_FAILING:
            continue  # not fixed yet (strict xfail in test_programs)
        name = f"prog_{py.stem}" if py.parent.name == "programs" else py.stem
        r = translate_source(py.read_text(encoding="utf-8"), py.name, config_for(py.stem))
        if not r.todos:
            modules[name] = r.rust
            if r.schemas:
                schemas[name] = r.schemas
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


def _enclosing_item(rust: str, line: int) -> str:
    """The top-level item (from its first non-attribute line to the next blank line) of `line`."""
    lines = rust.splitlines()
    start = line - 1
    while start > 0 and lines[start - 1].strip():
        start -= 1
    end = line
    while end < len(lines) and lines[end].strip():
        end += 1
    return "\n".join(lines[start:end])


ITEM_NAME = re.compile(
    r"^\s*(?:pub(?:\([a-z]+\))?\s+)?(?:async\s+)?(?:fn|struct|enum|static|const|type)\s+(\w+)"
    r"|^\s*impl\b.*\bfor\s+(\w+)",
    re.M,
)


def test_compile_errors_only_happen_in_items_that_are_not_clean(
    tmp_path: Path, target_dir: Path
) -> None:
    """A function or model that is counted clean must compile: every compiler error of a fixture,
    program or review repro sits in an item with a TODO or one the result lists as not clean."""
    outputs: dict[str, str] = {}
    unclean: dict[str, set[str]] = {}
    sources = [*sorted(DATA.glob("*.py")), *sorted((DATA / "programs").glob("*.py"))]
    for py in sources:
        if py.stem.startswith("hostile_huge"):
            continue
        r = translate_source(py.read_text(encoding="utf-8"), py.name, config_for(py.stem))
        name = f"prog_{py.stem}" if py.parent.name == "programs" else py.stem
        if r.todos or r.not_clean:
            outputs[name], unclean[name] = r.rust, set(r.not_clean)
    errors = check_modules(outputs, tmp_path, target_dir)
    bad = []
    for name, found in errors.items():
        for err in found:
            item = _enclosing_item(outputs[name], int(err.split(":")[0]))
            m = ITEM_NAME.search(item)
            own = (m.group(1) or m.group(2)) if m else None
            marked = "todo!(" in item or "Py2rsUnmapped" in item or "python2rust t" in item
            if not marked and own not in unclean[name]:
                bad.append(f"{name}:{err} in {own}")
    assert not bad, bad[:10]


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


def test_required_crates_and_features_are_exact(tmp_path: Path, target_dir: Path) -> None:
    """The generated Cargo.toml dependencies (only what the output needs) are enough to compile it."""
    from python2rust.core import render_dependencies

    src = (DATA / "equiv_stdlib.py").read_text(encoding="utf-8")
    result = translate_source(src, "equiv_stdlib.py", Config())
    assert result.required_features == ("base64", "hash", "regex")
    assert {"python2rust-rt", "uuid", "tracing"} <= set(result.required_crates)
    assert result.required_crates["python2rust-rt"]["features"] == ["base64", "hash", "regex"]
    assert "tokio" not in result.required_crates and "chrono" not in result.required_crates
    deps = render_dependencies(result.required_crates, rt_path=(ROOT / "rt").as_posix())
    ok, out = check_with_dependencies({"equiv_stdlib": result.rust}, deps, tmp_path, target_dir)
    assert ok, out[-2000:]


def test_plain_output_needs_no_optional_features() -> None:
    result = translate_source("def f(a: int) -> int:\n    return a + 1\n", "f.py", Config())
    assert result.required_features == () and set(result.required_crates) == {"python2rust-rt"}
    assert result.required_crates["python2rust-rt"]["features"] == []


def test_feature_helpers_are_unavailable_when_vendored() -> None:
    src = "import re\n\n\ndef f(s: str) -> str:\n    return re.sub('a', 'b', s)\n"
    result = translate_source(src, "f.py", Config(vendor_runtime=True))
    assert [t.code for t in result.todos] == ["PY2RS010"] and "vendor_runtime" in result.todos[
        0
    ].rust_context
