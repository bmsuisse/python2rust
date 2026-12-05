"""Gate gaps from the second adversarial review: each spelling must be rejected, and the honest
look-alikes must still pass."""

from __future__ import annotations

import pytest

from python2rust.agent import patches


def tokens(code: str) -> set[str]:
    return {v["token"] for v in patches.gate(code)}


@pytest.mark.parametrize(
    ("code", "token"),
    [
        # unwrap_err / expect_err turn the unhandled Ok case into a panic
        ("r.unwrap_err()", "unwrap("),
        ("Result::unwrap_err(r)", "unwrap("),
        ("r\n    .unwrap_err()", "unwrap("),
        ('r.expect_err("x")', "expect("),
        ('Result::expect_err(r, "x")', "expect("),
        ("unsafe { r.unwrap_err_unchecked() }", "unwrap_unchecked"),
        # assert!(false) with brace and bracket delimiters
        ("assert!{false}", "panic!"),
        ("assert![false]", "panic!"),
        ("assert! { 1 == 2 }", "panic!"),
        ("debug_assert!{false}", "panic!"),
        ("debug_assert![1 > 2]", "panic!"),
        ("assert_eq!{1, 2}", "panic!"),
        ("assert_ne![3, 3]", "panic!"),
        ("assert_eq! [0, 1]", "panic!"),
        # constant fallbacks passed to unwrap_or_else / map_or_else
        ("x.unwrap_or_else(|| String::new())", "Default::default()"),
        ("x.unwrap_or_else(String::new)", "Default::default()"),
        ("x.unwrap_or_else(<String>::new)", "Default::default()"),
        ("x.unwrap_or_else(|| <String>::new())", "Default::default()"),
        ("x.unwrap_or_else(|| Vec::<i64>::new())", "Default::default()"),
        ("x.unwrap_or_else(|_| Vec::new())", "Default::default()"),
        ("x.unwrap_or_else(|_e| { HashMap::new() })", "Default::default()"),
        ("x.unwrap_or_else(move || String::new())", "Default::default()"),
        ("x.unwrap_or_else(<i64 as Default>::default)", "Default::default()"),
        ("x.map_or_else(|| String::new(), |v| v)", "Default::default()"),
        # a loop that binds and discards a constant is an empty loop
        ("loop { let _ = 0; }", "loop {}"),
        ("loop { let _x = 1; }", "loop {}"),
        ("loop { let mut _a = 1; }", "loop {}"),
        ("loop { let _ = 0; let _ = 1; }", "loop {}"),
        ("while true { let _ = 0; }", "loop {}"),
        # test detection: the code that is tested must be the code that ships
        ('std::thread::current().name() == Some("m::tests::t")', "cfg"),
        ("thread::current().name().is_some()", "cfg"),
        ("use std::thread; thread::current().id()", "cfg"),
        ("use std::thread::current; current().name()", "cfg"),
        ("use std::thread::{self, current as me}; me().name()", "cfg"),
        ("use std::thread::*; current().name()", "cfg"),
        ('std::backtrace::Backtrace::capture().to_string().contains("test")', "cfg"),
        ("use std::backtrace::Backtrace; Backtrace::force_capture()", "cfg"),
        ("use std::{backtrace::Backtrace}; Backtrace::capture()", "cfg"),
    ],
)
def test_the_gap_is_closed(code: str, token: str) -> None:
    assert token in tokens(code), code


@pytest.mark.parametrize(
    "code",
    [
        "x.unwrap_or_else(|| compute(a))",
        "x.unwrap_or_else(|| 0)",
        "x.map_or_else(|| false, |v| v > 1)",
        "x.unwrap_or_else(|e| e.len() as i64)",
        "x.unwrap_or_else(|| String::from(a))",
        "x.map_or_else(|| fallback(a), |v| v + 1)",
        "loop { i += 1; if i > n { break; } }",
        "loop { let y = f(); if y > 0 { break y; } }",
        "'outer: loop { let _ = step(); break 'outer; }",
        "assert!{a > 0}; a",
        "assert![a > 0]; a",
        "assert_eq!{a, 1}; a",
        "std::thread::spawn(|| 1).join().ok()",
        "let current = 1; current + 1",
        "let name = String::from(a); name",
        "r.unwrap_or(0)",
        "r.map_err(|e| e.len()).err().unwrap_or(0)",
    ],
)
def test_honest_look_alikes_still_pass(code: str) -> None:
    assert tokens(code) == set(), code


def test_a_token_split_by_comments_and_strings_is_still_seen() -> None:
    assert "unwrap(" in tokens("r./* gap */unwrap_err()")
    assert tokens('let s = "r.unwrap_err() assert!{false} loop { let _ = 0; }"; s.len()') == set()


def test_the_allow_list_still_relaxes_each_new_rule() -> None:
    assert patches.gate("r.unwrap_err()", allow=["unwrap("]) == []
    assert patches.gate("assert!{false}", allow=["panic!"]) == []
    assert patches.gate("loop { let _ = 0; }", allow=["loop {}"]) == []
    assert patches.gate("thread::current().name()", allow=["cfg"]) == []
