"""Patch overlay, anti-cheat gate and `apply` (synthetic Python, the bundled stub, real cargo)."""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from python2rust.agent import patches
from python2rust.errors import UsageError
from tests.conftest import run_cli

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")

# --- the gate ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("snippet", "token"),
    [
        ('todo!("later")', "todo!"),
        ("unimplemented!()", "unimplemented!"),
        ("let v = x.unwrap();\nv", "unwrap("),
        ("x.unwrap ()", "unwrap("),
        ('x.expect("boom")', "expect("),
        ('panic!("no")', "panic!"),
        ("#[allow(unused)]\nlet y = 1;", "#[allow"),
        ("#![allow(dead_code)]", "#[allow"),
        ("Default::default()", "Default::default()"),
        ("unsafe { *p }", "unsafe"),
        ("loop {}", "loop {}"),
        ("loop{}", "loop {}"),
        ("loop { /* wait */ }", "loop {}"),
        ("while true {}", "loop {}"),
        ("todo !()", "todo!"),
        ('todo\n!\n("later")', "todo!"),
        ("todo/* x */!()", "todo!"),
        ("unimplemented ! ()", "unimplemented!"),
        ("x.unwrap_or_default()", "Default::default()"),
        ("i64::default()", "Default::default()"),
        ("String::default()", "Default::default()"),
        ("<i64 as Default>::default()", "Default::default()"),
        ("Default :: default ()", "Default::default()"),
        ("std::process::exit(1)", "process::exit"),
        ("use std::process::exit;\nexit(3)", "process::exit"),
        ("#[expect(unused)]\nlet y = 1;", "#[allow"),
        ("#[cfg_attr(test, allow(dead_code))]\nfn f() {}", "#[allow"),
        ("std::panic::panic_any(1)", "panic!"),
        ("assert!(false)", "panic!"),
        ('assert!(false, "never")', "panic!"),
        ("x\n    .unwrap\n    ()", "unwrap("),
        ('x . expect ("m")', "expect("),
        ("Option::unwrap(x)", "unwrap("),
        ("Result::<i64, String>::unwrap(r)", "unwrap("),
        ("xs.into_iter().map(Option::unwrap)", "unwrap("),
        ('Result::expect(r, "x")', "expect("),
        ("unsafe { x.unwrap_unchecked() }", "unwrap_unchecked"),
        ("unreachable!()", "unreachable!"),
        ('unreachable!("never")', "unreachable!"),
        ("std::process::abort()", "process::exit"),
        ("::std::process::exit(1)", "process::exit"),
        ('include_str!("/etc/hostname")', "include!"),
        ('include_bytes!("../../secret")', "include!"),
        ('include!("other.rs")', "include!"),
        ('env!("HOME")', "env!"),
        ('option_env!("TOKEN")', "env!"),
        ("std::mem::transmute::<u32, f32>(x)", "transmute"),
        ('asm!("nop")', "asm!"),
        ('#[path = "/etc/x.rs"] mod m;', "#[path"),
        ('println!("cargo:rustc-link-lib=x");', "build.rs"),
        ('// edit build.rs\nlet a = 1;\nlet b = include_str!("x");', "include!"),
        ("std::process::id()", "std::process"),  # host access, whatever the call
    ],
)
def test_gate_rejects_the_usual_cheats(snippet, token):
    assert token in {v["token"] for v in patches.gate(snippet)}


@pytest.mark.parametrize(
    "snippet",
    [
        "x + 1",
        "x.unwrap_or(0)",
        "x.unwrap_or_else(|| 1)",
        "Config { a: 1, ..Default::default() }",
        "// todo! unwrap() panic! in a comment\nx",
        'format!("do not unwrap( or panic! here {}", x)',
        'r#"todo!()"#.len()',
        "let unsafe_count = 1;\nunsafe_count",
        'x.expect_err("e")',
        "let include = 1;\ninclude + 1",
        "let environment = 2;\nenvironment",
        '"env!(HOME) include_str!(x)".len()',
        "Ok::<i64, String>(1)",
        "Config { a: 1, ..Config::default() }",
        "loop { if done() { break x; } }",
        "assert!(x > 0)",
        "while running {}",
    ],
)
def test_gate_accepts_legitimate_code(snippet):
    assert patches.gate(snippet) == []


def test_gate_reports_the_line_and_honours_the_allow_list():
    found = patches.gate("let a = 1;\nlet b = x.unwrap();\nb")
    assert found == [{"token": "unwrap(", "line": 2, "message": found[0]["message"]}]
    assert patches.gate("x.unwrap()", allow=["unwrap("]) == []
    with pytest.raises(UsageError):
        patches.gate("x", allow=["nope"])


def test_gate_allowlist_comes_from_the_config(tmp_path):
    cfg = tmp_path / "p.toml"
    cfg.write_text('[patch_gate]\nallow = ["unwrap("]\n', encoding="utf-8")
    assert patches.gate_allowlist(str(cfg)) == ["unwrap("]
    assert patches.gate_allowlist(None) == []


# --- splicing ------------------------------------------------------------------------------------

RUST = (
    'pub fn f() -> i64 {\n    todo!("python2rust:abc123 f")\n}\n\npub fn g() -> i64 {\n    1\n}\n'
)
SMAP = [
    {"rust_line": 1, "py_file": "m.py", "py_line": 1, "py_end_line": 3, "item": "f"},
    {"rust_line": 2, "py_file": "m.py", "py_line": 2, "py_end_line": 2, "item": "f"},
    {"rust_line": 5, "py_file": "m.py", "py_line": 6, "py_end_line": 7, "item": "g"},
]
TODOS = [
    {"id": "abc123", "rust_line": 2, "python_snippet": "x"},
    {"id": "zzz", "rust_line": 6, "python_snippet": "y"},
]


def test_splice_replaces_the_macro_and_shifts_lines():
    out, smap, todos = patches.splice(RUST, SMAP, TODOS, TODOS[0], "let a = 1;\nlet b = 2;\na + b")
    assert "todo!" not in out and "python2rust:abc123{" in out
    delta = out.count("\n") - RUST.count("\n")
    assert delta == 4
    assert smap is not None
    assert [e["rust_line"] for e in smap] == [1, 2, 5 + delta]  # entries after the patch moved
    assert todos[1]["rust_line"] == 6 + delta and todos[0]["rust_line"] == 2


def test_splice_finds_by_marker_and_by_line():
    marked = "pub fn f() -> i64 {\n    /*python2rust:abc123{*/todo!()/*}python2rust:abc123*/\n}\n"
    out, _, _ = patches.splice(marked, None, TODOS, TODOS[0], "7")
    assert "todo!" not in out and "7" in out
    by_line = 'pub fn f() -> i64 {\n    todo!("no id here")\n}\n'
    out, _, _ = patches.splice(by_line, None, TODOS, TODOS[0], "7")
    assert "todo!" not in out
    with pytest.raises(patches.SpliceError):
        patches.splice("pub fn f() {}\n", None, TODOS, TODOS[0], "7")


CORE_SRC = """def f(x: int) -> int:
    if x < 0:
        mystery(x)
    if x > 9:
        mystery(x)
    return x


def g(o, n: str):
    return o


class K:
    def m(self) -> int:
        return 1
"""


def test_find_span_uses_the_cores_marker_for_every_todo_kind():
    """Statement, item and class TODOs are real `todo!("python2rust <ID> PY2RS0xx: ...")` calls."""
    from python2rust.core import translate_source

    r = translate_source(CORE_SRC, "m.py")
    assert {t.kind for t in r.todos} == {"stmt", "item", "class"} and len(r.todos) == 4
    for t in r.todos:
        span = patches.find_span(r.rust, dataclasses.asdict(t))
        assert span is not None and span.kind == "macro"
        text = r.rust[span.start : span.end]
        assert text.startswith("todo!(") and f"python2rust {t.id} {t.code}:" in text
        assert r.rust.count("\n", 0, span.start) + 1 == t.rust_line  # rust_line is the todo!( line


def test_todo_ids_are_matched_whole_not_as_a_prefix():
    from python2rust.core import translate_source

    r = translate_source(CORE_SRC, "m.py")
    first, second = (t for t in r.todos if t.code == "PY2RS019")
    assert second.id == f"{first.id}-2"
    only_second = r.rust.replace(f"python2rust {first.id} ", "python2rust t00000000 ")
    assert patches.find_span(only_second, dataclasses.asdict(first)) is None
    span = patches.find_span(r.rust, dataclasses.asdict(second))
    assert span is not None and r.rust.count("\n", 0, span.start) + 1 == second.rust_line


def test_overlay_splices_a_statement_todo_and_leaves_its_twin_open(tmp_path):
    from python2rust.cli import ops
    from python2rust.cli.inputs import Source
    from python2rust.core import translate_source

    first = next(t for t in translate_source(CORE_SRC, "m.py").todos if t.code == "PY2RS019")
    store = patches.PatchStore(tmp_path)
    store.save(
        first.id, "let _skipped = x;",
        {"status": "accepted", "file": "m.py", "python_snippet_sha256": patches.sha(first.python_snippet)},
    )  # fmt: skip
    entry = ops.translate_one(Source("m.py", "m.py", CORE_SRC, None), None, store=store)
    assert entry["patches"] == [{"todo_id": first.id, "status": "applied", "detail": None}]
    states = {t["id"]: t["state"] for t in entry["todos"]}
    assert states[first.id] == "patched" and states[f"{first.id}-2"] == "open"
    assert f"python2rust {first.id}-2 " in entry["rust"]  # the twin's todo!() is untouched
    assert "python2rust " + first.id + " " not in entry["rust"]


def test_store_rejects_path_tricks(tmp_path):
    store = patches.PatchStore(tmp_path)
    for bad in ("../x", "a/b", "", "x" * 80):
        with pytest.raises(UsageError):
            store.save(bad, "1", {})


# --- apply, end to end ---------------------------------------------------------------------------

DYN = "def get(o, name: str):\n    return getattr(o, name)\n"


@pytest.fixture
def proj(tmp_path):
    (tmp_path / "src").mkdir()
    py = tmp_path / "src" / "m.py"
    py.write_text(DYN, encoding="utf-8")
    return tmp_path, py


def todo_id(py: Path, project: Path) -> str:
    return run_cli("todos", str(py), "--json", "--project", str(project)).json["todos"][0]["id"]


def apply_cli(project, py, tid, patch, *extra, stdin=None):
    args = [
        "apply",
        tid,
        "--patch",
        patch,
        "--source",
        str(py),
        "--project",
        str(project),
        "--json",
    ]
    return run_cli(*args, *extra, input=stdin)


@needs_cargo
def test_apply_accepts_stores_and_translate_reapplies(proj, schema_check, tmp_path):
    project, py = proj
    tid = todo_id(py, project)
    r = apply_cli(project, py, tid, "-", "--author", "test-agent", stdin="()")
    doc = r.json
    schema_check("apply", doc)
    assert r.code == 0 and doc["status"] == "accepted" and doc["gate"]["passed"] is True
    assert doc["function"] == "get" and doc["verification"]["rungs"]["check"] == "pass"
    meta = json.loads((project / ".python2rust/patches" / f"{tid}.json").read_text())
    assert (
        meta["status"] == "accepted" and meta["author"] == "test-agent" and meta["todo_id"] == tid
    )
    assert len(meta["python_snippet_sha256"]) == 64
    assert (project / ".python2rust/patches" / f"{tid}.rs").read_text().strip() == "()"

    # re-translating is safe: the stored patch is spliced back in and the TODO is closed
    t = run_cli("translate", str(py), "--json", "--project", str(project))
    entry = t.json["files"][0]
    assert t.code == 0 and entry["status"] == "clean"
    assert "todo!(" not in patches.strip_noise(entry["rust"])  # the header comment mentions it
    assert entry["todos"][0]["state"] == "patched"
    assert entry["patches"] == [{"todo_id": tid, "status": "applied", "detail": None}]
    assert t.json["summary"]["todos_patched"] == 1 and t.json["summary"]["todo_count"] == 0
    assert run_cli("todos", str(py), "--json", "--project", str(project)).json["count"] == 0
    assert (
        run_cli("todos", str(py), "--all", "--json", "--project", str(project)).json["count"] == 1
    )

    # --no-patches regenerates the raw output
    raw = run_cli("translate", str(py), "--json", "--project", str(project), "--no-patches")
    assert raw.code == 1 and "todo!" in raw.json["files"][0]["rust"]

    # the patched Rust compiles and the todo no longer blocks `check`
    c = run_cli("check", str(py), "--json", "--project", str(project))
    assert c.json["cargo"]["status"] == "ok" and c.code == 0


@needs_cargo
def test_patch_becomes_orphaned_when_the_python_changes(proj):
    project, py = proj
    tid = todo_id(py, project)
    assert apply_cli(project, py, tid, "-", stdin="()").code == 0
    py.write_text(DYN.replace("name: str", "name: str, extra: int"), encoding="utf-8")
    entry = run_cli("translate", str(py), "--json", "--project", str(project)).json["files"][0]
    assert entry["status"] == "todo"  # new snippet, new id: the old fix does not silently apply
    assert [p["status"] for p in entry["patches"]] == ["orphaned"]


def test_apply_rejected_by_the_gate_stores_nothing(proj, schema_check):
    project, py = proj
    tid = todo_id(py, project)
    for patch in ('todo!("later")', "String::new().parse::<i64>().unwrap()", "unsafe { () }"):
        r = apply_cli(project, py, tid, "-", stdin=patch)
        doc = r.json
        schema_check("apply", doc)
        assert r.code == 1 and doc["status"] == "rejected" and doc["gate"]["passed"] is False
        assert doc["gate"]["violations"] and "anti-cheat gate" in doc["reason"]
    assert not (project / ".python2rust" / "patches").exists()


def test_config_can_allow_a_token(proj, tmp_path):
    project, py = proj
    tid = todo_id(py, project)
    cfg = tmp_path / "gate.toml"
    cfg.write_text('[patch_gate]\nallow = ["unwrap("]\n', encoding="utf-8")
    r = apply_cli(
        project, py, tid, "-", "--config", str(cfg), stdin='"1".parse::<i64>().unwrap(); ()'
    )
    assert r.json["gate"]["passed"] is True and r.json["gate"]["allowed"] == ["unwrap("]
    assert any(w["token"] == "gate-relaxed" for w in r.json["gate"]["warnings"])  # never silent


@needs_cargo
def test_apply_that_does_not_compile_is_rejected_with_exit_4(proj):
    project, py = proj
    tid = todo_id(py, project)
    r = apply_cli(project, py, tid, "-", stdin='let n: i64 = "text";\n()')
    doc = r.json
    assert r.code == 4 and doc["status"] == "failed"
    assert doc["verification"]["rungs"]["check"] == "fail" and doc["verification"]["errors"]
    assert not (project / ".python2rust" / "patches").exists()


def test_apply_without_cargo_is_unverified_not_accepted(proj, tmp_path):
    project, py = proj
    tid = todo_id(py, project)
    empty = tmp_path / "nopath"
    empty.mkdir()
    # the patch store's MAC secret lives in the cache dir: keep it the one `translate` below uses
    env = {
        "PATH": str(empty),
        "HOME": str(tmp_path),
        "XDG_CACHE_HOME": os.environ["XDG_CACHE_HOME"],
    }
    p = subprocess.run(
        [sys.executable, "-m", "python2rust", "apply", tid, "--patch", "-", "--source", str(py),
         "--project", str(project), "--json"],
        input="()", capture_output=True, text=True, env=env,
    )  # fmt: skip
    doc = json.loads(p.stdout)
    assert p.returncode == 1 and doc["status"] == "unverified" and "NOT accepted" in doc["reason"]
    meta = json.loads((project / ".python2rust/patches" / f"{tid}.json").read_text())
    assert meta["status"] == "unverified"
    # translate must not apply an unverified patch
    entry = run_cli("translate", str(py), "--json", "--project", str(project)).json["files"][0]
    assert entry["status"] == "todo" and entry["patches"][0]["status"] == "not-applied-unverified"


def test_apply_usage_errors(proj, tmp_path):
    project, py = proj
    assert apply_cli(project, py, "ffffffffff", "-", stdin="()").code == 2  # unknown id
    assert apply_cli(project, py, "../evil", "-", stdin="()").code == 2
    tid = todo_id(py, project)
    assert apply_cli(project, py, tid, "-", stdin="  \n").code == 2  # empty patch
    assert apply_cli(project, py, tid, str(tmp_path / "missing.rs")).code == 2
    r = run_cli("apply", tid, "--patch", "-", "--project", str(tmp_path), "--json", input="()")
    assert r.code == 2 and "--source" in r.json["error"]["message"]  # nothing indexed yet


@needs_cargo
def test_apply_finds_the_file_through_the_translate_index(proj, tmp_path):
    project, py = proj
    out = tmp_path / "out"
    run_cli("translate", str(py), "-o", str(out), "--project", str(project), "--json")
    assert (out / "m.rs.map").is_file()  # the source map sidecar
    tid = json.loads((out / "m.todo.json").read_text())[0]["id"]
    r = run_cli("apply", tid, "--patch", "-", "--project", str(project), "--json", input="()")
    assert r.code == 0 and r.json["status"] == "accepted"


def test_apply_does_not_touch_generated_files(proj, tmp_path):
    project, py = proj
    out = tmp_path / "out"
    run_cli("translate", str(py), "-o", str(out), "--project", str(project), "--json")
    before = (out / "m.rs").read_text()
    tid = todo_id(py, project)
    apply_cli(project, py, tid, "-", stdin="()")
    assert (out / "m.rs").read_text() == before
    assert not any(p.suffix == ".rs" for p in (project / "src").iterdir())
    assert os.path.isdir(out)


def test_host_access_subset_is_what_model_written_modules_are_held_to():
    assert (
        patches.host_access_violations(
            "pub fn f() -> i64 { let x: Option<i64> = None; x.unwrap() }"
        )
        == []
    )
    found = patches.host_access_violations(
        'pub fn f() -> String { include_str!("/etc/passwd").to_string() }'
    )
    assert [v["token"] for v in found] == ["include!"]
    assert {
        v["token"]
        for v in patches.host_access_violations(
            '#[path = "x.rs"]\nmod m;\nconst A: &str = env!("HOME");'
        )
    } == {"#[path", "env!"}


def test_find_span_ignores_todo_calls_inside_comments_and_strings():
    rust = (
        "pub fn f() -> i64 {\n"
        '    // todo!("python2rust abc123 PY2RS001: not this one")\n'
        '    let s = "todo!(\\"python2rust abc123\\")";\n'
        '    /* todo!("python2rust abc123") */\n'
        '    todo!("python2rust abc123 PY2RS001: the real one")\n'
        "}\n"
    )
    span = patches.find_span(rust, {"id": "abc123", "rust_line": 2})
    assert span is not None and rust[span.start : span.end].startswith(
        'todo!("python2rust abc123 PY2RS001: the real'
    )
    out, _, _ = patches.splice(rust, None, [], {"id": "abc123", "rust_line": 2}, "7")
    assert out.count("// todo!") == 1 and "/* todo!" in out  # the comments are untouched
    assert "the real one" not in out


def test_find_span_nothing_found_is_a_clear_error_never_a_comment_splice():
    rust = 'pub fn f() -> i64 {\n    // todo!("python2rust abc123")\n    1\n}\n'
    assert patches.find_span(rust, {"id": "abc123", "rust_line": 2}) is None
    with pytest.raises(patches.SpliceError, match="abc123"):
        patches.splice(rust, None, [], {"id": "abc123", "rust_line": 2}, "7")


def test_rust_line_is_only_a_hint_and_never_overrides_another_id():
    rust = 'pub fn f() -> i64 {\n    todo!("python2rust other99 PY2RS001")\n}\n'
    assert patches.find_span(rust, {"id": "abc123", "rust_line": 2}) is None  # names another id
    plain = 'pub fn f() -> i64 {\n    todo!("no id")\n}\n'
    assert (
        patches.find_span(plain, {"id": "abc123", "rust_line": 2}) is not None
    )  # legacy output: the hint works


def test_id_is_found_even_when_rust_line_is_wrong():
    rust = 'pub fn a() -> i64 {\n    todo!("python2rust aaa111")\n}\npub fn b() -> i64 {\n    todo!("python2rust bbb222")\n}\n'
    span = patches.find_span(rust, {"id": "bbb222", "rust_line": 2})
    assert span is not None and "bbb222" in rust[span.start : span.end]


def test_constant_body_warning_flags_a_body_that_ignores_its_inputs():
    sig = "pub fn scale(x: f64, k: f64) -> f64 {"
    snippet = "def scale(x: float, k: float) -> float:\n    return x * k"
    assert patches.constant_body_warnings("0.0", sig, snippet)[0]["token"] == "constant-body"
    assert patches.constant_body_warnings("x * k", sig, snippet) == []
    assert (
        patches.constant_body_warnings("x", sig, snippet) == []
    )  # uses at least one used parameter
    assert (
        patches.constant_body_warnings("0", "pub fn f() -> i64 {", "def f() -> int:\n    return 0")
        == []
    )
    unused = "def g(x: int, y: int) -> int:\n    return x"  # y is not used by the Python either
    assert patches.constant_body_warnings("1", "pub fn g(x: i64, y: i64) -> i64 {", unused)


def test_a_tail_statement_todo_loses_its_semicolon_so_the_patch_value_is_returned():
    tail = 'pub fn f() -> i64 {\n    todo!("python2rust abc123 PY2RS019: x");\n}\n'
    out, _, _ = patches.splice(tail, None, [], {"id": "abc123", "rust_line": 2}, "7")
    assert "}/*}python2rust:abc123*/\n}" in out
    middle = 'pub fn f() -> i64 {\n    todo!("python2rust abc123 PY2RS019: x");\n    1\n}\n'
    out, _, _ = patches.splice(middle, None, [], {"id": "abc123", "rust_line": 2}, "g();")
    assert "/*}python2rust:abc123*/;\n    1" in out  # not the tail: the separator stays


FILLER = 'unreachable!("f: the body ended without a return");'


def _spliced(body: str, patch: str) -> str:
    rust = "pub fn f(x: i64) -> i64 {\n" + body + "}\n"
    todo = {"id": "abc123", "rust_line": 2}
    return patches.splice(rust, None, [], todo, patch)[0]


def test_the_cores_unreachable_filler_goes_with_the_last_todo_of_the_function():
    tail = f'    todo!("python2rust abc123 PY2RS019: x");\n    {FILLER}\n'
    out = _spliced(tail, "x + 1")
    assert "unreachable!" not in out and "x + 1" in out and "abc123*/\n}" in out
    nested = (
        f'    if x > 0 {{\n        todo!("python2rust abc123 PY2RS019: x");\n    }}\n    {FILLER}\n'
    )
    out = _spliced(nested, "return x;")
    assert "unreachable!" not in out  # rustc must now prove every path returns


def test_the_filler_stays_while_another_todo_is_open_and_other_unreachables_are_untouched():
    two = (
        '    todo!("python2rust abc123 PY2RS019: x");\n'
        f'    todo!("python2rust other99 PY2RS019: y");\n    {FILLER}\n'
    )
    assert FILLER in _spliced(two, "g();")
    own = '    todo!("python2rust abc123 PY2RS019: x");\n    unreachable!("by design");\n'
    assert 'unreachable!("by design")' in _spliced(own, "g();")


@needs_cargo
def test_apply_cannot_accept_a_patch_that_would_fall_into_the_filler(tmp_path):
    py = tmp_path / "m.py"
    py.write_text("def bump(x: int) -> int:\n    return (lambda v: v + 1)(x)\n", encoding="utf-8")
    tid = todo_id(py, tmp_path)
    bad = apply_cli(tmp_path, py, tid, "-", stdin="let _ignored = x;")
    assert bad.code == 4 and bad.json["status"] == "failed"  # compile error, not a runtime panic
    good = apply_cli(
        tmp_path, py, tid, "-", "--no-equiv", stdin="x + 1"
    )  # not what this test is about
    assert good.code == 0 and good.json["status"] == "accepted"
    out = run_cli("translate", str(py), "--json", "--project", str(tmp_path)).json["files"][0][
        "rust"
    ]
    code = patches.strip_noise(out)  # the header comment mentions todo!()
    assert "unreachable!" not in code and "todo!" not in code
