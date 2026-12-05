"""The patch overlay: agent fixes live in `.python2rust/patches/`, keyed by stable TODO id.

Generated Rust is never edited by hand. An agent submits the replacement for one `todo!()`
(`python2rust apply`); it is stored here, and every later `translate` splices it back in after
generation, so re-translating is always safe. A patch is stored as accepted only if it passes the
anti-cheat gate and the verification ladder; the gate rejects the usual ways of "fixing" a TODO
without solving it (`todo!`, `unwrap(`, `#[allow`, ...).
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from python2rust import __version__
from python2rust.errors import UsageError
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
}

_RAW_BUILD = re.compile(r"\bbuild\.rs\b|\bcargo:(?:rustc|rerun|warning|include)")
_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d[\w.]*|::|\.\.=?|=>|->|[^\sA-Za-z0-9_]")

# The subset that must hold even for whole modules written by a model (not only for fixes): code
# that is merely compiled must not read the host's files or run host code.
HOST_ACCESS = ("include!", "env!", "#[path", "build.rs", "asm!")


def host_access_violations(code: str) -> list[dict[str, Any]]:
    """Violations of the host-access rules in `code` (comments and string literals are ignored)."""
    return gate(code, allow=[t for t in GATE_RULES if t not in HOST_ACCESS])


def _scan_tokens(toks: list[tuple[str, int]]) -> list[tuple[str, int]]:
    """Token-sequence rules on comment/string-free code, so spacing and line breaks cannot hide a call."""
    hits: list[tuple[str, int]] = []
    n = len(toks)

    def t(i: int) -> str:
        return toks[i][0] if 0 <= i < n else ""

    for i, (x, line) in enumerate(toks):
        prv, nxt = t(i - 1), t(i + 1)
        bang = nxt == "!"
        if x == "todo" and bang:
            hits.append(("todo!", line))
        elif x == "unimplemented" and bang:
            hits.append(("unimplemented!", line))
        elif x in ("unreachable", "unreachable_unchecked") and (bang or nxt == "("):
            hits.append(("unreachable!", line))
        elif x == "unwrap" and prv in (".", "::"):
            hits.append(("unwrap(", line))
        elif x == "expect" and prv in (".", "::"):
            hits.append(("expect(", line))
        elif x == "unwrap_unchecked":
            hits.append(("unwrap_unchecked", line))
        elif (
            (x == "panic" and bang)
            or (x == "panic_any" and nxt == "(")
            or (
                x in ("assert", "debug_assert") and bang and t(i + 2) == "(" and t(i + 3) == "false"
            )
        ):
            hits.append(("panic!", line))
        elif x in ("abort", "exit") and (
            (prv == "::" and t(i - 2) == "process") or (nxt == "(" and prv not in (".", "::"))
        ):
            hits.append(("process::exit", line))
        elif (x == "loop" and nxt == "{" and t(i + 2) == "}") or (
            x == "while" and nxt == "true" and t(i + 2) == "{" and t(i + 3) == "}"
        ):
            hits.append(("loop {}", line))
        elif x == "unsafe":
            hits.append(("unsafe", line))
        elif x.startswith("transmute"):
            hits.append(("transmute", line))
        elif x in ("asm", "global_asm", "naked_asm") and bang:
            hits.append(("asm!", line))
        elif x in ("include", "include_str", "include_bytes") and bang:
            hits.append(("include!", line))
        elif x in ("env", "option_env") and bang:
            hits.append(("env!", line))
        elif x == "Default" and nxt == "::" and t(i + 2) == "default" and prv != "..":
            hits.append(("Default::default()", line))
        elif x == "default" and prv == "::" and nxt == "(" and t(i - 2) != "Default":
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


def sha(text: str) -> str:
    return hashlib.sha256(text.strip().encode()).hexdigest()


# --- anti-cheat gate ----------------------------------------------------------------------------


def strip_noise(code: str) -> str:
    """Blank out comments, string and char literals (keeping newlines) so tokens only match code."""
    out: list[str] = []
    i, n = 0, len(code)

    def blank(s: str) -> str:
        return re.sub(r"[^\n]", " ", s)

    while i < n:
        two = code[i : i + 2]
        if two == "//":
            j = code.find("\n", i)
            j = n if j < 0 else j
            out.append(blank(code[i:j]))
            i = j
        elif two == "/*":
            depth, j = 1, i + 2
            while j < n and depth:
                if code[j : j + 2] == "/*":
                    depth, j = depth + 1, j + 2
                elif code[j : j + 2] == "*/":
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            out.append(blank(code[i:j]))
            i = j
        elif (m := re.compile(r'b?r(#*)"').match(code, i)) is not None:
            end = code.find('"' + m.group(1), m.end())
            j = n if end < 0 else end + 1 + len(m.group(1))
            out.append(blank(code[i:j]))
            i = j
        elif code[i] == '"':
            j = i + 1
            while j < n and code[j] != '"':
                j += 2 if code[j] == "\\" else 1
            out.append(blank(code[i : j + 1]))
            i = j + 1
        elif (m := re.compile(r"'(?:\\.[^']*|[^\\'])'").match(code, i)) is not None:
            out.append(blank(m.group()))
            i = m.end()
        else:
            out.append(code[i])
            i += 1
    return "".join(out)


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
    clean = strip_noise(patch)
    toks = [(m.group(), clean.count("\n", 0, m.start()) + 1) for m in _TOKEN.finditer(clean)]
    hits = _scan_tokens(toks)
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
    idents = {m.group() for m in _TOKEN.finditer(strip_noise(patch))}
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

    def __init__(self, root: str | Path = "."):
        self.root = Path(root)
        self.dir = self.root / STATE_DIR / "patches"

    def exists(self) -> bool:
        return self.dir.is_dir()

    def save(self, todo_id: str, patch: str, meta: dict[str, Any]) -> Path:
        check_id(todo_id)
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / f"{todo_id}.rs"
        path.write_text(patch.strip() + "\n", encoding="utf-8")
        record = {"todo_id": todo_id, "tool_version": __version__, "created": _now(), **meta}
        (self.dir / f"{todo_id}.json").write_text(
            json.dumps(record, indent=2) + "\n", encoding="utf-8"
        )
        return path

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


def py_function_ids(python: str | None) -> dict[str, dict[str, Any]]:
    """Stable id per Python function: a hash of its normalised source (changes when it changes)."""
    import ast

    if not python:
        return {}
    try:
        tree = ast.parse(python)
    except SyntaxError:
        return {}
    out: dict[str, dict[str, Any]] = {}

    def add(node: ast.FunctionDef | ast.AsyncFunctionDef, prefix: str) -> None:
        name = prefix + node.name
        digest = hashlib.sha256(f"{name}\n{ast.unparse(node)}".encode()).hexdigest()[:10]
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


def apply_overlay(
    rust: str,
    source_map: list[dict[str, Any]] | None,
    todos: list[dict[str, Any]],
    store: PatchStore,
    file: str,
    skip: frozenset[str] = frozenset(),
    python: str | None = None,
) -> tuple[str, list[dict[str, Any]] | None, list[dict[str, Any]], list[dict[str, Any]]]:
    """Re-apply stored accepted patches whose TODO still exists; returns (rust, map, todos, report).

    `skip` names TODO ids to leave unpatched (`apply` re-fixes one TODO from the raw output).
    """
    report: list[dict[str, Any]] = []
    present = {t["id"] for t in todos}
    for todo in list(todos):
        if todo["id"] in skip:
            continue
        found = store.load(todo["id"])
        if found is None:
            continue
        patch, meta = found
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
        try:
            rust, source_map, todos = splice(rust, source_map, todos, todo, patch)
        except SpliceError as exc:
            report.append({"todo_id": todo["id"], "status": "failed", "detail": str(exc)})
            continue
        todos = [{**t, "state": "patched"} if t["id"] == todo["id"] else t for t in todos]
        report.append({"todo_id": todo["id"], "status": "applied", "detail": None})
    fn_ids = py_function_ids(python)
    for pid in store.ids():
        found = store.load(pid)
        if not found or found[1].get("file") != file or pid in skip:
            continue
        patch, meta = found
        if meta.get("kind") == "function-body":
            info = fn_ids.get(pid)
            if info is None:
                report.append(
                    {"todo_id": pid, "status": "orphaned", "detail": "function changed or removed"}
                )
            elif meta.get("status") != "accepted":
                report.append({"todo_id": pid, "status": "not-applied-unverified", "detail": None})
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
