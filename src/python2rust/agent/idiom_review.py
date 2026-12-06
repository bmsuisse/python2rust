"""Static Rust idiom & FastAPI/Axum backend reviewer (`python2rust review`).

Combines BeautifulRust's prioritized review rules (correctness/soundness, reachable panics,
lock-across-await hazards, error design, API hygiene) with hard-won FastAPI-to-Axum migration
checks (extractor ordering so 401/403 runs before 422, utoipa `routes!()` multi-path startup
panics, large `Result<_, Response>`, blocking I/O in `async fn`).

Uses `rustlex` so comments and string literals never trigger false positives, and skips
`#[cfg(test)]` test modules for production-only rules.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from python2rust.agent import rustlex
from python2rust.verify.lints import PROFILES

SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}

# Axum extractors that parse untrusted request input (returning 400/422 on bad input).
_INPUT_EXTRACTORS = ("Json", "Query", "Form", "Multipart", "Bytes", "Path", "RawQuery")
# Common auth/caller extractors that must run BEFORE body/query extractors.
_AUTH_EXTRACTORS = (
    "Caller",
    "VerifiedCaller",
    "Auth",
    "AuthUser",
    "CurrentUser",
    "Claims",
    "Admin",
    "AdminCaller",
    "Session",
    "Principal",
    "Bearer",
)
_LOCK_METHODS = frozenset({"lock", "read", "write", "try_lock", "try_read", "try_write"})
_BLOCKING_CALLS = (
    ("std::fs::", "std::fs blocks a Tokio worker thread"),
    ("std::thread::sleep", "std::thread::sleep blocks a Tokio worker thread"),
    ("reqwest::blocking", "reqwest::blocking blocks a Tokio worker thread"),
)
_TEST_MOD = re.compile(
    r"#\[cfg\((?:all\()?test\b[^\]]*\)\]\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+\w+\s*\{"
)
_UTOIPA_PATH = re.compile(
    r'#\[utoipa::path\([^)]*?\bpath\s*=\s*"([^"]+)"[^)]*\)\]\s*'
    r"(?:#\[[^\]]*\]\s*)*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+(\w+)",
    re.S,
)
_ROUTES_MACRO = re.compile(r"\broutes!\s*\(([^)]+)\)")
_FN_START = re.compile(
    r"(?P<vis>pub(?:\([^)]*\))?\s+)?(?P<async>async\s+)?fn\s+(?P<name>\w+)\s*(?:<[^>]*>\s*)?\(",
    re.S,
)


@dataclass(frozen=True)
class Finding:
    rule: str
    severity: str  # critical | high | medium | low
    file: str
    line: int
    message: str
    fix: str
    snippet: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "rule": self.rule,
            "severity": self.severity,
            "file": self.file,
            "line": self.line,
            "message": self.message,
            "fix": self.fix,
            "snippet": self.snippet,
        }


def _line_of(source: str, pos: int) -> int:
    return source.count("\n", 0, pos) + 1


def _snippet_at(lines: list[str], line: int) -> str:
    if 1 <= line <= len(lines):
        return lines[line - 1].strip()[:140]
    return ""


def _prod_prefix(source: str) -> str:
    """Everything before the first `#[cfg(test)] mod ... {` block."""
    m = _TEST_MOD.search(source)
    return source[: m.start()] if m else source


def _mask_non_code(source: str) -> tuple[str, list[rustlex.Token]]:
    """Replace strings, chars, and comments with spaces (preserving newlines and byte offsets)."""
    toks = rustlex.lex(source, strict=False)
    buf = list(source)
    for t in toks:
        if t.kind in ("string", "char", "comment"):
            for i in range(t.start, t.end):
                if buf[i] != "\n":
                    buf[i] = " "
    return "".join(buf), toks


def _matching_brace(masked: str, open_pos: int) -> int:
    depth = 0
    for i in range(open_pos, len(masked)):
        ch = masked[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
    return len(masked) - 1


def _split_top_level(text: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    start = 0
    for i, ch in enumerate(text):
        if ch in "(<[{":
            depth += 1
        elif ch in ")>]}":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            part = text[start:i].strip()
            if part:
                parts.append(part)
            start = i + 1
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _extractor_kind(param: str) -> str | None:
    """Classify an Axum handler parameter as 'auth', 'input', or None."""
    if ":" not in param:
        return None
    _, ty = param.split(":", 1)
    # Match outer type identifier or generic inner (e.g. `Extension<Caller>`, `Option<Json<T>>`).
    idents = re.findall(r"\b[A-Z][A-Za-z0-9_]*\b", ty)
    if any(
        name in _AUTH_EXTRACTORS or name.endswith(("Caller", "Auth", "Claims")) for name in idents
    ):
        return "auth"
    if any(name in _INPUT_EXTRACTORS for name in idents):
        return "input"
    return None


def _check_utoipa_routes(prod: str, file: str, lines: list[str], out: list[Finding]) -> None:
    """Detect `routes!(a, b)` combining handlers with different `#[utoipa::path(path = ...)]`."""
    paths_by_fn = {m.group(2): m.group(1) for m in _UTOIPA_PATH.finditer(prod)}
    if len(paths_by_fn) < 2:
        return
    for m in _ROUTES_MACRO.finditer(prod):
        handlers = [h.strip().rsplit("::", 1)[-1] for h in m.group(1).split(",") if h.strip()]
        seen: dict[str, str] = {}
        for h in handlers:
            if h in paths_by_fn:
                seen[h] = paths_by_fn[h]
        distinct = sorted(set(seen.values()))
        if len(distinct) > 1:
            line = _line_of(prod, m.start())
            out.append(
                Finding(
                    rule="AXUM-ROUTES-MULTI-PATH",
                    severity="critical",
                    file=file,
                    line=line,
                    message=(
                        f"`routes!(...)` combines handlers with distinct paths ({', '.join(distinct)}); "
                        "utoipa-axum compiles this but panics at Axum router startup"
                    ),
                    fix="Register each distinct path in its own `.routes(routes!(...))` call; only share one `routes!()` for different HTTP methods on the same path.",
                    snippet=_snippet_at(lines, line),
                )
            )


def _spawn_blocking_spans(body: str) -> list[tuple[int, int]]:
    """Character ranges of `spawn_blocking(...)` calls in a comment/string-blanked body."""
    spans: list[tuple[int, int]] = []
    for m in re.finditer(r"\bspawn_blocking\s*\(", body):
        end = _matching_delim(body, m.end() - 1, "(", ")")
        spans.append((m.start(), end + 1 if end >= 0 else len(body)))
    return spans


def _matching_delim(text: str, open_pos: int, opener: str, closer: str) -> int:
    depth = 0
    for i in range(open_pos, len(text)):
        ch = text[i]
        if ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                return i
    return -1


def _iter_functions(masked: str):
    """Yield `(vis, is_async, name, params_raw, ret, fn_start, body_start, body_end)`."""
    for m in _FN_START.finditer(masked):
        lparen = m.end() - 1
        rparen = _matching_delim(masked, lparen, "(", ")")
        if rparen < 0:
            continue
        params_raw = masked[lparen + 1 : rparen]
        tail = masked[rparen + 1 :]
        brace_m = re.search(r"[;{]", tail)
        if brace_m is None or brace_m.group(0) != "{":
            continue
        between = tail[: brace_m.start()]
        ret = ""
        if "->" in between:
            after_arrow = between.split("->", 1)[1]
            ret = re.split(r"\bwhere\b", after_arrow, maxsplit=1)[0].strip()
        body_start = rparen + 1 + brace_m.start()
        body_end = _matching_brace(masked, body_start)
        yield (
            (m.group("vis") or "").strip(),
            bool(m.group("async")),
            m.group("name"),
            params_raw,
            ret,
            m.start(),
            body_start,
            body_end,
        )


def _check_functions(
    prod: str, masked: str, file: str, lines: list[str], profile: str, out: list[Finding]
) -> None:
    for vis, is_async, name, params_raw, ret, fn_start, body_start, body_end in _iter_functions(
        masked
    ):
        is_pub = vis == "pub"
        line = _line_of(prod, fn_start)
        body = masked[body_start : body_end + 1]

        params = _split_top_level(params_raw)

        # 1. AXUM-EXTRACTOR-ORDER: input extractor before auth extractor leaks 422 before 401/403.
        if is_async:
            first_input: str | None = None
            for p in params:
                kind = _extractor_kind(p)
                if kind == "input" and first_input is None:
                    first_input = p.split(":", 1)[1].strip()
                elif kind == "auth" and first_input is not None:
                    auth_ty = p.split(":", 1)[1].strip()
                    out.append(
                        Finding(
                            rule="AXUM-EXTRACTOR-ORDER",
                            severity="critical",
                            file=file,
                            line=line,
                            message=(
                                f"handler `{name}` parses `{first_input}` before auth extractor `{auth_ty}`; "
                                "unauthenticated callers with malformed input receive 422 instead of 401/403"
                            ),
                            fix="Place authentication/caller extractors (or a route-group auth middleware layer) before Query/Path/Json/Multipart extractors.",
                            snippet=_snippet_at(lines, line),
                        )
                    )
                    break

        # 2. AXUM-LARGE-ERR: Result<_, Response> bloats futures (clippy::result_large_err).
        if re.search(r"\bResult\s*<[^,]+,\s*(?:axum::response::)?Response\s*>", ret):
            out.append(
                Finding(
                    rule="AXUM-LARGE-ERR",
                    severity="medium",
                    file=file,
                    line=line,
                    message=f"`{name}` returns `Result<_, Response>` (large error type on the stack)",
                    fix="Return `Result<_, ApiError>` (preferred) or `Result<_, Box<Response>>`.",
                    snippet=_snippet_at(lines, line),
                )
            )

        # 3. BR-ANYHOW-API: anyhow in pub library API or typed async HTTP handler.
        if ((profile == "library" and is_pub) or is_async) and re.search(
            r"\banyhow::(?:Error|Result)\b", ret
        ):
            out.append(
                Finding(
                    rule="BR-ANYHOW-API",
                    severity="medium",
                    file=file,
                    line=line,
                    message=f"`{name}` exposes `anyhow` in its signature instead of a typed error",
                    fix="Use a `thiserror` error enum (mapped to `ApiError` for HTTP routes) so failure modes and status codes stay explicit.",
                    snippet=_snippet_at(lines, line),
                )
            )

        # 4. BR-SHARED-LEAK: Rc / RefCell / rt::Shared in pub signatures.
        if is_pub and re.search(r"\b(?:rt::Shared|Rc|RefCell)\s*<", params_raw + " " + ret):
            out.append(
                Finding(
                    rule="BR-SHARED-LEAK",
                    severity="medium",
                    file=file,
                    line=line,
                    message=f"public function `{name}` exposes `rt::Shared` / `Rc` / `RefCell` in its signature",
                    fix="Accept borrowed slices/references (`&str`, `&[T]`, `&T`) or owned domain types on public boundaries; keep shared handles internal.",
                    snippet=_snippet_at(lines, line),
                )
            )

        # 5. BR-BOOL-PARAM: raw bool flag on a public function (skip explicit predicate params like `ok: bool`).
        if is_pub and any(
            re.search(r":\s*bool\b", p)
            and p.split(":", 1)[0].strip().lstrip("mut ") not in ("ok", "cond", "condition")
            for p in params
        ):
            out.append(
                Finding(
                    rule="BR-BOOL-PARAM",
                    severity="low",
                    file=file,
                    line=line,
                    message=f"public function `{name}` takes a raw `bool` parameter (opaque at call sites)",
                    fix="Replace the `bool` parameter with a two-variant enum or two clearly named methods.",
                    snippet=_snippet_at(lines, line),
                )
            )

        # 6. AXUM-BLOCKING-IN-ASYNC: blocking fs/sleep/HTTP calls in async fn outside spawn_blocking.
        if is_async:
            sb_spans = _spawn_blocking_spans(body)
            for needle, desc in _BLOCKING_CALLS:
                for hit in re.finditer(re.escape(needle), body):
                    if any(lo <= hit.start() < hi for lo, hi in sb_spans):
                        continue
                    hline = _line_of(prod, body_start + hit.start())
                    out.append(
                        Finding(
                            rule="AXUM-BLOCKING-IN-ASYNC",
                            severity="high",
                            file=file,
                            line=hline,
                            message=f"inside async `{name}`: {desc}",
                            fix="Use `tokio::fs` / `tokio::time::sleep` / async `reqwest`, or offload CPU/blocking work via `tokio::task::spawn_blocking` (moving any semaphore permit inside the closure).",
                            snippet=_snippet_at(lines, hline),
                        )
                    )

        # 7. BR-LOCK-AWAIT: sync lock guard bound to a local and held across `.await`.
        if is_async and ".await" in body:
            for lock_m in re.finditer(
                r"\blet\s+(?:mut\s+)?(\w+)\s*=\s*[^;\n]*?\.(lock|read|write|try_lock|try_read|try_write)\s*\(\s*\)",
                body,
            ):
                var, method = lock_m.group(1), lock_m.group(2)
                if method not in _LOCK_METHODS:
                    continue
                after_lock = body[lock_m.end() :]
                # Skip async locks (`.lock().await`).
                if re.match(r"\s*\.await\b", after_lock):
                    continue
                # Find the end of the enclosing block around this `let`.
                depth = 0
                scope_end = len(after_lock)
                for idx, ch in enumerate(after_lock):
                    if ch == "{":
                        depth += 1
                    elif ch == "}":
                        if depth == 0:
                            scope_end = idx
                            break
                        depth -= 1
                scope_tail = after_lock[:scope_end]
                drop_m = re.search(rf"\bdrop\s*\(\s*{re.escape(var)}\s*\)", scope_tail)
                live_tail = scope_tail[: drop_m.start()] if drop_m else scope_tail
                if ".await" in live_tail:
                    hline = _line_of(prod, body_start + lock_m.start())
                    out.append(
                        Finding(
                            rule="BR-LOCK-AWAIT",
                            severity="critical",
                            file=file,
                            line=hline,
                            message=(
                                f"inside async `{name}`: sync guard `{var}` from `.{method}()` "
                                "appears to be held across `.await`"
                            ),
                            fix="Drop the guard before `.await` (wrap the lock in a short `{ ... }` block) so Tokio workers cannot deadlock and the future stays `Send`.",
                            snippet=_snippet_at(lines, hline),
                        )
                    )


def _check_file_wide(
    prod: str,
    masked: str,
    toks: list[rustlex.Token],
    file: str,
    lines: list[str],
    profile: str,
    out: list[Finding],
) -> None:
    is_generated = prod.lstrip().startswith("// Generated by python2rust")

    # BR-DENY-WARNINGS: `#![deny(warnings)]` breaks builds on toolchain upgrades.
    for m in re.finditer(r"#!\s*\[\s*deny\s*\(\s*warnings\s*\)\s*\]", masked):
        line = _line_of(prod, m.start())
        out.append(
            Finding(
                rule="BR-DENY-WARNINGS",
                severity="high",
                file=file,
                line=line,
                message="`#![deny(warnings)]` in source breaks builds whenever rustc/clippy adds new lints",
                fix="Remove `#![deny(warnings)]` and enforce warnings-as-errors in CI with `cargo clippy --all-targets -- -D warnings`.",
                snippet=_snippet_at(lines, line),
            )
        )

    # BR-UNSAFE: unsafe in application profile, or unsafe without `// SAFETY:` comment.
    comments = [t for t in toks if t.kind == "comment"]
    for m in re.finditer(r"\bunsafe\b", masked):
        line = _line_of(prod, m.start())
        if profile == "application":
            out.append(
                Finding(
                    rule="BR-UNSAFE",
                    severity="critical",
                    file=file,
                    line=line,
                    message='`unsafe` used in an `application` profile crate (policy: `unsafe_code = "forbid"`)',
                    fix="Replace with safe Rust; if FFI is unavoidable, isolate it in a tiny audited leaf crate.",
                    snippet=_snippet_at(lines, line),
                )
            )
        else:
            prev_safety = any(
                "SAFETY:" in c.text and 0 <= line - _line_of(prod, c.start) <= 3 for c in comments
            )
            if not prev_safety:
                out.append(
                    Finding(
                        rule="BR-UNSAFE",
                        severity="critical",
                        file=file,
                        line=line,
                        message="`unsafe` without an adjacent `// SAFETY:` comment explaining the invariant",
                        fix="Eliminate `unsafe` if possible, or add a `// SAFETY:` comment documenting why the preconditions hold.",
                        snippet=_snippet_at(lines, line),
                    )
                )

    # BR-PANIC: `.unwrap()`, `panic!(`, `todo!(`, `unimplemented!(` in non-test production code.
    for m in re.finditer(r"\.unwrap\s*\(\s*\)|\b(?:panic|todo|unimplemented)!\s*\(", masked):
        line = _line_of(prod, m.start())
        token = m.group(0).split("(")[0].strip()
        out.append(
            Finding(
                rule="BR-PANIC",
                severity="high",
                file=file,
                line=line,
                message=f"reachable panic `{token}(...)` in production code",
                fix='Return a typed `Result` with `?` instead of panicking; use `expect("invariant")` only for provably unreachable failures.',
                snippet=_snippet_at(lines, line),
            )
        )

    # BR-ALLOW: bare `#[allow(...)]` (skip the single generated header on untouched generated files).
    for m in re.finditer(r"#!?\s*\[\s*allow\s*\([^)]*\)\s*\]", masked):
        line = _line_of(prod, m.start())
        if is_generated and line <= 3 and m.group(0).startswith("#!"):
            continue
        out.append(
            Finding(
                rule="BR-ALLOW",
                severity="medium",
                file=file,
                line=line,
                message="bare `#[allow(...)]` suppresses lints permanently without a reason",
                fix='Fix the underlying lint, or use `#[expect(lint, reason = "...")]` on the narrowest item so stale suppressions warn automatically.',
                snippet=_snippet_at(lines, line),
            )
        )

    # BR-REGEX-IN-LOOP: `Regex::new(` inside a `for`/`while`/`loop` body.
    for loop_m in re.finditer(r"\b(?:for|while|loop)\b[^{;]*\{", masked):
        body_start = loop_m.end() - 1
        body_end = _matching_brace(masked, body_start)
        loop_body = masked[body_start : body_end + 1]
        for re_m in re.finditer(r"\bRegex::new\s*\(", loop_body):
            line = _line_of(prod, body_start + re_m.start())
            out.append(
                Finding(
                    rule="BR-REGEX-IN-LOOP",
                    severity="medium",
                    file=file,
                    line=line,
                    message="`Regex::new(...)` compiled inside a loop",
                    fix='Hoist the regex into `static RE: LazyLock<Regex> = LazyLock::new(|| Regex::new(...).expect("valid regex"));`.',
                    snippet=_snippet_at(lines, line),
                )
            )


def review_source(
    source: str,
    file: str = "<string>.rs",
    *,
    profile: str = "application",
) -> list[Finding]:
    """Run all static BeautifulRust + FastAPI/Axum checks on one Rust file."""
    if profile not in PROFILES:
        raise ValueError(f"unknown lint profile {profile!r}")
    prod = _prod_prefix(source)
    lines = prod.splitlines()
    masked, toks = _mask_non_code(prod)
    findings: list[Finding] = []
    _check_utoipa_routes(prod, file, lines, findings)
    _check_functions(prod, masked, file, lines, profile, findings)
    _check_file_wide(prod, masked, toks, file, lines, profile, findings)
    # Deduplicate by (rule, line) and sort by severity then file/line.
    dedup: dict[tuple[str, int], Finding] = {}
    for f in findings:
        dedup.setdefault((f.rule, f.line), f)
    return sorted(dedup.values(), key=lambda f: (SEVERITY_RANK[f.severity], f.file, f.line, f.rule))


def collect_rust_files(paths: list[str | Path]) -> list[Path]:
    """Expand files and directories into sorted `.rs` paths (excluding `target/` and `.git/`)."""
    out: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_file():
            out.append(p)
        elif p.is_dir():
            for child in sorted(p.rglob("*.rs")):
                parts = set(child.parts)
                if "target" in parts or ".git" in parts or ".python2rust" in parts:
                    continue
                if child.name.endswith(("_tests.rs", "_fixture.rs")) or child.name == "tests.rs":
                    continue
                if "tests" in child.relative_to(p).parts[:-1]:
                    continue
                out.append(child)
    return sorted(set(out))


def review_paths(
    paths: list[str | Path],
    *,
    profile: str = "application",
) -> dict[str, Any]:
    """Review `.rs` files or directories and return a structured report."""
    files = collect_rust_files(paths)
    findings: list[Finding] = []
    for f in files:
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            continue
        findings.extend(review_source(text, str(f), profile=profile))
    findings.sort(key=lambda x: (SEVERITY_RANK[x.severity], x.file, x.line, x.rule))
    by_severity = {s: sum(1 for f in findings if f.severity == s) for s in SEVERITY_RANK}
    by_rule: dict[str, int] = {}
    for f in findings:
        by_rule[f.rule] = by_rule.get(f.rule, 0) + 1
    return {
        "profile": profile,
        "files_scanned": len(files),
        "finding_count": len(findings),
        "by_severity": by_severity,
        "by_rule": dict(sorted(by_rule.items())),
        "findings": [f.as_dict() for f in findings],
    }
