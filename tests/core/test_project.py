"""Project mode: cross-module symbols, crate layout, cycles, unresolved imports, tests across files."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from conftest import DATA
from rustcheck import check_layout

from python2rust.core import Config, translate_project

SHOP = DATA / "projects" / "shop"
GOOD = [f"shop/{m}.py" for m in ("errors", "models", "pricing", "report", "pytest_pricing")] + [
    "shop/__init__.py",
    "shop/util/__init__.py",
    "shop/util/text.py",
]


@pytest.fixture(scope="module")
def shop():
    return translate_project(SHOP, GOOD, Config())


def test_module_graph_and_order(shop) -> None:
    names = [m.name for m in shop.modules]
    assert names.index("shop.models") < names.index("shop.pricing") < names.index("shop.report")
    by = {m.name: m for m in shop.modules}
    assert by["shop.report"].depends_on == (
        "shop", "shop.errors", "shop.models", "shop.util", "shop.util.text",
    )  # fmt: skip
    assert by["shop"].is_package and by["shop"].rust_path == "shop/mod.rs"
    assert by["shop.util.text"].rust_path == "shop/util/text.rs"
    assert by["shop.pytest_pricing"].external_imports == ("pytest",)
    assert shop.stats["modules"] == 8 and shop.stats["cycles"] == 0 and shop.stats["edges"] > 8


def test_layout_has_mod_tree_and_reexports(shop) -> None:
    assert shop.layout["lib.rs"].endswith("pub mod shop;\n")
    pkg = shop.layout["shop/mod.rs"]
    assert "pub use crate::shop::pricing::total;" in pkg and "pub mod models;" in pkg
    assert (
        "pub mod util;" in pkg
        and "pub use crate::shop::util::text::slug;" in shop.layout["shop/util/mod.rs"]
    )
    pricing = shop.layout["shop/pricing.rs"]
    assert (
        "use crate::shop::models::Item;" in pricing
        and "use crate::shop::errors::PRICING_ERROR;" in pricing
    )
    assert (
        "&PRICING_ERROR" in pricing and "-> Result<i64, rt::PyError>" in pricing
    )  # signature resolved


def test_resolves_calls_types_and_constants_across_modules(shop) -> None:
    report = shop.layout["shop/report.rs"]
    assert "models::make_item(" in report and "models::CURRENCY" in report  # `import x as m`
    assert "shop::util::text::slug(" in report  # `import a.b.c` + dotted call
    assert "slug(name.clone())" in report  # `from shop.util import slug` through a re-export
    assert not shop.files["shop/report.py"].todos and not shop.files["shop/pricing.py"].todos


def test_unresolved_project_imports_are_explicit_todos() -> None:
    result = translate_project(SHOP, ["shop/models.py", "shop/broken.py"], Config())
    broken = result.files["shop/broken.py"]
    assert {t.code for t in broken.todos} >= {"PY2RS055"}
    assert result.stats["unresolved.shop.missing"] == 1
    assert result.stats["unresolved.shop.nonexistent"] == 1
    assert result.stats["unresolved.shop.models.not_there"] == 1
    assert any(
        "shop.missing" in t.python_snippet or "shop.missing" in t.rust_context for t in broken.todos
    )


def test_import_cycles_are_reported(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("from b import g\n\n\ndef f() -> int:\n    return 1\n")
    (tmp_path / "b.py").write_text("from a import f\n\n\ndef g() -> int:\n    return 2\n")
    (tmp_path / "c.py").write_text("from a import f\n")
    result = translate_project(tmp_path)
    assert result.stats["cycles"] == 1
    cycle = result.diagnostics[0]
    assert cycle.code == "PY2RS054" and "a -> b -> a" in cycle.message
    assert {m.name for m in result.modules if m.in_cycle} == {"a", "b"}
    assert [m.name for m in result.modules][-1] == "c"  # dependents come after their dependencies


def test_relative_imports_and_namespace_packages(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg" / "sub"
    pkg.mkdir(parents=True)
    (tmp_path / "pkg" / "base.py").write_text("def one() -> int:\n    return 1\n")
    (pkg / "deep.py").write_text(
        "from ..base import one\nfrom . import sibling\n\n\ndef two() -> int:\n    return one() + sibling.three()\n"
    )
    (pkg / "sibling.py").write_text("def three() -> int:\n    return 3\n")
    result = translate_project(tmp_path)
    deep = result.files["pkg/sub/deep.py"]
    assert not deep.todos, [t.python_snippet for t in deep.todos]
    assert "use crate::pkg::base::one;" in deep.rust and "sibling::three()" in deep.rust
    assert (
        "pkg/mod.rs" in result.layout and "pkg/sub/mod.rs" in result.layout
    )  # no __init__.py needed
    assert result.stats["modules"] == 3


@pytest.mark.rustc
def test_project_compiles_and_its_tests_pass(shop, tmp_path: Path, target_dir: Path) -> None:
    ok, out = check_layout(shop.layout, tmp_path, target_dir, test=True)
    assert ok, out[-3000:]
    assert "shop::pytest_pricing::tests::test_total ... ok" in out
    assert "shop::pytest_pricing::tests::test_item ... ok" in out


@pytest.mark.rustc
def test_imported_modules_run_their_import_time_code_first_and_once(
    tmp_path: Path, target_dir: Path
) -> None:
    """Python prints base, config, then main: each module's init runs once, dependencies first."""
    import subprocess
    import sys

    from rustcheck import CARGO_TOML, rt_dep

    root = tmp_path / "proj"
    (root / "app").mkdir(parents=True)
    (root / "app" / "__init__.py").write_text("")
    (root / "app" / "base.py").write_text('print("base init")\n\n\ndef b() -> int:\n    return 1\n')
    (root / "app" / "config.py").write_text(
        'from app.base import b\n\nprint("config init")\nLEVEL: int = b() + 1\n'
    )
    (root / "app" / "tool.py").write_text('from app.base import b\n\nprint("tool init")\n')
    (root / "app" / "entry.py").write_text(
        "from app.config import LEVEL\nfrom app import tool\nfrom app.base import b\n\n"
        'print("entry init")\n\n\ndef main() -> None:\n    print(LEVEL, b())\n\n\n'
        'if __name__ == "__main__":\n    main()\n'
    )
    expected = subprocess.run(
        [sys.executable, "-c", "import runpy; runpy.run_module('app.entry', run_name='__main__')"],
        cwd=root,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    assert expected == ["base init", "config init", "tool init", "entry init", "2 1"]
    result = translate_project(str(root), ["app/**/*.py"], Config())
    crate = tmp_path / "crate"
    for rel, text in result.layout.items():
        (crate / "src" / rel).parent.mkdir(parents=True, exist_ok=True)
        (crate / "src" / rel).write_text(text)
    (crate / "src" / "main.rs").write_text("fn main() { scratch::app::entry::py2rs_main(); }\n")
    (crate / "Cargo.toml").write_text(CARGO_TOML.format(rt_dep=rt_dep()))
    env = {**os.environ, "CARGO_TARGET_DIR": str(target_dir)}
    done = subprocess.run(
        ["cargo", "run", "--quiet", "--color=never"],
        cwd=crate,
        env=env,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr[-1500:]
    assert done.stdout.splitlines() == expected
