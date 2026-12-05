"""The Rust lexer behind the host-access scan, and the leaks the old regex stripping allowed."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from python2rust.agent import patches, rustlex
from python2rust.agent.rustlex import LexError, lex
from python2rust.verify import check, sandbox

DATA = Path(__file__).parent / "data" / "lexleak"
SECRET = "TOP-SECRET-LINE-lex-77c1"


def kinds(code: str) -> list[tuple[str, str]]:
    return [(t.kind, t.text) for t in lex(code)]


def idents(code: str) -> list[str]:
    return [t.text for t in lex(code) if t.kind == "ident"]


# --- what rustc sees ------------------------------------------------------------------------------


def test_a_lifetime_followed_by_hash_and_quote_is_not_a_raw_string() -> None:
    toks = kinds("""stringify!('r#"x"); include_str!("F")""")
    assert ("lifetime", "'r") in toks and ("punct", "#") in toks and ("string", '"x"') in toks
    assert "include_str" in [text for kind, text in toks if kind == "ident"]


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("'a'", [("char", "'a'")]),
        ("'\\''", [("char", "'\\''")]),
        ("'\"'", [("char", "'\"'")]),
        ("'\\u{1F600}'", [("char", "'\\u{1F600}'")]),
        ("'static", [("lifetime", "'static")]),
        ("'_", [("lifetime", "'_")]),
        ("'r#try", [("lifetime", "'r#try")]),
        ("b'x'", [("char", "b'x'")]),
        ("b'\\n'", [("char", "b'\\n'")]),
        ('"a\\"b"', [("string", '"a\\"b"')]),
        ('b"x"', [("string", 'b"x"')]),
        ('c"x"', [("string", 'c"x"')]),
        ('r"a\\"', [("string", 'r"a\\"')]),
        ('r#"a"b"#', [("string", 'r#"a"b"#')]),
        ('r##"a"#b"##', [("string", 'r##"a"#b"##')]),
        ('br#"x"#', [("string", 'br#"x"#')]),
        ('cr"x"', [("string", 'cr"x"')]),
        ("r#unwrap", [("ident", "unwrap")]),
        (
            "/* a /* nested */ still */ x",
            [("comment", "/* a /* nested */ still */"), ("ident", "x")],
        ),
        ("/**/ x", [("comment", "/**/"), ("ident", "x")]),
        ("// c\nx", [("comment", "// c"), ("ident", "x")]),
        ("1..2", [("number", "1"), ("punct", ".."), ("number", "2")]),
        ("1.5e+3f64", [("number", "1.5e+3f64")]),
        (
            "1.max(2)",
            [
                ("number", "1"),
                ("punct", "."),
                ("ident", "max"),
                ("punct", "("),
                ("number", "2"),
                ("punct", ")"),
            ],
        ),
        ("0xdead_beef", [("number", "0xdead_beef")]),
        ("x.0.1", [("ident", "x"), ("punct", "."), ("number", "0.1")]),
    ],
)
def test_token_kinds(code: str, expected: list[tuple[str, str]]) -> None:
    assert kinds(code) == expected


def test_identifiers_are_nfc_normalised_and_raw_prefix_dropped() -> None:
    assert idents("r#match cafe\u0301") == ["match", "café"]


def test_a_block_comment_inside_a_string_and_a_string_inside_a_comment_are_inert() -> None:
    assert idents('"/* x" include_str /* "y */ z') == ["include_str", "z"]
    assert idents('/* " */ a "*/" b') == ["a", "b"]


def test_a_raw_string_hides_a_comment_opener() -> None:
    assert idents('r#"/*"# a') == ["a"]


# --- strictness: anything dubious is an error -----------------------------------------------------


@pytest.mark.parametrize(
    "code",
    [
        '"never closed',
        'r#"never closed"',
        'r##"closed with one hash"#',
        "/* never closed",
        "/* a /* nested but closed once */",
        "'ab'",
        "'''",
        "'\\",
        "'",
        "b'xy'",
        'foo"x"',
        "foo'x'",
        'foo#"x"#',
        "r##x",
        "x \\ y",
        "x ` y",
        "a \u00a0 b",  # a no-break space is not whitespace to rustc
        "a \u2603 b",  # a symbol outside a literal
        "x\x00y",
    ],
)
def test_undecidable_input_is_a_lex_error(code: str) -> None:
    with pytest.raises(LexError):
        lex(code)


def test_the_line_of_an_error_is_reported() -> None:
    with pytest.raises(LexError) as e:
        lex('a\nb\n"open')
    assert e.value.line == 3


def test_lenient_mode_never_raises_and_swallows_the_rest_into_the_broken_token() -> None:
    toks = lex('a "open b', strict=False)
    assert [t.kind for t in toks] == ["ident", "string"]
    assert rustlex.blank_noise('x "open include_str') == "x " + " " * 17


def test_blank_noise_keeps_offsets_and_newlines() -> None:
    src = "a /* x\ny */ \"s\ns\" 'c' b"
    out = rustlex.blank_noise(src)
    assert len(out) == len(src) and out.count("\n") == src.count("\n")
    assert out.split() == ["a", "b"]


def test_valid_rust_is_never_rejected() -> None:
    src = (
        "#![allow(unused)]\n"
        "pub fn f<'a, T: 'a>(x: &'a T, s: &'static str) -> usize {\n"
        "    'outer: loop { break 'outer; }\n"
        "    let c = '\\''; let d = '\"'; let e = b'\\\\'; let r = r#\"q\"#;\n"
        "    let _ = (1_000u32, 0.5, 1e-3, 2., 0b1010, 0o7);\n"
        "    /* /* nested */ */ s.len() + r#type(x) // done\n"
        "}\n"
    ).replace("r#type(x)", "1")
    assert lex(src)


# --- the gate and the scan use it -----------------------------------------------------------------


def _template(name: str, target: Path | str) -> str:
    return (DATA / name).read_text(encoding="utf-8").replace("@TARGET@", str(target))


@pytest.mark.parametrize("name", ["include.rs", "include_bytes.rs"])
@pytest.mark.parametrize(
    "target", ["/etc/hosts", "~/.cargo/env", "/proj/.env", "/outside/secret.txt"]
)
def test_the_lexer_confusion_fixtures_are_rejected_by_the_host_scan_and_the_gate(
    name: str, target: str
) -> None:
    code = _template(name, target)
    for found in (patches.host_access_violations(code), patches.gate(code)):
        assert "include!" in {v["token"] for v in found}, (name, found)


def test_a_comment_or_string_still_hides_nothing_the_scan_should_see() -> None:
    code = 'fn f() { let _ = "include_str!(x)"; /* include_str!("y") */ }'
    assert patches.host_access_violations(code) == []


@pytest.mark.parametrize(
    "code",
    [
        'const S: &str = "open',
        'const S: &str = r#"open";',
        "/* open",
        "const C: char = 'ab';",
        'const S: &str = foo"x";',
        "const S: u8 = 1; \u2603",
    ],
)
def test_code_that_cannot_be_lexed_is_rejected_and_cannot_be_allowed(code: str) -> None:
    for found in (
        patches.gate(code),
        patches.gate(code, allow=["unlexable"]),
        patches.host_access_violations(code),
    ):
        assert [v["token"] for v in found] == ["unlexable"], (code, found)


def test_strip_noise_matches_the_lexer_on_the_confusion_input() -> None:
    clean = patches.strip_noise("""stringify!('r#"x"); include_str!("F"); const _:&str="#";""")
    assert "include_str" in clean and '"F"' not in clean and '"x"' not in clean


# --- end to end: the sandbox keeps the secret even when the scan is bypassed -----------------------

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")
needs_sandbox = pytest.mark.skipif(sandbox.find() is None, reason="no compile sandbox tool")


def _compile(rust: str, **kw: Any) -> dict[str, Any]:
    return check.run_check([check.CheckModule("<rust>", rust)], **kw)


@needs_cargo
@needs_sandbox
def test_the_leak_fixture_cannot_print_a_file_inside_the_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(check.NO_DEFAULT_DEPS_ENV, "1")
    secret = tmp_path / "outside" / "secret.txt"
    secret.parent.mkdir()
    secret.write_text(SECRET, encoding="utf-8")
    code = _template("include.rs", secret)
    # control: the scan was fooled before, and an unconfined compile prints the file
    assert SECRET in json.dumps(_compile(code), default=str), "the control must leak"
    boxed = _compile(code, sandbox=True)
    assert boxed["status"] == "errors"
    assert SECRET not in json.dumps(boxed, default=str)


def test_mcp_check_rust_rejects_the_leak_fixture_before_compiling(tmp_path: Path) -> None:
    pytest.importorskip("mcp")
    from python2rust.server.mcp_server import build_server
    from tests.test_mcp import call

    srv = build_server(str(tmp_path), allow_compile=True, allow_unsandboxed_compile=True)
    doc = call(srv, "check_rust", {"rust_source": _template("include.rs", "/etc/hosts")})
    assert doc["ok"] is False and doc["error"]["kind"] == "usage"
    assert "rejected before compiling: include!" in doc["error"]["message"]
