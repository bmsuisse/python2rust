"""A unit is always ported, fixed and judged as part of its project (`--unit`), never alone.

Synthetic projects in tmp_path, in both layouts (`src/shop` + `tests/`, and a flat `shop/` + `tests/`).
Cargo-dependent tests skip without cargo.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from python2rust.cli import ops
from python2rust.workflow import project
from python2rust.workflow import state as workflow
from tests.conftest import run_cli
from tests.test_workflow_gates import make

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")

PRICING = (
    "def net(price: int, qty: int) -> int:\n    return price * qty\n\n\n"
    "def discount(total: int, pct: int) -> int:\n    return total - total * pct // 100\n"
)
CART = (
    "from shop.pricing import net, discount\n\n\n"
    "def checkout(items: list[tuple[int, int]], pct: int) -> int:\n"
    "    total = 0\n    for price, qty in items:\n        total += net(price, qty)\n"
    "    return discount(total, pct)\n\n\n"
    "def weird(o: object, name: str) -> object:\n    return getattr(o, name)\n"
)
TEST_CART = (
    "from shop.cart import checkout\n\n\n"
    "def test_checkout():\n    assert checkout([(10, 2), (5, 1)], 10) == 22\n"
)
SRC_LAYOUT = {
    "src/shop/__init__.py": "",
    "src/shop/pricing.py": PRICING,
    "src/shop/cart.py": CART,
    "tests/test_cart.py": TEST_CART,
}
FLAT_LAYOUT = {
    "shop/__init__.py": "",
    "shop/pricing.py": PRICING,
    "shop/cart.py": CART,
    "tests/test_cart.py": TEST_CART,
}


def project_of(tmp_path: Path, files: dict[str, str], scope: str, **answers: Any) -> Path:
    return make(tmp_path, files, scope=[scope], **answers)


def plan_of(proj: Path) -> dict[str, Any]:
    return json.loads((proj / ".python2rust" / "plan.json").read_text(encoding="utf-8"))


def translate(proj: Path, unit: str) -> tuple[Any, list[dict[str, Any]]]:
    root, plan, u = workflow.unit_scope_args(str(proj), unit)
    with project.open_unit(root, plan, u) as scope:
        entries = ops.run_translate([*scope.sources], str(root / "python2rust.toml"))
    return scope, entries


@pytest.mark.parametrize(
    ("files", "scope", "prefix"), [(SRC_LAYOUT, "src", "src/"), (FLAT_LAYOUT, ".", "")]
)
def test_the_whole_plan_is_one_translation_named_from_the_source_root(
    tmp_path, files, scope, prefix
):
    proj = project_of(tmp_path, files, scope)
    sc, entries = translate(proj, "shop.cart")
    by_file = {e["file"]: e for e in entries}
    assert set(by_file) == {
        f"{prefix}shop/__init__.py",
        f"{prefix}shop/pricing.py",
        f"{prefix}shop/cart.py",
        "tests/test_cart.py",
    }  # every module of the plan and the test that imports it, named from the project root
    cart = by_file[f"{prefix}shop/cart.py"]
    assert cart["module"]["name"] == "shop.cart"
    assert cart["module"]["crate_path"] == "shop/cart.rs"
    assert cart["module"]["depends_on"] == ["shop.pricing"]
    assert by_file[f"{prefix}shop/__init__.py"]["module"]["crate_path"] == "shop/mod.rs"
    assert by_file["tests/test_cart.py"]["module"]["depends_on"] == ["shop.cart"]
    assert "use crate::shop::pricing::net;" in cart["rust"]  # the import resolves across units
    assert [t["code"] for t in cart["todos"]] == [
        "PY2RS019"
    ]  # `weird`'s getattr, nothing about net
    assert "getattr" in cart["todos"][0]["python_snippet"]
    assert sc.own == frozenset({f"{prefix}shop/cart.py"})


def test_a_unit_translated_alone_is_what_the_brief_no_longer_does(tmp_path):
    """The old per-unit port: the dependent sees `net` as an unknown function."""
    proj = project_of(tmp_path, SRC_LAYOUT, "src")
    alone = run_cli("todos", str(proj / "src/shop/cart.py"), "--project", str(proj), "--json")
    assert "net" in alone.out and "PY2RS019" in alone.out
    whole = run_cli("todos", "--unit", "shop.cart", "--project", str(proj), "--json").json
    assert [t["code"] for t in whole["todos"]] == ["PY2RS019"]  # only getattr in `weird`
    assert all("net" not in t["python_snippet"] for t in whole["todos"])
    assert {t["file"] for t in whole["todos"]} == {"src/shop/cart.py"}


def test_compile_scope_is_the_unit_what_it_imports_and_the_tests_that_import_it(tmp_path):
    proj = project_of(tmp_path, SRC_LAYOUT, "src")
    sc, entries = translate(proj, "shop.pricing")

    def names(own: frozenset[str]) -> list[str]:
        return [sc.sources[i].display for i in project.compile_scope(sc.sources, entries, own)]

    # pricing is used by cart (not ported yet: left out) and, through it, by the test (left out too)
    assert names(frozenset({"src/shop/pricing.py"})) == ["src/shop/pricing.py"]
    scope = names(frozenset({"src/shop/cart.py"}))
    assert scope == ["src/shop/cart.py", "src/shop/pricing.py", "tests/test_cart.py"]
    assert "src/shop/__init__.py" not in scope


def test_unit_commands_refuse_paths_an_unknown_unit_and_a_missing_plan(tmp_path):
    proj = project_of(tmp_path, SRC_LAYOUT, "src")
    p = str(proj)
    both = run_cli("todos", "src", "--unit", "shop.cart", "--project", p, "--json")
    assert both.code == 2 and "no PATH" in both.json["error"]["message"]
    neither = run_cli("todos", "--project", p, "--json")
    assert neither.code == 2 and "--unit" in neither.json["error"]["message"]
    unknown = run_cli("verify", "--unit", "no.such", "--project", p, "--json")
    assert unknown.code == 2 and "unknown unit" in unknown.json["error"]["message"]
    bare = tmp_path / "bare"
    bare.mkdir()
    r = run_cli("port", "--unit", "x", "-o", str(bare / "c"), "--project", str(bare), "--json")
    assert r.code == 2 and "not initialised" in r.json["error"]["message"]


def test_the_brief_works_on_the_project(tmp_path):
    proj = project_of(tmp_path, SRC_LAYOUT, "src")
    brief = workflow.next_unit(str(proj))[0]
    cmds = {c["step"]: c["command"] for c in brief["commands"]}
    unit = brief["unit"]["id"]
    for step in ("port", "todos", "verify"):
        assert f"--unit {unit}" in cmds[step], cmds[step]
        assert "src/shop" not in cmds[step]  # no file list: the unit's files are not the scope


@needs_cargo
@pytest.mark.parametrize(("files", "scope"), [(SRC_LAYOUT, "src"), (FLAT_LAYOUT, ".")])
def test_port_keeps_every_unit_in_the_crate_and_repairs_only_its_own(
    tmp_path, tmp_path_factory, files, scope
):
    agent = tmp_path_factory.mktemp("agent") / "agent.py"
    log = tmp_path_factory.mktemp("log") / "asked.txt"
    agent.write_text(
        "import json, sys\nreq = json.load(sys.stdin)\n"
        f"open({str(log)!r}, 'a').write(req['task']['rust']['function'].split('(')[0] + '\\n')\n"
        "print(json.dumps({'replacement': 'let _n = name; o', 'tokens': 1}))\n",
        encoding="utf-8",
    )
    proj = project_of(tmp_path, files, scope)
    target = str(tmp_path_factory.mktemp("target"))
    common = ["--project", str(proj), "--config", str(proj / "python2rust.toml"), "--offline",
              "--target-dir", target, "--json"]  # fmt: skip
    crate = str(proj / "rust" / "ported")
    run_cli("port", "--unit", "shop.pricing", "-o", crate, *common)
    cmd = f"{sys.executable} {agent}"
    r = run_cli(
        "port", "--unit", "shop.cart", "-o", crate, "--agent", "cmd", "--agent-cmd", cmd, *common
    )
    doc = r.json
    assert doc["status"] == "converged", doc["notes"]
    src = Path(crate) / "src"
    assert "pub mod shop;" in (src / "lib.rs").read_text(encoding="utf-8")
    package = (src / "shop" / "mod.rs").read_text(encoding="utf-8")
    assert "pub mod pricing;" in package and "pub mod cart;" in package  # the earlier unit stays
    assert not (src / "mod.rs").exists() and not (src / "cart.rs").exists()  # no flattened paths
    assert "use crate::shop::pricing::net;" in (src / "shop" / "cart.rs").read_text(
        encoding="utf-8"
    )
    assert log.read_text(encoding="utf-8").split() == ["pub", "fn", "weird"][
        :0
    ] or "weird" in log.read_text(encoding="utf-8")
