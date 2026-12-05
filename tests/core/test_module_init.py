"""Import-time code: one ordered, idempotent entry point; module values read through accessors."""

from __future__ import annotations

from pathlib import Path

import pytest
from rustcheck import run_binary

from python2rust.core import Config, translate_source

SOURCE = """def load(n: int) -> int:
    print("loading", n)
    return n * 2


A: int = load(1)
print("between")
B: int = load(2)


def use_it() -> int:
    return A + B


print("top")
if __name__ == "__main__":
    print("main block")
print("after")
"""


def test_run_function_keeps_source_order_and_guards_the_main_block() -> None:
    rust = translate_source(SOURCE, "m.py").rust
    run = rust[rust.index("pub fn py2rs_run") :].split("\n}\n")[0]
    order = [
        run.index(t)
        for t in (
            "module_set(&A",
            '"between"',
            "module_set(&B",
            '"top"',
            "if py2rs_main",
            '"after"',
        )
    ]
    assert order == sorted(order)
    assert "static PY2RS_INIT: std::sync::Once" in rust and "pub fn py2rs_main()" in rust


def test_module_with_import_time_effects_is_not_clean_unless_assumed() -> None:
    result = translate_source(SOURCE, "m.py")
    assert result.stats["module_init_effects"] == 1 and result.stats["functions_clean"] == 0
    assert any(d.code == "PY2RS058" for d in result.diagnostics)
    assumed = translate_source(SOURCE, "m.py", Config(assume_module_init=True))
    assert assumed.stats["functions_clean"] > 0


def test_a_main_guard_alone_is_not_an_import_time_effect() -> None:
    source = 'def main() -> int:\n    return 1\n\n\nif __name__ == "__main__":\n    main()\n'
    result = translate_source(source, "m.py")
    assert result.stats["module_init_effects"] == 0 and result.stats["functions_clean"] == 1
    assert "pub fn py2rs_main()" in result.rust


@pytest.mark.rustc
def test_init_is_idempotent_and_a_crate_calling_only_one_function_is_correct(
    tmp_path: Path, target_dir: Path
) -> None:
    rust = translate_source(SOURCE, "m.py").rust
    main_rs = (
        'mod m;\nfn main() {\n    println!("{}", m::use_it());\n'
        '    m::py2rs_module_init();\n    m::py2rs_module_init();\n    println!("{}", m::use_it());\n}\n'
    )
    out = run_binary({"m": rust}, main_rs, tmp_path, target_dir)
    assert out == ["loading 1", "between", "loading 2", "top", "after", "6", "6"]
