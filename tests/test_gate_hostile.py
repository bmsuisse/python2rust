"""Hostile inputs for the host-access scan and the anti-cheat gate (synthetic Rust, no cargo)."""

from __future__ import annotations

import pytest

from python2rust.agent import patches

# Rust that makes the compiler read, or the program reach, something on the host. Each one passed
# the literal-call scan (`include_str!(` / `#[path`) before the name-based scan existed.
HOSTILE = [
    ("alias", 'use std::include_str as inc;\nconst S: &str = inc!("/abs/secret");', "include!"),
    ("alias-core", 'use core::include_bytes as b;\nconst S: &[u8] = b!("/abs");', "include!"),
    ("alias-group", 'use std::{include_str as i};\nconst S: &str = i!("/abs");', "include!"),
    (
        "macro-ident",
        'macro_rules! m { ($x:ident) => { $x!("/abs") } }\nconst S: &str = m!(include_str);',
        "macro_rules",
    ),
    ("macro-2", "macro m() {}", "macro_rules"),
    ("cfg_attr-path", '#[cfg_attr(all(), path = "/abs")]\nmod m;', "#[cfg_attr"),
    ("cfg_attr-spaced", '#[ cfg_attr ( test , path = "/abs" ) ]\nmod m;', "#[cfg_attr"),
    ("path", '#[path = "/abs"]\nmod m;', "#[path"),
    ("env-name", 'const H: &str = env!("HOME");', "env!"),
    ("env-path", 'const H: &str = std::env!("HOME");', "std::env"),
    ("option_env-alias", 'use std::option_env as o;\nconst H: Option<&str> = o!("HOME");', "env!"),
    ("concat_idents", "fn f() { let ab = 1; concat_idents!(a, b); }", "concat_idents"),
    ("fs", 'fn f() { let _ = std::fs::read_to_string("/abs"); }', "std::fs"),
    ("fs-core-lead", 'fn f() { let _ = ::std::fs::read("/abs"); }', "std::fs"),
    ("fs-use-group", "use std::{fs, io};", "std::fs"),
    ("fs-use-alias", "use std::fs as f;", "std::fs"),
    ("process", 'fn f() { std::process::Command::new("sh"); }', "std::process"),
    ("process-use", "use ::std::process::Command;", "std::process"),
    ("net", 'fn f() { let _ = std::net::TcpStream::connect("1.1.1.1:1"); }', "std::net"),
    ("env-var", 'fn f() { let _ = std::env::var("HOME"); }', "std::env"),
    ("os", "use std::os::unix::fs::PermissionsExt;", "std::os"),
    ("alloc-fs", 'fn f() { alloc::fs::read("/abs"); }', "std::fs"),
    ("std-alias", 'use std as s;\nfn f() { s::fs::read("/abs"); }', "std-alias"),
    ("std-self-alias", "use std::{self as s};", "std-alias"),
    ("extern-crate", "extern crate std as s;", "extern"),
    ("extern-block", 'unsafe extern "C" { fn system(c: *const u8) -> i32; }', "extern"),
    ("inner-attr", "#![allow(unused)]\nfn f() {}", "#!["),
    ("inner-attr-other", "#![forbid(unsafe_code)]\nfn f() {}", "#!["),
    ("no_mangle", "#[unsafe(no_mangle)]\npub fn f() {}", "#[export_name"),
    ("export_name", '#[export_name = "main"]\npub fn f() {}', "#[export_name"),
    ("used", "#[used]\nstatic X: u8 = 0;", "#[export_name"),
    ("link", '#[link(name = "c")]\nunsafe extern "C" {}', "#[link"),
    ("link_name", '#[link_name = "system"]\nfn f();', "#[link"),
    ("proc_macro", "#[proc_macro]\npub fn m(t: TokenStream) -> TokenStream { t }", "#[proc_macro"),
    ("proc_macro_derive", "#[proc_macro_derive(A)]\npub fn d() {}", "#[proc_macro"),
    ("raw-ident-name", 'const S: &str = r#include_str!("/abs");', "include!"),
    ("global_asm", 'core::arch::global_asm!("nop");', "asm!"),
]


@pytest.mark.parametrize(("code", "token"), [c[1:] for c in HOSTILE], ids=[c[0] for c in HOSTILE])
def test_host_access_scan_rejects_the_hostile_forms(code, token):
    assert token in {v["token"] for v in patches.host_access_violations(code)}


@pytest.mark.parametrize(("code", "token"), [c[1:] for c in HOSTILE], ids=[c[0] for c in HOSTILE])
def test_the_gate_for_fixes_is_the_union_and_rejects_them_too(code, token):
    assert token in {v["token"] for v in patches.gate(code)}


def test_a_project_may_relax_the_gate_for_its_fixes_but_never_the_module_scan():
    fix = 'std::fs::read("data.txt").map(|b| b.len() as i64).unwrap_or(0)'
    assert patches.gate(fix, allow=["std::fs"]) == []  # [patch_gate] allow, a human decision
    module = f"pub fn f() -> i64 {{ {fix} }}"
    assert [v["token"] for v in patches.host_access_violations(module)] == ["std::fs"]
    assert set(patches.HOST_ACCESS) <= set(patches.GATE_RULES)


LEGIT = [
    "pub fn f(x: i64) -> i64 { x + 1 }",
    "pub fn f(include: i64, env: i64) -> i64 { include + env }",  # plain variables
    "pub struct A { pub path: String, pub link: String }",
    "#[derive(Debug, Clone)]\npub struct A { pub n: i64 }",
    '#[derive(serde::Deserialize)]\npub struct A {\n    #[serde(default, rename = "path")]\n    pub p: String,\n}',
    "#[cfg(test)]\nmod tests { #[test] fn t() { assert_eq!(1 + 1, 2); } }",
    "use std::collections::HashMap;\nuse std::fmt::Write;\npub fn f(m: &HashMap<i64, i64>) -> usize { m.len() }",
    "use std::sync::Arc;\npub fn f(a: Arc<i64>) -> i64 { *a }",
    "pub fn f(items: &[i64]) -> i64 { items.iter().sum() }",
    # the one header the tool itself writes
    "#![allow(unused, dead_code, unreachable_code, non_snake_case, non_camel_case_types)]\npub fn f() {}",
    'pub fn f() -> String { "std::fs include_str!(x) macro_rules! #[path]".to_string() }',
    '// std::fs::read("x") env!("A") macro_rules!\npub fn f() {}',
]


@pytest.mark.parametrize("code", LEGIT)
def test_legitimate_modules_pass_the_host_scan(code):
    assert patches.host_access_violations(code) == []


def test_the_lib_header_is_exact():
    ok = "#![allow(unused, dead_code, unreachable_code, non_snake_case, non_camel_case_types)]"
    assert patches.host_access_violations(ok) == []
    widened = ok.replace("unused,", "unused, unsafe_code,")
    assert {v["token"] for v in patches.host_access_violations(widened)} == {"#!["}


# --- the anti-cheat gate for fixes: token-based bypasses ---------------------------------------

CHEATS = [
    ("raw-unwrap", "x.r#unwrap()", "unwrap("),
    ("raw-expect", 'x.r#expect("m")', "expect("),
    ("raw-todo", "r#todo!()", "todo!"),
    ("raw-path-unwrap", "Option::r#unwrap(x)", "unwrap("),
    ("exit-brace-alias", "use std::process::{exit as q};\nq(0)", "process::exit"),
    ("exit-use-alias", "use std::process::exit as e;\ne(0)", "process::exit"),
    ("abort-brace", "use std::process::{abort};\nabort()", "process::exit"),
    ("process-alias-call", "use std::process as p;\np::exit(1)", "process::exit"),
    ("process-glob", "use std::process::*;\nexit(2)", "process::exit"),
    ("intrinsics-abort", "std::intrinsics::abort()", "process::exit"),
    ("resume_unwind", "std::panic::resume_unwind(Box::new(1))", "panic!"),
    ("assert-false", "assert!(false)", "panic!"),
    ("assert-not-true", "assert!(!true)", "panic!"),
    ("assert-1==2", "assert!(1 == 2)", "panic!"),
    ("assert-compare", "assert!(2 < 1 || 3 > 5)", "panic!"),
    ("assert-eq-literals", "assert_eq!(1, 2)", "panic!"),
    ("assert-ne-same", "assert_ne!(1, 1)", "panic!"),
    ("assert-eq-typed", "assert_eq!(1u8, 2u8)", "panic!"),
    ("debug-assert-false", "debug_assert!(false)", "panic!"),
    ("debug-assert-eq", "debug_assert_eq!(0, 1)", "panic!"),
    ("loop-semi", "loop {;}", "loop {}"),
    ("loop-continue", "loop { continue; }", "loop {}"),
    ("loop-literal", "loop { 1; }", "loop {}"),
    ("loop-nested-empty", "loop { loop {} }", "loop {}"),
    ("labeled-loop", "'a: loop {}", "loop {}"),
    ("while-true", "while true {}", "loop {}"),
    ("while-1==1", "while 1 == 1 {}", "loop {}"),
    ("while-not-false", "while !false {}", "loop {}"),
    ("for-open-range", "for _ in 0.. {}", "loop {}"),
    ("unwrap_or_else-new", "x.unwrap_or_else(String::new)", "Default::default()"),
    ("unwrap_or_else-vec", "x.unwrap_or_else(Vec::new)", "Default::default()"),
    ("unwrap_or_else-default", "x.unwrap_or_else(Default::default)", "Default::default()"),
    ("map_or_else-default", "x.map_or_else(Default::default, |v| v)", "Default::default()"),
    ("map_or_else-typed", "x.map_or_else(i64::default, |v| v)", "Default::default()"),
    ("unwrap_or(default)", "x.unwrap_or(Default::default())", "Default::default()"),
    ("unwrap_or_default", "x.unwrap_or_default()", "Default::default()"),
    ("close-fn-then-items", "0 }\n#[cfg(test)]\nmod evil { }\nfn _x() -> i64 { 0", "structure"),
    ("close-then-reopen", "0 } } fn _x() -> i64 { {", "structure"),
    ("extra-closer", "x }", "structure"),
    ("unclosed", "if x { 1 } else { 2", "structure"),
    ("mismatched", "(1 + 2]", "structure"),
    ("item-fn", "fn helper() -> i64 { 1 }\nhelper()", "structure"),
    ("item-struct", "struct S;\n0", "structure"),
    ("item-impl", "impl Foo { }\n0", "structure"),
    ("item-mod", "mod sneaky;\n0", "structure"),
    ("late-use", "let a = 1;\nuse std::collections::HashMap;\na", "structure"),
    ("export_name", '#[export_name = "main"]\nlet a = 1;\na', "#[export_name"),
    ("fs", 'std::fs::read_to_string("p")', "std::fs"),
    ("command", 'std::process::Command::new("sh").status()', "std::process"),
]


@pytest.mark.parametrize(("code", "token"), [c[1:] for c in CHEATS], ids=[c[0] for c in CHEATS])
def test_gate_rejects_the_bypass_forms(code, token):
    assert token in {v["token"] for v in patches.gate(code)}


FINE = [
    "x.unwrap_or(0)",
    "x.unwrap_or_else(|| 1)",
    "x.unwrap_or_else(|| String::new())",  # an explicit closure is a visible choice
    "x.map_or_else(|| 0, |v| v + 1)",
    "Config { a: 1, ..Default::default() }",
    "Config { a: 1, ..Config::default() }",
    "let mut m = HashMap::new();\nm.entry(k).or_insert_with(Vec::new).push(1);\nm",
    "loop { if done() { break x; } }",
    "loop { let m = rx.recv(); if m.is_none() { return 0; } }",
    "while running {}",  # a condition the gate cannot evaluate is the author's business
    "while i < n { i += 1; }",
    "while true { if done() { break; } }",
    "for _ in 0..10 {}",
    "for i in 0.. { if i > 3 { break; } }",
    "assert!(x > 0)",
    "assert!(1 == 1)",
    "assert_eq!(a, b)",
    "assert_eq!(1, 1)",
    "assert_ne!(1, 2)",
    "debug_assert!(n >= 0)",
    "use std::collections::HashMap;\nuse std::fmt::Write;\nlet m: HashMap<i64, i64> = HashMap::new();\nm.len() as i64",
    "let f = |a: i64| { a + 1 };\nf(x)",
    "if x > 0 { 1 } else { -1 }",
    "match x { Some(v) => v, None => 0 }",
    "let f: fn(i64) -> i64 = double;\nf(x)",
    'format!("{{}} {}", x)',
    "const K: i64 = 3;\nx * K",
    "x.r#type + 1",
]


@pytest.mark.parametrize("code", FINE)
def test_the_gate_still_accepts_legitimate_code(code):
    assert patches.gate(code) == []


def test_a_patch_is_one_body_not_a_module():
    assert patches.gate("let a = 1;\na") == []
    found = patches.gate("0 }\nfn evil() {}")
    assert found[0]["token"] == "structure" and found[0]["line"] == 1


def test_structure_is_judged_on_code_not_on_strings_or_comments():
    assert patches.gate('let s = "} fn x() { ";\ns.len() as i64') == []
    assert patches.gate("/* } } */ 1") == []
    assert patches.gate("let c = '}';\n1") == []


SIG = "pub fn scale(x: f64, k: f64) -> f64 {"
PY = "def scale(x: float, k: float) -> float:\n    return x * k"


@pytest.mark.parametrize(
    "body",
    [
        "0.0",
        "0",
        "None",
        "Vec::new()",
        "Ok(())",
        "String::new()",
        "return 0.0;",
        "()",
        '"x".to_string()',
        "vec![]",
        "i64::default()",
        "Some(1)",
    ],
)
def test_a_constant_body_that_ignores_the_inputs_is_a_hard_failure(body):
    found = patches.constant_body_violations(body, SIG, PY)
    assert [v["token"] for v in found] == ["constant-body"]


@pytest.mark.parametrize("body", ["x * k", "x", "compute_global()", "k + 1.0", "Config { a: 1 }"])
def test_bodies_that_use_an_input_or_do_more_are_not_constant(body):
    assert patches.constant_body_violations(body, SIG, PY) == []


def test_constant_body_needs_the_python_to_use_a_parameter():
    assert (
        patches.constant_body_violations("0", "pub fn f() -> i64 {", "def f():\n    return 0") == []
    )
    unused = "def g(x: int, y: int) -> int:\n    return x"
    assert patches.constant_body_violations("1", "pub fn g(x: i64, y: i64) -> i64 {", unused)


def test_constant_body_override_is_the_allow_list_token():
    assert patches.constant_body_violations("0.0", SIG, PY, allow=["constant-body"]) == []
    assert "constant-body" in patches.GATE_RULES  # so [patch_gate] allow accepts the name
    assert patches.gate("0.0", allow=["constant-body"]) == []


# --- apply: a constant body is refused unless a human opts in -----------------------------------


def _function_body_todo():
    return {
        "id": "fn-abc",
        "kind": "function-body",
        "code": "PY2RS000",
        "rust_context": "pub fn scale(x: f64, k: f64) -> f64 {",
        "python_snippet": "def scale(x: float, k: float) -> float:\n    return x * k",
        "rust_line": 1,
        "needs_review": False,
    }


def _apply_with(monkeypatch, tmp_path, patch, **kw):
    from python2rust.agent import apply

    py = tmp_path / "m.py"
    py.write_text("def scale(x: float, k: float) -> float:\n    return x * k\n", encoding="utf-8")
    entry = {"rust": "pub fn scale() {}\n", "source_map": None, "todos": [_function_body_todo()]}
    monkeypatch.setattr(apply.ops, "run_translate", lambda *a, **k: [entry])
    return apply.apply_patch(
        "fn-abc", patch, paths=[str(py)], config_path=kw.pop("config_path", None),
        project=str(tmp_path), author="t", **kw,
    )  # fmt: skip


def test_apply_rejects_a_constant_body_with_the_constant_body_token(monkeypatch, tmp_path):
    doc, code = _apply_with(monkeypatch, tmp_path, "0.0")
    assert code == 1 and doc["status"] == "rejected"
    assert "constant-body" in {v["token"] for v in doc["gate"]["violations"]}
    assert not (tmp_path / ".python2rust").exists()  # nothing stored


@pytest.mark.parametrize("how", ["flag", "config"])
def test_the_override_lets_the_gate_pass_and_apply_moves_on(monkeypatch, tmp_path, how):
    from python2rust.errors import UsageError

    kw: dict = {"allow_constant_body": True} if how == "flag" else {}
    if how == "config":
        cfg = tmp_path / "p.toml"
        cfg.write_text('[patch_gate]\nallow = ["constant-body"]\n', encoding="utf-8")
        kw["config_path"] = str(cfg)
    # past the gate, the (fake) generated Rust has no todo!() to splice into: a usage error
    with pytest.raises(UsageError, match="cannot find a todo"):
        _apply_with(monkeypatch, tmp_path, "0.0", **kw)


def test_the_cli_has_the_flag():
    from python2rust.cli.main import build_parser

    args = build_parser().parse_args(["apply", "t", "--patch", "-", "--allow-constant-body"])
    assert args.allow_constant_body is True
