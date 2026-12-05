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
    code = 'fn f() { let _ = std::fs::read("data.txt"); }'
    assert patches.gate(code, allow=["std::fs"]) == []  # [patch_gate] allow, a human decision
    assert [v["token"] for v in patches.host_access_violations(code)] == ["std::fs"]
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
