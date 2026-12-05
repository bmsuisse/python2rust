"""The patch overlay: agent fixes live in `.python2rust/patches/`, keyed by stable TODO id.

Generated Rust is never edited by hand. An agent submits the replacement for one `todo!()`
(`python2rust apply`); it is stored here, and every later `translate` splices it back in after
generation, so re-translating is always safe. A patch is stored as accepted only if it passes the
anti-cheat gate and the verification ladder; the gate rejects the usual ways of "fixing" a TODO
without solving it (`todo!`, `unwrap(`, `#[allow`, ...).
"""

from __future__ import annotations

import ast
import hashlib
import json
import operator
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from python2rust import __version__
from python2rust.agent import rustlex
from python2rust.errors import UsageError
from python2rust.verify import keystore
from python2rust.verify.check import map_line

STATE_DIR = ".python2rust"
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")

# token name (as written in a config allow-list) -> (regex on comment/string-free code, reason)
GATE_RULES: dict[str, str] = {
    "todo!": "todo!() is the problem being fixed, not a fix",
    "unimplemented!": "unimplemented!() is a stub, not a fix",
    "unreachable!": "unreachable!() claims a case cannot happen instead of handling it",
    "unwrap(": "unwrap() (also as Option::unwrap / Result::unwrap) turns an unhandled case into a panic; propagate or handle it",
    "expect(": "expect() (also as Option::expect / Result::expect) turns an unhandled case into a panic; propagate or handle it",
    "unwrap_unchecked": "unwrap_unchecked is undefined behaviour on the unhandled case",
    "panic!": "panic!()/panic_any()/assert!(false) hide a missing translation behind a crash",
    "process::exit": "std::process::abort/exit ends the program instead of handling the case",
    "loop {}": "an empty loop hangs instead of computing the result",
    "#[allow": "#[allow] / #[expect] silence the compiler instead of fixing the code",
    "Default::default()": "Default::default() / T::default() / unwrap_or_default() as a stand-in value hides missing logic (struct update `..Default::default()` is fine)",
    "unsafe": "unsafe code is never an acceptable automatic fix",
    "transmute": "mem::transmute reinterprets memory; it is never an acceptable automatic fix",
    "asm!": "inline assembly is never an acceptable automatic fix",
    # host access: these make the compiler read files or run code from the build machine
    "include!": "include!/include_str!/include_bytes! make the compiler read a file from the host",
    "env!": "env!/option_env! read the host's environment at compile time",
    "#[path": "#[path] makes the compiler read a module from an arbitrary file",
    "build.rs": "build scripts run arbitrary code on the host when the crate is compiled",
    "concat_idents": "concat_idents! builds macro names the scan cannot see",
    "std::fs": "std::fs reads or writes files of the machine that compiles or tests the code",
    "std::process": "std::process starts programs on the host",
    "std::net": "std::net opens network connections from the host",
    "std::env": "std::env reads the host's environment",
    "std::os": "std::os reaches platform APIs (raw file descriptors, unix extensions)",
    "macro_rules": "macro definitions (macro_rules!, macro) can rename a denied macro past the scan",
    "extern": "extern blocks and `extern crate` reach libc or rename std past the scan",
    "std-alias": "aliasing the std/core/alloc crate root hides host-access paths from the scan",
    "#[cfg_attr": "#[cfg_attr] applies another attribute (path, link, ...) conditionally, past the scan",
    "#[export_name": "#[export_name] / #[no_mangle] / #[used] place symbols the linker or loader may run",
    "#[link": "#[link], #[link_name] and #[link_section] pull in native code",
    "#[proc_macro": "#[proc_macro...] defines compile-time code that runs on the host",
    "#![": "inner attributes (#![...]) change crate-wide behaviour; only the tool's own header is allowed",
    "cfg": "cfg!(...), #[cfg(...)], std::thread::current() and std::backtrace make a patch behave "
    "differently under test or in another configuration: the code that is tested must be the "
    "code that ships",
    "unlexable": "the Rust cannot be tokenised with certainty (unterminated or malformed literal or "
    "comment, reserved prefix, stray character), so no scan of it can be trusted",
    "structure": "a patch must be exactly one function body or expression: unbalanced braces or brackets, "
    "or items (fn, struct, impl, mod, trait, enum, a late `use`) outside the body, are not part of a fix",
    "constant-body": "the replacement ignores every parameter the Python uses and is only a constant "
    "(literals, unit, Default-like values): it compiles without translating anything",
}

_RAW_BUILD = re.compile(r"\bbuild\.rs\b|\bcargo:(?:rustc|rerun|warning|include)")

# The subset that must hold even for whole modules written by a model (not only for fixes): code
# that is merely compiled must not read the host's files or run host code. It is a deny-list on
# NAMES (not call shapes), so aliasing (`use std::include_str as i`) and macros cannot get around it;
# the real boundary for such code is the compile sandbox (verify/sandbox.py).
HOST_ACCESS = (
    "include!",
    "env!",
    "#[path",
    "build.rs",
    "asm!",
    "concat_idents",
    "std::fs",
    "std::process",
    "std::net",
    "std::env",
    "std::os",
    "macro_rules",
    "extern",
    "std-alias",
    "#[cfg_attr",
    "#[export_name",
    "#[link",
    "#[proc_macro",
    "#![",
    "unlexable",
)


def host_access_violations(code: str) -> list[dict[str, Any]]:
    """Violations of the host-access rules in `code` (comments and string literals are ignored)."""
    return gate(code, allow=[t for t in GATE_RULES if t not in HOST_ACCESS])


_STD_ROOTS = frozenset({"std", "core", "alloc"})
_HOST_MODULES = frozenset({"fs", "process", "net", "env", "os"})
_ALWAYS_DENIED = {
    "include_str": "include!",
    "include_bytes": "include!",
    "option_env": "env!",
    "concat_idents": "concat_idents",
    "global_asm": "asm!",
    "naked_asm": "asm!",
}
# plain words that are only denied as a macro call, a std path or inside a `use std...` statement
_MACRO_NAMES = {"include": "include!", "env": "env!", "asm": "asm!", "cfg": "cfg"}
_ATTR_NAMES = {
    "cfg": "cfg",
    "cfg_attr": "#[cfg_attr",
    "path": "#[path",
    "export_name": "#[export_name",
    "no_mangle": "#[export_name",
    "used": "#[export_name",
    "link": "#[link",
    "link_name": "#[link",
    "link_section": "#[link",
}


def tokenize(code: str, *, strict: bool = True) -> list[tuple[str, int]]:
    """(token, line) of the code in `code`: no comments, strings or char literals, and `r#name`
    is `name`. Strict: raises `rustlex.LexError` when rustc's tokenisation cannot be established."""
    toks = rustlex.code_tokens(code, strict=strict)
    lines = [0] * len(toks)
    line, pos = 1, 0
    for k, t in enumerate(toks):
        line += code.count("\n", pos, t.start)
        pos = t.start
        lines[k] = line
    return [(t.text, lines[k]) for k, t in enumerate(toks)]


def _host_hits(toks: list[tuple[str, int]]) -> list[tuple[str, int]]:
    """The HOST_ACCESS token rules: denied names anywhere, std host modules, macro/attr escapes."""
    from python2rust.verify.check import LIB_ALLOW

    header = [t for t, _ in tokenize(LIB_ALLOW)]
    hits: list[tuple[str, int]] = []
    n = len(toks)

    def t(i: int) -> str:
        return toks[i][0] if 0 <= i < n else ""

    for i, (x, line) in enumerate(toks):
        if x in _ALWAYS_DENIED:
            hits.append((_ALWAYS_DENIED[x], line))
        elif x in _HOST_MODULES and t(i - 1) == "::" and t(i - 2) in _STD_ROOTS:
            hits.append((f"std::{x}", line))
        elif x in _MACRO_NAMES and (
            t(i + 1) == "!" or (t(i - 1) == "::" and t(i - 2) in _STD_ROOTS)
        ):
            hits.append((_MACRO_NAMES[x], line))
        elif x == "macro_rules" or x == "macro":
            hits.append(("macro_rules", line))
        elif x == "extern":
            hits.append(("extern", line))
        elif x == "use":
            end = next((j for j in range(i, n) if t(j) == ";"), n)
            stmt = [toks[j][0] for j in range(i + 1, end)]
            if _STD_ROOTS.intersection(stmt):
                for j in range(i + 1, end):
                    y = t(j)
                    if y in _HOST_MODULES:
                        hits.append((f"std::{y}", toks[j][1]))
                    elif y in _MACRO_NAMES:
                        hits.append((_MACRO_NAMES[y], toks[j][1]))
                    elif y == "as" and (t(j - 1) in _STD_ROOTS or t(j - 1) == "self"):
                        hits.append(("std-alias", toks[j][1]))
        elif x == "#":
            j = i + 1 + (t(i + 1) == "!")
            if t(j) != "[":
                continue
            k, depth = j, 0
            while k < n:
                depth += (t(k) == "[") - (t(k) == "]")
                if depth == 0:
                    break
                k += 1
            body = [toks[m][0] for m in range(j, k + 1)]
            if t(i + 1) == "!" and [toks[m][0] for m in range(i, k + 1)] != header:
                hits.append(("#![", line))
            idents = [y for y in body if y[:1].isalpha() or y[:1] == "_"]
            lead = idents[1:2] if idents[:1] == ["unsafe"] else idents[:1]
            if lead and lead[0] in _ATTR_NAMES:
                hits.append((_ATTR_NAMES[lead[0]], line))
            elif lead and lead[0].startswith("proc_macro"):
                hits.append(("#[proc_macro", line))
    return hits


def _scan_tokens(toks: list[tuple[str, int]]) -> list[tuple[str, int]]:
    """Token-sequence rules on comment/string-free code, so spacing and line breaks cannot hide a call."""
    hits: list[tuple[str, int]] = []
    n = len(toks)

    def t(i: int) -> str:
        return toks[i][0] if 0 <= i < n else ""

    # `use std::process as p;` makes `p::exit(..)` a process exit
    aliases = {t(i + 2) for i in range(n) if t(i) == "process" and t(i + 1) == "as"} - {""}
    for i, (x, line) in enumerate(toks):
        prv, nxt = t(i - 1), t(i + 1)
        bang = nxt == "!"
        if x == "todo" and bang:
            hits.append(("todo!", line))
        elif x == "unimplemented" and bang:
            hits.append(("unimplemented!", line))
        elif x in ("unreachable", "unreachable_unchecked") and (bang or nxt == "("):
            hits.append(("unreachable!", line))
        elif x in ("unwrap", "unwrap_err") and prv in (".", "::"):
            hits.append(("unwrap(", line))
        elif x in ("expect", "expect_err") and prv in (".", "::"):
            hits.append(("expect(", line))
        elif x in ("unwrap_unchecked", "unwrap_err_unchecked"):
            hits.append(("unwrap_unchecked", line))
        elif x == "current" and prv == "::" and t(i - 2) == "thread":
            hits.append(("cfg", line))  # thread::current().name() is "m::tests::t" under cargo test
        elif x in ("Backtrace", "backtrace") and (x == "Backtrace" or prv == "::"):
            hits.append(("cfg", line))  # a backtrace shows the test harness' frames
        elif x == "use":
            end = next((j for j in range(i, n) if t(j) == ";"), n)
            stmt = {toks[j][0] for j in range(i + 1, end)}
            if "thread" in stmt and stmt & {"current", "*"}:
                hits.append(("cfg", line))
        elif (
            (x == "panic" and bang)
            or (x == "panic_any" and nxt == "(")
            or (x == "resume_unwind" and (nxt == "(" or prv == "::"))
        ):
            hits.append(("panic!", line))
        elif x in ("abort", "exit") and (
            (prv == "::" and (t(i - 2) in ("process", "intrinsics", "libc") or t(i - 2) in aliases))
            or (nxt == "(" and prv not in (".", "::"))
        ):
            hits.append(("process::exit", line))
        elif x == "unsafe":
            hits.append(("unsafe", line))
        elif x.startswith("transmute"):
            hits.append(("transmute", line))
        elif x == "Default" and nxt == "::" and t(i + 2) == "default" and prv != "..":
            hits.append(("Default::default()", line))
        elif x == "default" and prv == "::" and nxt in ("(", ",", ")") and t(i - 2) != "Default":
            if t(i - 3) != "..":  # `..Config::default()` is a struct update, not a stand-in
                hits.append(("Default::default()", line))
        elif x == "unwrap_or_default" and prv == ".":
            hits.append(("Default::default()", line))
        elif x == "#":
            j = i + 1 + (t(i + 1) == "!")
            if t(j) == "[":
                depth, k, idents = 0, j, []
                while k < n:
                    if t(k) == "[":
                        depth += 1
                    elif t(k) == "]":
                        depth -= 1
                        if depth == 0:
                            break
                    elif toks[k][0][:1].isalpha() or toks[k][0][:1] == "_":
                        idents.append(toks[k][0])
                    k += 1
                if idents[:1] == ["path"]:
                    hits.append(("#[path", line))
                if "allow" in idents or "expect" in idents:
                    hits.append(("#[allow", line))
    return hits


_CLOSE = {"(": ")", "[": "]", "{": "}"}
_NUMBER = re.compile(r"(\d[\d_]*(?:\.\d+)?)(?:[iuf](?:8|16|32|64|128|size))?")
_COMPARE: dict[type[ast.cmpop], Callable[[Any, Any], bool]] = {
    ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
    ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
}  # fmt: skip
_ASSERT_EQ = {
    "assert_eq": True,
    "debug_assert_eq": True,
    "assert_ne": False,
    "debug_assert_ne": False,
}


def _group(toks: list[tuple[str, int]], i: int) -> tuple[int, list[str]] | None:
    """(index of the matching close, inner tokens) of the bracket opened at toks[i], or None."""
    stack: list[str] = []
    for j in range(i, len(toks)):
        x = toks[j][0]
        if x in _CLOSE:
            stack.append(_CLOSE[x])
        elif x in _CLOSE.values():
            if not stack or stack.pop() != x:
                return None
            if not stack:
                return j, [w for w, _ in toks[i + 1 : j]]
    return None


def _args(inner: list[str]) -> list[list[str]]:
    """Top-level comma-separated argument token lists."""
    out: list[list[str]] = [[]]
    depth = 0
    for w in inner:
        depth += w in _CLOSE
        depth -= w in _CLOSE.values()
        if w == "," and depth == 0:
            out.append([])
        else:
            out[-1].append(w)
    return out


def _const_value(words: list[str]) -> bool | int | float | None:
    """Value of an expression made only of number/bool literals, `!`, `&&`, `||`, comparisons."""
    parts = []
    for w in words:
        m = _NUMBER.fullmatch(w)
        if m:
            parts.append(m.group(1))
        elif w in ("true", "false"):
            parts.append(w.capitalize())
        else:
            parts.append({"!": " not ", "&&": " and ", "||": " or "}.get(w, w))
    try:
        tree = ast.parse(" ".join(parts).strip(), mode="eval").body
    except SyntaxError:
        return None

    def ev(node: ast.expr) -> Any:
        if isinstance(node, ast.Constant) and isinstance(node.value, bool | int | float):
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not | ast.USub):
            v = ev(node.operand)
            return (not v) if isinstance(node.op, ast.Not) else -v
        if isinstance(node, ast.BoolOp):
            vals = [ev(v) for v in node.values]
            return all(vals) if isinstance(node.op, ast.And) else any(vals)
        if isinstance(node, ast.Compare):
            left, ok = ev(node.left), True
            for op, right in zip(node.ops, node.comparators, strict=True):
                r = ev(right)
                ok = ok and _COMPARE[type(op)](left, r)
                left = r
            return ok
        raise ValueError(node)

    try:
        return ev(tree)
    except ValueError, TypeError, KeyError:
        return None


_NO_EFFECT_WORDS = frozenset({"continue", "true", "false", "let", "mut"})


def _trivial(body: list[str]) -> bool:
    """A loop body without a real name: it computes and reads nothing. `continue`, literals and
    `let _x = 0;` bind and discard a constant, which is the same as an empty body."""
    return not any(w[:1].isalpha() and w not in _NO_EFFECT_WORDS for w in body)


def _stand_in_fallback(first: list[str]) -> bool:
    """A fallback argument that only builds an empty or default value, however it is spelled:
    `String::new`, `<String>::new`, `Vec::<i64>::new`, `|| String::new()`, `|_| { Vec::new() }`.
    A closure that returns a literal (`|| 0`) is a visible, deliberate choice and passes."""
    body = first[1:] if first[:1] == ["move"] else first
    closure = False
    if body[:1] == ["||"]:
        body, closure = body[1:], True
    elif body[:1] == ["|"] and "|" in body[1:]:
        body, closure = body[body.index("|", 1) + 1 :], True
    if body[:1] == ["{"] and body[-1:] == ["}"]:
        body = body[1:-1]
    if closure and body[-2:] == ["(", ")"]:
        body = body[:-2]
    if not body:
        return False
    path = all(w in ("::", "<", ">", "as") or w[:1].isalpha() or w[:1] == "_" for w in body)
    return path and len(body) >= 3 and body[-1] in ("new", "default") and body[-2] == "::"


def _shape_hits(toks: list[tuple[str, int]]) -> list[tuple[str, int]]:
    """Rules that need the shape of the code: constant-false asserts, empty infinite loops,
    constant stand-ins passed as a fallback, process exit imports, and the patch's structure."""
    hits: list[tuple[str, int]] = []
    n = len(toks)

    def t(i: int) -> str:
        return toks[i][0] if 0 <= i < n else ""

    in_use: set[int] = set()  # token indices that belong to a `use ...;` declaration
    for i, (x, _) in enumerate(toks):
        if x == "use":
            in_use.update(range(i, next((j for j in range(i, n) if t(j) == ";"), n - 1) + 1))
    stack: list[tuple[str, int]] = []
    leading_use = True  # still inside the block of `use` declarations that may open a body
    for i, (x, line) in enumerate(toks):
        nxt = t(i + 1)
        if x in _CLOSE:
            stack.append((_CLOSE[x], line))
        elif x in _CLOSE.values() and (not stack or stack.pop()[0] != x):
            return [*hits, ("structure", line)]  # nothing after an extra closer can be trusted
        if not stack:
            item = x in ("struct", "enum", "impl", "mod", "trait") or (x == "fn" and nxt != "(")
            if item or (x == "use" and not leading_use):
                hits.append(("structure", line))
            if i not in in_use:
                leading_use = False
        if x in ("assert", "debug_assert") and nxt == "!" and t(i + 2) in _CLOSE:
            if (g := _group(toks, i + 2)) and _const_value(_args(g[1])[0]) is False:
                hits.append(("panic!", line))
        elif x in _ASSERT_EQ and nxt == "!" and t(i + 2) in _CLOSE:
            if (g := _group(toks, i + 2)) and len(a := _args(g[1])) >= 2:
                left, right = _const_value(a[0]), _const_value(a[1])
                if left is not None and right is not None and (left == right) != _ASSERT_EQ[x]:
                    hits.append(("panic!", line))
        elif x in ("loop", "while", "for"):
            k = i + 1
            while k < n and t(k) != "{" and t(k) != ";":
                k += 1
            body = _group(toks, k) if t(k) == "{" else None
            if body is None:
                continue
            head = [w for w, _ in toks[i + 1 : k]]
            if x == "loop":
                forever = not head
            elif x == "while":
                forever = _const_value(head) is True
            else:  # `for _ in 0.. {}`: an open-ended range
                forever = "in" in head and "".join(head[head.index("in") + 1 :]).endswith("..")
            if forever and _trivial(body[1]) and not {"break", "return"} & set(body[1]):
                hits.append(("loop {}", line))
        elif x in ("unwrap_or_else", "map_or_else") and nxt == "(":
            if (g := _group(toks, i + 1)) and _stand_in_fallback(_args(g[1])[0]):
                hits.append(("Default::default()", line))
        elif x == "use":
            end = next((j for j in range(i, n) if t(j) == ";"), n)
            stmt = {toks[j][0] for j in range(i + 1, end)}
            if "process" in stmt and stmt & {"exit", "abort"}:
                hits.append(("process::exit", line))
    if stack:
        hits.append(("structure", stack[-1][1]))
    return hits


def sha(text: str) -> str:
    return hashlib.sha256(text.strip().encode()).hexdigest()


# --- anti-cheat gate ----------------------------------------------------------------------------


def strip_noise(code: str) -> str:
    """Blank out comments, string and char literals (keeping newlines) so tokens only match code.

    Lenient (never raises) and the same length as `code`; the gate itself lexes strictly."""
    return rustlex.blank_noise(code)


def gate(patch: str, allow: Sequence[str] = ()) -> list[dict[str, Any]]:
    """Violations of the anti-cheat gate in `patch` (empty list = passed). `allow` names tokens.

    The Rust is tokenised after comments and string literals are blanked, so whitespace, line
    breaks and path-call forms (`Option::unwrap(x)`, `todo !()`) match like their plain spelling.
    """
    unknown = [a for a in allow if a not in GATE_RULES]
    if unknown:
        raise UsageError(
            f"patch_gate.allow has unknown tokens {unknown}; known: {sorted(GATE_RULES)}"
        )
    try:
        toks = tokenize(patch)
    except rustlex.LexError as exc:  # never allowable: the scans below cannot be trusted
        return [
            {
                "token": "unlexable",
                "line": exc.line,
                "message": f"{GATE_RULES['unlexable']}: {exc.message}",
            }
        ]
    hits = _scan_tokens(toks) + _host_hits(toks) + _shape_hits(toks)
    hits += [("build.rs", patch.count("\n", 0, m.start()) + 1) for m in _RAW_BUILD.finditer(patch)]
    found = {
        (token, line): {"token": token, "line": line, "message": GATE_RULES[token]}
        for token, line in hits
        if token not in allow
    }
    return sorted(found.values(), key=lambda v: (v["line"], v["token"]))


def constant_body_warnings(patch: str, signature: str, python_snippet: str) -> list[dict[str, Any]]:
    """Warn (not reject) when a replacement body ignores every parameter although the Python uses them.

    A body that is just a constant of the return type is the classic way to make a function
    compile without translating it. Fuzzy by nature, so this is a warning for the reviewer.
    """
    head = re.search(r"\bfn\s+\w+\s*(?:<[^>]*>)?\s*\((.*?)\)\s*(?:->|\{|where)", signature, re.S)
    params = [
        p
        for p in re.findall(r"(?:^|,)\s*(?:mut\s+)?(\w+)\s*:", head.group(1) if head else "")
        if p != "self"
    ]
    used_in_python = [
        p for p in params if len(re.findall(rf"\b{re.escape(p)}\b", python_snippet)) >= 2
    ]
    idents = {tok for tok, _ in tokenize(patch, strict=False)}
    if used_in_python and not any(p in idents for p in used_in_python):
        return [
            {
                "token": "constant-body",
                "line": 1,
                "message": f"the replacement never uses {', '.join(used_in_python)}, which the Python uses: "
                "a body that ignores its inputs is probably a placeholder",
            }
        ]
    return []


# names that may appear in a body that is "only a constant": literals, unit, Default-like values
_CONSTANT_WORDS = frozenset({
    "None",
    "Some",
    "Ok",
    "Err",
    "Default",
    "default",
    "new",
    "String",
    "Vec",
    "HashMap",
    "HashSet",
    "BTreeMap",
    "BTreeSet",
    "VecDeque",
    "IndexMap",
    "from",
    "to_string",
    "to_owned",
    "into",
    "vec",
    "return",
    "as",
    "true",
    "false",
    "bool",
    "str",
    "char",
    "i8",
    "i16",
    "i32",
    "i64",
    "i128",
    "isize",
    "u8",
    "u16",
    "u32",
    "u64",
    "u128",
    "usize",
    "f32",
    "f64",
})  # fmt: skip


def constant_body_violations(
    patch: str, signature: str, python_snippet: str, allow: Sequence[str] = ()
) -> list[dict[str, Any]]:
    """Hard failure (token `constant-body`) for a body that ignores every parameter the Python uses
    AND is only literals, unit or Default-like constructors (`0`, `None`, `Vec::new()`, `Ok(())`).

    That is the cheapest way to make a function compile without translating it. `constant_body_warnings`
    still covers the fuzzy case (any body that ignores its inputs). The override is a human decision:
    `constant-body` in `[patch_gate] allow`, or the apply flag `--allow-constant-body` (the caller adds
    the token to `allow`).
    """
    if "constant-body" in allow:
        return []
    ignores = constant_body_warnings(patch, signature, python_snippet)
    words = [w for w, _ in tokenize(patch, strict=False) if w[:1].isalpha() or w[:1] == "_"]
    if ignores and all(w in _CONSTANT_WORDS for w in words):
        return [{**ignores[0], "message": GATE_RULES["constant-body"]}]
    return []


def gate_allowlist(config_path: str | None) -> list[str]:
    """`[patch_gate] allow = [...]` from the config file (a table owned by the CLI, not the core)."""
    if not config_path:
        return []
    import tomllib

    try:
        data = tomllib.loads(Path(config_path).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise UsageError(f"cannot read config {config_path}: {exc}") from exc
    allow = data.get("patch_gate", {}).get("allow", [])
    if not isinstance(allow, list) or not all(isinstance(a, str) for a in allow):
        raise UsageError("patch_gate.allow must be a list of token strings")
    return allow


# --- store --------------------------------------------------------------------------------------


def check_id(todo_id: str) -> str:
    if not _ID.fullmatch(todo_id):
        raise UsageError(f"invalid TODO id {todo_id!r}")
    return todo_id


class PatchStore:
    """`<root>/.python2rust/patches/<todo_id>.rs` + `<todo_id>.json` metadata."""

    def __init__(self, root: str | Path = ".", allow: Sequence[str] = ()):
        self.root = Path(root)
        self.dir = self.root / STATE_DIR / "patches"
        self.allow = list(
            allow
        )  # the project's `[patch_gate] allow`, used when stored patches re-run the gate

    def exists(self) -> bool:
        return self.dir.is_dir()

    @staticmethod
    def _signed(todo_id: str, record: dict[str, Any], patch: str) -> bytes:
        """What the MAC covers: the whole record (status, verified level, snippet and function
        hashes, author, ...) except the tag itself, the TODO id and the patch body."""
        body = {k: v for k, v in record.items() if k != "mac"}
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        return json.dumps([todo_id, canonical, patch.strip()]).encode()

    def authentic(self, todo_id: str, patch: str, meta: dict[str, Any]) -> bool:
        """True when the record carries a valid MAC of this machine's secret for exactly this
        id, body and metadata. Editing any of them, deleting the tag, or copying the store from
        another machine (another secret) makes it False."""
        if meta.get("todo_id") != todo_id:
            return False
        try:
            return keystore.verify_mac("patch", self._signed(todo_id, meta, patch), meta.get("mac"))
        except TypeError, ValueError:
            return False

    def save(self, todo_id: str, patch: str, meta: dict[str, Any]) -> Path:
        check_id(todo_id)
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / f"{todo_id}.rs"
        path.write_text(patch.strip() + "\n", encoding="utf-8")
        record = {
            "todo_id": todo_id,
            "tool_version": __version__,
            "created": _now(),
            **meta,
            "patch_sha256": sha(patch),  # a later edit of the .rs is detected, never spliced
        }
        record = json.loads(json.dumps(record))  # exactly what `load` will read back
        record["mac"] = keystore.mac("patch", self._signed(todo_id, record, patch))
        (self.dir / f"{todo_id}.json").write_text(
            json.dumps(record, indent=2) + "\n", encoding="utf-8"
        )
        return path

    def trusted(self, todo_id: str) -> dict[str, Any] | None:
        """The metadata of a stored patch if (and only if) its MAC verifies; else None."""
        found = self.load(todo_id)
        return found[1] if found and self.authentic(todo_id, *found) else None

    def verify_all(self) -> list[dict[str, Any]]:
        """One entry per stored patch: `ok` says whether its MAC verifies. `done` calls this (via
        `patches.verify_all(root)`) before it trusts any `status` or `verified_level`; an entry
        that is not `ok` carries no status and no level, whatever the file claims."""
        out: list[dict[str, Any]] = []
        for pid in self.ids():
            try:
                found = self.load(pid)
            except UsageError as exc:
                out.append(_unverified(pid, str(exc)))
                continue
            if found is None or not self.authentic(pid, *found):
                out.append(_unverified(pid, _MAC_REFUSAL))
                continue
            meta = found[1]
            out.append(
                {
                    "todo_id": pid,
                    "ok": True,
                    "status": meta.get("status"),
                    "verified_level": meta.get("verified_level"),
                    "reason": None,
                }
            )
        return out

    def load(self, todo_id: str) -> tuple[str, dict[str, Any]] | None:
        check_id(todo_id)
        rs, js = self.dir / f"{todo_id}.rs", self.dir / f"{todo_id}.json"
        if rs.is_file() != js.is_file():
            raise UsageError(
                f"stored patch {todo_id} is incomplete: {rs.name} and {js.name} must both exist"
            )
        if not rs.is_file():
            return None
        try:
            return rs.read_text(encoding="utf-8").strip(), json.loads(
                js.read_text(encoding="utf-8")
            )
        except (OSError, ValueError) as exc:
            raise UsageError(
                f"stored patch {todo_id} is unreadable or corrupt ({exc}); fix or delete {rs} and {js}"
            ) from exc

    def ids(self) -> list[str]:
        return sorted(p.stem for p in self.dir.glob("*.json")) if self.dir.is_dir() else []


_MAC_REFUSAL = (
    "the stored patch has no valid MAC (edited by hand, copied from another machine, or written "
    "by a version without MACs): re-run `apply`"
)


def _unverified(todo_id: str, reason: str) -> dict[str, Any]:
    return {
        "todo_id": todo_id,
        "ok": False,
        "status": None,
        "verified_level": None,
        "reason": reason,
    }


def verify_all(root: str | Path = ".") -> list[dict[str, Any]]:
    """`PatchStore(root).verify_all()`: the MAC check of every stored patch below `root`."""
    return PatchStore(root).verify_all()


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _read_index(path: Path) -> dict[str, str]:
    """The TODO index; a missing file is empty, a corrupt one is an error (never silently reset)."""
    if not path.exists():
        return {}
    try:
        todos = json.loads(path.read_text(encoding="utf-8"))["todos"]
        if not isinstance(todos, dict):
            raise TypeError("`todos` is not an object")
        return todos
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise UsageError(
            f"the TODO index {path} is unreadable or corrupt ({exc}); delete it and re-run translate"
        ) from exc


def update_index(root: Path, entries: list[dict[str, Any]]) -> None:
    """Remember which Python file each TODO id lives in, so `apply ID` needs no path."""
    path = root / STATE_DIR / "cache" / "index.json"
    known = _read_index(path)
    for e in entries:
        known.update({t["id"]: e["file"] for t in e["todos"]})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"todos": dict(sorted(known.items()))}, indent=1) + "\n", encoding="utf-8"
    )


def index_lookup(root: Path, todo_id: str) -> str | None:
    return _read_index(root / STATE_DIR / "cache" / "index.json").get(todo_id)


# --- splicing a patch into generated Rust -------------------------------------------------------


class SpliceError(Exception):
    pass


@dataclass
class Span:
    start: int
    end: int
    kind: (
        str  # "marker": inside /*python2rust:ID{*/ ... /*}python2rust:ID*/ | "macro": a todo!(...)
    )


def _macro_end(text: str, open_paren: int) -> int:
    depth, i = 0, open_paren
    while i < len(text):
        c = text[i]
        if c == '"':
            i += 1
            while i < len(text) and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise SpliceError("unbalanced todo!(...) in the generated Rust")


_TAIL_SEMICOLON = re.compile(r"\s*;(?=\s*\})")
_ONLY_SEMICOLON = re.compile(r"\s*;\s*")
_UNREACHABLE = re.compile(r"\bunreachable\s*!\s*\([^()]*\)\s*;?")
# The message of the filler the core appends after a function whose `return` became a todo!().
_FILLER_MESSAGE = "the body ended without a return"
_TODO_CALL = re.compile(r"\btodo\s*!\s*\(")
_ANY_ID = re.compile(r"python2rust[ :]*(?:fn-)?[0-9A-Za-z]{6,}")


def find_span(rust: str, todo: dict[str, Any]) -> Span | None:
    """Locate the todo to replace.

    The id is the anchor: the marker pair carrying it, else the todo!(...) call whose message holds
    the core's marker `python2rust <ID> PY2RS0xx: ...` (the id is matched whole, so `t1` never
    matches `t1-2`; item-level TODOs are real `todo!()` calls inside a stub fn, so they splice too).
    Only real code is searched (comments and string literals are blanked first), so a `todo!(` that
    sits inside a comment or a string can never be spliced. The recorded `rust_line` is a hint
    used only when no todo!() carries any id at all; it never overrides an id that points elsewhere.
    """
    tid = re.escape(todo["id"])
    marker = re.compile(rf"python2rust[ :]+{tid}(?![\w-])")
    if m := re.search(
        rf"/\*\s*python2rust:{tid}\{{\s*\*/(.*?)/\*\s*\}}python2rust:{tid}\s*\*/", rust, re.S
    ):
        return Span(m.start(1), m.end(1), "marker")
    code = strip_noise(rust)  # same length as `rust`; comments and strings are spaces
    calls = []
    for m in _TODO_CALL.finditer(code):
        end = _macro_end(rust, m.end() - 1)
        calls.append((m.start(), end))
        if marker.search(rust[m.start() : end]):
            return Span(m.start(), end, "macro")
    line = todo.get("rust_line") or 0
    for start, end in calls:  # hint: the todo!() on the recorded line, if it names no other id
        if rust.count("\n", 0, start) + 1 == line and not _ANY_ID.search(rust[start:end]):
            return Span(start, end, "macro")
    return None


def _core_filler(rust: str, code: str, span: Span) -> tuple[int, int] | None:
    """The core's `unreachable!(..)` filler of the function holding `span`, if fixing `span` makes it
    obsolete (no other todo!() is left in that function).

    A todo!() diverges, so the core can end such a function with a filler. Left in place after the fix
    it would compile and panic at run time; removed, rustc checks that every path returns a value.
    """
    for m in _UNREACHABLE.finditer(code, span.end):
        if _FILLER_MESSAGE not in rust[m.start() : m.end()]:
            continue
        if re.search(r"\bfn\s", code[span.end : m.start()]):
            return None  # that filler belongs to a later function
        start = max((f.start() for f in re.finditer(r"\bfn\s", code[: span.start])), default=0)
        others = code[start : span.start] + code[span.end : m.start()]
        return None if _TODO_CALL.search(others) else (m.start(), m.end())
    return None


def replace_range(
    rust: str,
    source_map: list[dict[str, Any]] | None,
    todos: list[dict[str, Any]],
    start: int,
    end: int,
    new: str,
) -> tuple[str, list[dict[str, Any]] | None, list[dict[str, Any]]]:
    """Replace rust[start:end] with `new`, moving source-map entries and todo lines that follow."""
    first = rust.count("\n", 0, start) + 1
    last = rust.count("\n", 0, end) + 1
    delta = new.count("\n") - (last - first)
    out = rust[:start] + new + rust[end:]
    new_map = None
    if source_map is not None:
        covering = map_line(sorted(source_map, key=lambda e: e["rust_line"]), first)
        new_map = [e for e in source_map if e["rust_line"] < first]
        if covering:
            new_map.append({**covering, "rust_line": first})
        new_map += [
            {**e, "rust_line": e["rust_line"] + delta} for e in source_map if e["rust_line"] > last
        ]
    new_todos = [
        {**t, "rust_line": t["rust_line"] + delta} if t["rust_line"] > last else t for t in todos
    ]
    return out, new_map, new_todos


def splice(
    rust: str,
    source_map: list[dict[str, Any]] | None,
    todos: list[dict[str, Any]],
    todo: dict[str, Any],
    patch: str,
) -> tuple[str, list[dict[str, Any]] | None, list[dict[str, Any]]]:
    """Replace the todo's span with `patch`; returns new (rust, source_map, todos) with lines shifted."""
    span = find_span(rust, todo)
    if span is None:
        raise SpliceError(
            f"cannot find a todo!() carrying id {todo['id']} in the generated Rust (comments and "
            "strings are not searched); re-run translate so ids and output agree"
        )
    tid, body = todo["id"], patch.strip()
    if span.kind == "macro":
        code = strip_noise(rust)
        filler = _core_filler(rust, code, span)
        if filler and _ONLY_SEMICOLON.fullmatch(code, span.end, filler[0]):
            span = Span(span.start, filler[1], span.kind)  # tail statement: `;` and filler go
        else:
            if filler:  # not the tail, but it was the last todo: rustc must now check every path
                rust, source_map, todos = replace_range(rust, source_map, todos, *filler, "")
                code = strip_noise(rust)
            # A statement TODO is emitted as `todo!(..);`. As the last statement of its block, that
            # `;` would throw the patch's value away, so it is replaced together with the macro.
            if tail := _TAIL_SEMICOLON.match(code, span.end):
                span = Span(span.start, tail.end(), span.kind)
    if span.kind == "marker":
        new = f"\n{body}\n"
    else:
        new = f"/*python2rust:{tid}{{*/{{\n{body}\n}}/*}}python2rust:{tid}*/"
    return replace_range(rust, source_map, todos, span.start, span.end, new)


# --- function-body patches (written by `port`) ---------------------------------------------------


def unhealed_not_clean(entry: dict[str, Any], python: str) -> list[str]:
    """The items the core counts not clean, minus those with a TODO of their own (reported as `todo`)
    and those an accepted patch has since replaced.

    The core cannot see patches: after a stored fix replaces a TODO, its item is still listed.
    An item is healed when a patched TODO sits in it (found through the source map) or a
    function-body patch was applied to the Python function of that name.
    """
    from python2rust.verify.check import map_line

    healed: set[str] = set()
    smap = sorted(entry.get("source_map") or [], key=lambda e: e["rust_line"])
    for t in entry["todos"]:
        # a patched TODO healed its item; an open one is already reported as a `todo` finding
        if smap and (hit := map_line(smap, t["rust_line"])):
            healed.add(str(hit.get("item") or ""))
    names = {**py_function_ids(python), **py_function_ids(python, entry.get("file"))}
    for p in entry.get("patches", ()):
        if p["status"] == "applied" and p["todo_id"] in names:
            healed.add(names[p["todo_id"]]["name"].split(".")[-1])
    return [i for i in entry.get("not_clean", ()) if i not in healed]


def py_function_ids(python: str | None, file: str | None = None) -> dict[str, dict[str, Any]]:
    """Hash the file and normalised function source. Omit file to read legacy patch IDs."""
    if not python:
        return {}
    try:
        tree = ast.parse(python)
    except SyntaxError:
        return {}
    out: dict[str, dict[str, Any]] = {}

    def add(node: ast.FunctionDef | ast.AsyncFunctionDef, prefix: str) -> None:
        name = prefix + node.name
        source = f"{name}\n{ast.unparse(node)}"
        digest = sha(source if file is None else f"{file}\n{source}")[:10]
        start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
        out[f"fn-{digest}"] = {
            "name": name,
            "start": start,
            "end": node.end_lineno or node.lineno,
            "snippet": "\n".join(python.splitlines()[start - 1 : node.end_lineno]),
        }

    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            add(node, "")
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, ast.FunctionDef | ast.AsyncFunctionDef):
                    add(sub, f"{node.name}.")
    return out


def function_span(
    rust: str, source_map: list[dict[str, Any]] | None, py_start: int, py_end: int
) -> tuple[int, int, int] | None:
    """(fn_start, body_start, body_end) char offsets of the Rust function made from Python lines.

    body_start/body_end delimit the text between the function's outer braces. None when no source
    map entry points into the Python function or no braces can be found.
    """
    if not source_map:
        return None
    lines = [e["rust_line"] for e in source_map if py_start <= e["py_line"] <= py_end]
    if not lines:
        return None
    offsets = [0]
    for ln in rust.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(ln))
    first = min(lines)
    if first > len(offsets) - 1:
        return None
    start = offsets[first - 1]
    clean = strip_noise(rust)
    depth, i, open_at = 0, start, -1
    while i < len(clean):
        c = clean[i]
        if c == "{":
            if depth == 0:
                open_at = i
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0 and open_at >= 0:
                return start, open_at + 1, i
            if depth < 0:
                return None
        elif c == ";" and depth == 0 and open_at < 0:
            return None  # a declaration without a body
        i += 1
    return None


def replace_function_body(
    rust: str,
    source_map: list[dict[str, Any]] | None,
    todos: list[dict[str, Any]],
    py_start: int,
    py_end: int,
    body: str,
) -> tuple[str, list[dict[str, Any]] | None, list[dict[str, Any]]]:
    span = function_span(rust, source_map, py_start, py_end)
    if span is None:
        raise SpliceError(f"cannot locate the Rust function for Python lines {py_start}-{py_end}")
    _, b0, b1 = span
    return replace_range(rust, source_map, todos, b0, b1, f"\n{body.strip()}\n")


def _stored_refusal(
    patch: str, meta: dict[str, Any], allow: Sequence[str]
) -> dict[str, Any] | None:
    """Why a stored patch must not be spliced (report fields), or None when it may be."""
    if meta.get("patch_sha256") != sha(patch):
        return {
            "status": "tampered",
            "detail": "the stored patch no longer matches the hash recorded when it was saved "
            "(or has none): re-run `apply`",
        }
    if violations := gate(patch, allow):
        v = violations[0]
        return {
            "status": "rejected-by-gate",
            "detail": f"{v['token']} at patch line {v['line']}: {v['message']}",
        }
    return None


def apply_overlay(
    rust: str,
    source_map: list[dict[str, Any]] | None,
    todos: list[dict[str, Any]],
    store: PatchStore,
    file: str,
    skip: frozenset[str] = frozenset(),
    python: str | None = None,
    allow: Sequence[str] | None = None,
) -> tuple[str, list[dict[str, Any]] | None, list[dict[str, Any]], list[dict[str, Any]]]:
    """Re-apply stored accepted patches whose TODO still exists; returns (rust, map, todos, report).

    `skip` names TODO ids to leave unpatched (`apply` re-fixes one TODO from the raw output).

    The store is not trusted: its files are plain text anyone can edit. Every patch about to be
    spliced must still match the hash recorded when it was saved (else status `tampered`), match its
    Python snippet (else `stale`) and pass the anti-cheat gate under `allow` (default: the store's
    allow-list; else `rejected-by-gate`). Such a patch is reported with the reason, never applied.
    """
    gate_allow = store.allow if allow is None else list(allow)
    report: list[dict[str, Any]] = []
    present = {t["id"] for t in todos}
    for todo in list(todos):
        if todo["id"] in skip:
            continue
        found = store.load(todo["id"])
        if found is None:
            continue
        patch, meta = found
        if not store.authentic(todo["id"], patch, meta):  # before anything in `meta` is believed
            report.append({"todo_id": todo["id"], "status": "tampered", "detail": _MAC_REFUSAL})
            continue
        if meta.get("python_snippet_sha256") != sha(todo["python_snippet"]):
            report.append(
                {"todo_id": todo["id"], "status": "stale", "detail": "python snippet changed"}
            )
            continue
        if meta.get("status") != "accepted":
            report.append(
                {"todo_id": todo["id"], "status": "not-applied-unverified", "detail": None}
            )
            continue
        if refused := _stored_refusal(patch, meta, gate_allow):
            report.append({"todo_id": todo["id"], **refused})
            continue
        try:
            rust, source_map, todos = splice(rust, source_map, todos, todo, patch)
        except SpliceError as exc:
            report.append({"todo_id": todo["id"], "status": "failed", "detail": str(exc)})
            continue
        todos = [{**t, "state": "patched"} if t["id"] == todo["id"] else t for t in todos]
        report.append({"todo_id": todo["id"], "status": "applied", "detail": None})
    fn_ids = {**py_function_ids(python), **py_function_ids(python, file)}
    for pid in store.ids():
        found = store.load(pid)
        if not found or found[1].get("file") != file or pid in skip:
            continue
        patch, meta = found
        if meta.get("kind") != "function-body" and pid in present:
            continue  # a TODO patch: reported above
        if not store.authentic(pid, patch, meta):
            report.append({"todo_id": pid, "status": "tampered", "detail": _MAC_REFUSAL})
            continue
        if meta.get("kind") == "function-body":
            info = fn_ids.get(pid)
            if info is None:
                report.append(
                    {"todo_id": pid, "status": "orphaned", "detail": "function changed or removed"}
                )
            elif meta.get("status") != "accepted":
                report.append({"todo_id": pid, "status": "not-applied-unverified", "detail": None})
            elif meta.get("python_snippet_sha256") not in (None, sha(info["snippet"])):
                report.append(
                    {"todo_id": pid, "status": "stale", "detail": "python snippet changed"}
                )
            elif refused := _stored_refusal(patch, meta, gate_allow):
                report.append({"todo_id": pid, **refused})
            else:
                try:
                    rust, source_map, todos = replace_function_body(
                        rust, source_map, todos, info["start"], info["end"], patch
                    )
                    todos = [
                        {**t, "state": "patched"}
                        if info["start"] <= t["line"] <= info["end"]
                        else t
                        for t in todos
                    ]
                    report.append({"todo_id": pid, "status": "applied", "detail": "function body"})
                except SpliceError as exc:
                    report.append({"todo_id": pid, "status": "failed", "detail": str(exc)})
        elif pid not in present:
            report.append({"todo_id": pid, "status": "orphaned", "detail": "TODO no longer exists"})
    return rust, source_map, todos, sorted(report, key=lambda r: r["todo_id"])
