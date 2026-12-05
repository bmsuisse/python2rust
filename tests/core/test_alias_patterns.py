"""Every pattern in which Python shares one object between two holders: the translation must give
CPython's output or stop at a TODO (the Rust ownership pass clones wherever a value is moved)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from rustcheck import CARGO_TOML, check_modules, rt_dep

from python2rust.core import Config, translate_source

pytestmark = pytest.mark.rustc

HEAD = "from dataclasses import dataclass\n\n\n@dataclass\nclass M:\n    n: int = 0\n\n\n"
FOOT = "\n\ndef main() -> None:\n    print(run())\n\n\nmain()\n"
BODIES = {
    "append_then_mutate": "def run() -> int:\n    rows: list[list[int]] = []\n    row: list[int] = []\n    rows.append(row)\n    row.append(1)\n    return len(rows[0])",
    "append_model": "def run() -> int:\n    ms: list[M] = []\n    m = M()\n    ms.append(m)\n    m.n = 7\n    return ms[0].n",
    "insert": "def run() -> int:\n    rows: list[list[int]] = [[0]]\n    r: list[int] = []\n    rows.insert(0, r)\n    r.append(1)\n    return len(rows[0])",
    "setitem_list": "def run() -> int:\n    rows: list[list[int]] = [[0]]\n    r: list[int] = []\n    rows[0] = r\n    r.append(1)\n    return len(rows[0])",
    "dict_value": "def run() -> int:\n    d: dict[str, list[int]] = {}\n    v: list[int] = []\n    d['a'] = v\n    v.append(3)\n    return len(d['a'])",
    "mutate_through_container": "def run() -> int:\n    d: dict[str, list[int]] = {}\n    v: list[int] = []\n    d['a'] = v\n    d['a'].append(3)\n    return len(v)",
    "second_name": "def run() -> int:\n    a: list[int] = [1]\n    b = a\n    b.append(2)\n    return len(a)",
    "loop_var_models": "def run() -> int:\n    ms: list[M] = [M(), M()]\n    for m in ms:\n        m.n = 4\n    return ms[0].n + ms[1].n",
    "loop_var_lists": "def run() -> int:\n    g: list[list[int]] = [[1], [2]]\n    for r in g:\n        r.append(0)\n    return len(g[0]) + len(g[1])",
    "loop_var_param": "def bump(ms: list[M]) -> None:\n    for m in ms:\n        m.n += 1\n\n\ndef run() -> int:\n    ms: list[M] = [M(), M()]\n    bump(ms)\n    return ms[0].n + ms[1].n",
    "loop_var_dict_values": "def run() -> int:\n    d: dict[str, M] = {'a': M()}\n    for v in d.values():\n        v.n = 9\n    return d['a'].n",
    "closure_capture": "def run() -> int:\n    xs: list[int] = []\n    f = lambda: len(xs)\n    xs.append(1)\n    return f()",
    "literal_twice": "def run() -> int:\n    row: list[int] = []\n    pair = [row, row]\n    row.append(1)\n    return len(pair[0]) + len(pair[1])",
    "tuple_pack": "def run() -> int:\n    a: list[int] = []\n    pair = (a, a)\n    a.append(1)\n    return len(pair[1])",
    "attribute_store": "@dataclass\nclass Holder:\n    items: list[int]\n\n\ndef run() -> int:\n    lst: list[int] = []\n    h = Holder(lst)\n    lst.append(1)\n    return len(h.items)",
    "attribute_assign": "@dataclass\nclass Holder:\n    items: list[int]\n\n\ndef run() -> int:\n    h = Holder([])\n    lst: list[int] = [1]\n    h.items = lst\n    lst.append(2)\n    return len(h.items)",
    "list_repeat": "def run() -> int:\n    g = [[0] * 2] * 2\n    g[0][0] = 1\n    return g[1][0]",
    "return_shared": "def make(store: list[list[int]]) -> list[int]:\n    r: list[int] = []\n    store.append(r)\n    return r\n\n\ndef run() -> int:\n    store: list[list[int]] = []\n    x = make(store)\n    x.append(1)\n    return len(store[0])",
    "extend_inner": "def run() -> int:\n    a: list[list[int]] = [[1]]\n    b: list[list[int]] = []\n    b.extend(a)\n    a[0].append(2)\n    return len(b[0])",
    "copy_is_fine": "def run() -> int:\n    a: list[int] = [1]\n    b = list(a)\n    b.append(2)\n    return len(a)",
    "slice_copy_is_fine": "def run() -> int:\n    a: list[int] = [1]\n    b = a[:]\n    b.append(2)\n    return len(a)",
    "group_by": "def run() -> int:\n    out: list[list[int]] = []\n    cur: list[int] = []\n    for x in [1, 2, 3, 4, 5]:\n        cur.append(x)\n        if x % 3 == 0:\n            out.append(cur)\n            cur = []\n    out.append(cur)\n    return len(out) * 10 + len(out[0])",
    "fresh_per_iteration": "def run() -> int:\n    out: list[list[int]] = []\n    for i in range(3):\n        row: list[int] = []\n        row.append(i)\n        out.append(row)\n    return len(out) + len(out[2])",
    "store_after_last_use": "def run() -> int:\n    rows: list[list[int]] = []\n    row: list[int] = [1, 2]\n    rows.append(row)\n    return len(rows[0])",
    "param_default": "def add(x: int, acc: list[int] | None = None) -> int:\n    if acc is None:\n        acc = []\n    acc.append(x)\n    return len(acc)\n\n\ndef run() -> int:\n    return add(1) + add(2)",
}


def _entry(rust: str) -> str:
    found = [
        n
        for n in ("py2rs_main", "py2rs_module_init", "py2rs_main_block")
        if f"pub fn {n}()" in rust
    ]
    return f"m::{found[0]}()" if found else "m::main()"


def test_alias_patterns_match_cpython_or_stop_at_a_todo(tmp_path: Path, target_dir: Path) -> None:
    translated = {
        name: translate_source(HEAD + body + FOOT, f"{name}.py") for name, body in BODIES.items()
    }
    errors = check_modules(
        {n: r.rust for n, r in translated.items()}, tmp_path / "check", target_dir
    )
    uncompilable = sorted(n for n, errs in errors.items() if errs)
    assert not [n for n in uncompilable if not translated[n].todos], uncompilable
    runnable = {n: r for n, r in translated.items() if n not in uncompilable}
    work = tmp_path / "crate"
    (work / "src").mkdir(parents=True)
    (work / "Cargo.toml").write_text(CARGO_TOML.format(rt_dep=rt_dep()))
    arms = []
    for name, result in runnable.items():
        (work / "src" / f"p_{name}.rs").write_text(result.rust)
        arms.append(f'Some("{name}") => {{ {_entry(result.rust).replace("m::", f"p_{name}::")}; }}')
    mods = "".join(f"#[allow(unused)] mod p_{n};\n" for n in runnable)
    (work / "src" / "main.rs").write_text(
        f"{mods}fn main() {{ match std::env::args().nth(1).as_deref() {{ {', '.join(arms)}, _ => {{}} }} }}\n"
    )
    env = {**os.environ, "CARGO_TARGET_DIR": str(target_dir)}
    build = subprocess.run(
        ["cargo", "build", "--quiet", "--color=never"],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
    )
    errs = [ln for ln in build.stderr.splitlines() if "src/" in ln or "expected" in ln][:10]
    assert build.returncode == 0, errs[:12]
    exe = target_dir / "debug" / "scratch"
    silent = []
    for name, body in BODIES.items():
        if name in uncompilable:
            continue
        (tmp_path / f"{name}.py").write_text(HEAD + body + FOOT)
        want = subprocess.run(
            [sys.executable, "-I", str(tmp_path / f"{name}.py")], capture_output=True, text=True
        ).stdout
        got = subprocess.run([str(exe), name], capture_output=True, text=True)
        if got.stdout == want:
            continue
        if not (translated[name].todos and "python2rust t" in got.stderr):
            silent.append((name, want.strip(), got.stdout.strip()))
    assert not silent, silent


def test_arc_handles_build_and_agree_with_cpython(tmp_path: Path, target_dir: Path) -> None:
    """shared = "arc": Shared<T> is an Arc<RwLock<T>>, module objects are plain statics."""
    from conftest import DATA

    source = (DATA / "programs" / "29_alias_patterns.py").read_text()
    source += "\nG: list[int] = [1, 2]\nG.append(3)\n\n\ndef g() -> int:\n    return len(G)\n"
    result = translate_source(source, "m.py", Config(shared="arc"))
    assert not result.todos and "arc" in result.required_features
    work = tmp_path / "arc"
    (work / "src").mkdir(parents=True)
    manifest = CARGO_TOML.format(rt_dep=rt_dep()).replace(
        'features = ["all"]', 'features = ["all", "arc"]'
    )
    (work / "Cargo.toml").write_text(manifest)
    (work / "src" / "m.rs").write_text(result.rust)
    (work / "src" / "main.rs").write_text("mod m;\nfn main() { m::py2rs_main(); }\n")
    env = {**os.environ, "CARGO_TARGET_DIR": str(target_dir)}
    done = subprocess.run(
        ["cargo", "run", "--quiet", "--color=never"],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr[-1500:]
    py = tmp_path / "p.py"
    py.write_text(source)
    want = subprocess.run([sys.executable, "-I", str(py)], capture_output=True, text=True).stdout
    assert done.stdout == want
