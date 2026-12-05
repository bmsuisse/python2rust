"""`plan` names modules from the package root, not from the scope directory.

A src-layout project planned with scope `.` must give `shop.cart`, not `src.shop.cart`; imports
between the project's own modules are dependencies (not third party) and tests link to their units.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import run_cli

MODULES = {
    "__init__.py": "",
    "money.py": "def add_cents(a: int, b: int) -> int:\n    return a + b\n",
    "cart.py": (
        "import json\n\nfrom shop import money\nfrom shop.money import add_cents\n\n\n"
        "def total(a: int, b: int) -> int:\n    return add_cents(a, b)\n"
    ),
    "util.py": "from . import money\n\n\ndef twice(a: int) -> int:\n    return money.add_cents(a, a)\n",
}
TESTS = {
    "tests/test_cart.py": "from shop.cart import total\n\n\ndef test_total():\n    assert total(1, 2) == 3\n",
    "tests/test_money.py": "from shop import money\n\n\ndef test_add():\n    assert money.add_cents(1, 2) == 3\n",
}
ANSWERS: dict[str, Any] = {
    "goal": "full-port", "scope": ["."], "equivalence": "functional", "run_python": "no",
    "oracles": ["existing-tests"], "backend": "none", "review_areas": [], "output_tier": "draft",
}  # fmt: skip


def project(
    tmp_path: Path, package_dir: str, extra: dict[str, str] | None = None, **answers: Any
) -> dict[str, Any]:
    files = {f"{package_dir}/{n}" if package_dir else n: t for n, t in MODULES.items()}
    if package_dir == "":  # a flat layout: the package is a directory `shop`
        files = {f"shop/{n}": t for n, t in MODULES.items()}
    for rel, text in {**files, **TESTS, **(extra or {})}.items():
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    (tmp_path / "a.json").write_text(json.dumps({**ANSWERS, **answers}), encoding="utf-8")
    p = str(tmp_path)
    assert (
        run_cli("init", "--answers", str(tmp_path / "a.json"), "--project", p, "--json").code == 0
    )
    r = run_cli("plan", "--project", p, "--json")
    assert r.code == 0, r.err
    return r.json


def units(plan: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {u["id"]: u for u in plan["units"]}


def check_shop(plan: dict[str, Any], prefix: str) -> None:
    u = units(plan)
    assert set(u) == {"shop", "shop.cart", "shop.money", "shop.util"}
    assert u["shop.cart"]["depends_on"] == ["shop.money"]
    assert u["shop.util"]["depends_on"] == ["shop.money"]
    assert u["shop.money"]["depends_on"] == []
    assert u["shop.cart"]["third_party"] == []  # `shop` is the project, not a library
    assert u["shop.cart"]["stdlib"] == ["json"]
    assert u["shop.cart"]["tests"] == ["tests/test_cart.py"]
    assert u["shop.money"]["tests"] == ["tests/test_money.py"]
    assert u["shop.cart"]["files"] == [f"{prefix}shop/cart.py"]  # files stay project-relative
    assert plan["order"].index("shop.money") < plan["order"].index("shop.cart")
    assert plan["summary"]["tests_found"] == 2


@pytest.mark.parametrize("scope", [["."], ["src"], ["src/shop"]])
def test_src_layout_gives_package_names_whatever_the_scope(tmp_path, scope):
    plan = project(tmp_path, "src/shop", scope=scope)
    check_shop(plan, "src/")


def test_flat_layout_still_works(tmp_path):
    plan = project(tmp_path, "")
    check_shop(plan, "")
    # a loose module next to the package is named from the project root
    plan = project(tmp_path / "again", "", extra={"script.py": "import shop.money\n"})
    assert units(plan)["script"]["depends_on"] == ["shop.money"]


def test_flat_layout_with_a_package_scope(tmp_path):
    plan = project(tmp_path, "", scope=["shop"])
    check_shop(plan, "")


PYPROJECTS = {
    "setuptools-package-dir": '[tool.setuptools.package-dir]\n"" = "lib"\n',
    "setuptools-find-where": '[tool.setuptools.packages.find]\nwhere = ["lib"]\n',
    "hatch-packages": '[tool.hatch.build.targets.wheel]\npackages = ["lib/shop"]\n',
    "hatch-sources": '[tool.hatch.build]\nsources = ["lib"]\n',
    "uv-module-root": '[tool.uv.build-backend]\nmodule-root = "lib"\nmodule-name = "shop"\n',
    "poetry-from": '[tool.poetry]\npackages = [{ include = "shop", from = "lib" }]\n',
}


@pytest.mark.parametrize("name", PYPROJECTS)
def test_a_root_declared_in_pyproject_is_used(tmp_path, name):
    # `lib` is not a conventional name and the package has no __init__.py-based hint at `src`
    plan = project(tmp_path, "lib/shop", extra={"pyproject.toml": PYPROJECTS[name]})
    check_shop(plan, "lib/")


def test_project_name_finds_a_package_below_src_without_init(tmp_path):
    files = {k: v for k, v in MODULES.items() if k != "__init__.py"}
    extra = {f"src/my_shop/{k}": v.replace("shop", "my_shop") for k, v in files.items()}
    extra["pyproject.toml"] = '[project]\nname = "my-shop"\nversion = "0"\n'
    plan = project(tmp_path, "src/unused", extra=extra, scope=["."])
    assert "my_shop.cart" in units(plan)
    assert units(plan)["my_shop.cart"]["depends_on"] == ["my_shop.money"]


def test_a_broken_pyproject_is_a_warning_not_a_failure(tmp_path):
    plan = project(tmp_path, "src/shop", extra={"pyproject.toml": "[project\n"})
    assert any("pyproject.toml" in w for w in plan["warnings"])
    check_shop(plan, "src/")  # the directory layout still tells
