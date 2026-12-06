"""Idiomatic Rust lint profiles and lint explanations.

Lint rules and clippy defaults are adapted from BeautifulRust
(https://github.com/morganlinton/BeautifulRust, MIT license), split into an `application` profile
for web services / FastAPI-to-Axum ports (omitting library-only lints and allowing
`elided_lifetimes_in_paths` for `utoipa::path`) and a strict `library` profile.
"""

from __future__ import annotations

import shutil
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any

from python2rust.errors import UsageError

PROFILES = ("application", "library", "none")

# Lints enforced in the `application` profile (zero-noise baseline for services / Axum apps).
APPLICATION_RUST_LINTS: dict[str, Any] = {
    "unsafe_code": "forbid",
    "rust_2018_idioms": {"level": "warn", "priority": -1},
    # `utoipa::path` bodies name lifetime-carrying types (`body = ModelList`) without `<'_>`.
    "elided_lifetimes_in_paths": "allow",
}

APPLICATION_CLIPPY_LINTS: dict[str, Any] = {
    "all": {"level": "warn", "priority": -1},
    "dbg_macro": "warn",
    "todo": "warn",
    "allow_attributes": "warn",
    "allow_attributes_without_reason": "warn",
    "wildcard_imports": "warn",
    "string_add": "warn",
    "rc_buffer": "warn",
    "panic_in_result_fn": "warn",
    "print_stderr": "warn",
}

# Deferred restriction lints tracked by `lint-ratchet` so large ports can promote them one by one
# once their hit count reaches zero (the pre-push gate runs clippy with `-D warnings`).
DEFERRED_APPLICATION_LINTS: tuple[str, ...] = (
    "unwrap_used",
    "expect_used",
    "as_conversions",
    "cast_possible_truncation",
    "cast_sign_loss",
    "clone_on_ref_ptr",
    "redundant_clone",
    "fn_params_excessive_bools",
    "struct_excessive_bools",
    "result_large_err",
    "too_many_arguments",
    "regex_creation_in_loops",
    "await_holding_lock",
)

# Strict BeautifulRust profile for published / shared libraries.
LIBRARY_RUST_LINTS: dict[str, Any] = {
    "unsafe_op_in_unsafe_fn": "warn",
    "missing_debug_implementations": "warn",
    "missing_docs": "warn",
    "unreachable_pub": "warn",
    "rust_2018_idioms": {"level": "warn", "priority": -1},
}

LIBRARY_CLIPPY_LINTS: dict[str, Any] = {
    "all": {"level": "warn", "priority": -1},
    "pedantic": {"level": "warn", "priority": -1},
    "unwrap_used": "warn",
    "expect_used": "allow",
    "panic_in_result_fn": "warn",
    "missing_panics_doc": "warn",
    "missing_errors_doc": "warn",
    "missing_assert_message": "warn",
    "allow_attributes": "warn",
    "allow_attributes_without_reason": "warn",
    "undocumented_unsafe_blocks": "warn",
    "multiple_unsafe_ops_per_block": "warn",
    "fn_params_excessive_bools": "warn",
    "struct_excessive_bools": "warn",
    "clone_on_ref_ptr": "warn",
    "redundant_clone": "warn",
    "rc_buffer": "warn",
    "exhaustive_enums": "warn",
    "string_add": "warn",
    "wildcard_imports": "warn",
    "dbg_macro": "warn",
    "todo": "warn",
    "print_stdout": "warn",
    "print_stderr": "warn",
    "as_conversions": "warn",
    "cast_possible_truncation": "warn",
    "cast_sign_loss": "warn",
    # Noise pedantic lints BeautifulRust explicitly allows:
    "module_name_repetitions": "allow",
    "must_use_candidate": "allow",
    "module_inception": "allow",
    "enum_glob_use": "allow",
}


def _fmt_lint(value: Any) -> str:
    if isinstance(value, str):
        return f'"{value}"'
    parts = [f'{k} = "{v}"' if isinstance(v, str) else f"{k} = {v}" for k, v in value.items()]
    return "{ " + ", ".join(parts) + " }"


def render_cargo_lints(profile: str = "application", *, workspace: bool = False) -> str:
    """Render `[lints.*]` or `[workspace.lints.*]` TOML for the chosen profile."""
    if profile not in PROFILES:
        raise UsageError(f"unknown lint profile {profile!r}; allowed: {', '.join(PROFILES)}")
    if profile == "none":
        return ""
    rust_lints = APPLICATION_RUST_LINTS if profile == "application" else LIBRARY_RUST_LINTS
    clippy_lints = APPLICATION_CLIPPY_LINTS if profile == "application" else LIBRARY_CLIPPY_LINTS
    prefix = "workspace.lints" if workspace else "lints"
    lines = [
        f"# Lint profile: {profile} (adapted from BeautifulRust; enforce in CI with `cargo clippy -- -D warnings`).",
        f"[{prefix}.rust]",
        *(f"{k} = {_fmt_lint(v)}" for k, v in rust_lints.items()),
        "",
        f"[{prefix}.clippy]",
        *(f"{k} = {_fmt_lint(v)}" for k, v in clippy_lints.items()),
        "",
    ]
    return "\n".join(lines)


def render_clippy_toml(profile: str = "application") -> str:
    """Render `clippy.toml` alongside `Cargo.toml` (exempting panics/prints inside tests)."""
    if profile not in PROFILES:
        raise UsageError(f"unknown lint profile {profile!r}; allowed: {', '.join(PROFILES)}")
    lines = [
        "# Clippy configuration (adapted from BeautifulRust).",
        "# Allow unwrap, expect, dbg!, and printing in tests where panicking is an assertion.",
        "allow-unwrap-in-tests = true",
        "allow-expect-in-tests = true",
        "allow-print-in-tests = true",
        "allow-dbg-in-tests = true",
    ]
    if profile == "library":
        lines += [
            "",
            "# Flag any public function taking a raw bool flag; prefer an enum or two methods.",
            "max-fn-params-bools = 0",
        ]
    return "\n".join(lines) + "\n"


# Curated lint reference (BeautifulRust + FastAPI/Axum migration findings).
LINT_GUIDE: dict[str, dict[str, str]] = {
    "unwrap_used": {
        "group": "clippy::restriction",
        "application": "deferred (ratchet to 0)",
        "library": "warn",
        "summary": "Flags `.unwrap()` calls on `Option` and `Result`.",
        "why": "In web services and libraries, an unexpected input turns `.unwrap()` into a thread panic / 500 crash instead of a structured error.",
        "fix": 'Propagate with `?` into `ApiError` / your `thiserror` enum, handle `None` explicitly, or use `.expect("invariant reason")` only for provably impossible cases.',
    },
    "expect_used": {
        "group": "clippy::restriction",
        "application": "deferred (ratchet to 0)",
        "library": "allow",
        "summary": "Flags `.expect(...)` calls on `Option` and `Result`.",
        "why": "Every panic on a request path is a DoS vector; prefer returning `Result` on fallible code.",
        "fix": 'Return `Result` with `?`; reserve `.expect("why this cannot fail")` for static invariants like compile-time regexes inside `LazyLock`.',
    },
    "panic_in_result_fn": {
        "group": "clippy::restriction",
        "application": "warn",
        "library": "warn",
        "summary": "Flags `panic!`, `unwrap`, `todo!`, `unimplemented!`, or `unreachable!` inside a function returning `Result`.",
        "why": "A function whose signature promises `Result` should report failures via `Err(...)`, not crash the caller.",
        "fix": "Convert the failure into an `Err(...)` variant of the return error type.",
    },
    "allow_attributes": {
        "group": "clippy::restriction",
        "application": "warn",
        "library": "warn",
        "summary": "Prefers `#[expect(...)]` over `#[allow(...)]` (Rust 1.81+).",
        "why": "`#[allow]` silently stays forever after the underlying issue is fixed; `#[expect]` warns when the suppression becomes stale.",
        "fix": 'Replace `#[allow(lint)]` with `#[expect(lint, reason = "why")]` on the narrowest item.',
    },
    "allow_attributes_without_reason": {
        "group": "clippy::restriction",
        "application": "warn",
        "library": "warn",
        "summary": 'Requires every `#[allow]` / `#[expect]` to carry a `reason = "..."`.',
        "why": "Unexplained suppressions hide real bugs during code review and agent repair loops.",
        "fix": 'Add `reason = "..."` explaining the invariant, or fix the lint directly.',
    },
    "wildcard_imports": {
        "group": "clippy::pedantic",
        "application": "warn",
        "library": "warn",
        "summary": "Flags `use module::*;` imports outside tests.",
        "why": "Glob imports obscure where symbols come from and break when upstream modules add items.",
        "fix": "Import explicit symbols (`use module::{Foo, Bar};`). `use super::*;` inside `#[cfg(test)] mod tests` is allowed.",
    },
    "string_add": {
        "group": "clippy::restriction",
        "application": "warn",
        "library": "warn",
        "summary": "Flags string concatenation with `+`.",
        "why": "`a + &b` hides ownership moves and repeated reallocations.",
        "fix": 'Use `format!("{a}{b}")` or `String::push_str`.',
    },
    "rc_buffer": {
        "group": "clippy::restriction",
        "application": "warn",
        "library": "warn",
        "summary": "Flags `Rc<String>`, `Arc<String>`, `Rc<Vec<T>>`, `Arc<Vec<T>>`.",
        "why": "Double indirection wastes an allocation and pointer hop for immutable shared buffers.",
        "fix": "Use `Arc<str>` / `Rc<str>` or `Arc<[T]>` / `Rc<[T]>`.",
    },
    "clone_on_ref_ptr": {
        "group": "clippy::restriction",
        "application": "deferred (ratchet to 0)",
        "library": "warn",
        "summary": "Flags `.clone()` on `Arc` / `Rc` instead of `Arc::clone(&x)` / `Rc::clone(&x)`.",
        "why": "Makes cheap reference-count increments visually distinct from deep data clones.",
        "fix": "Write `Arc::clone(&x)` or `Rc::clone(&x)`.",
    },
    "redundant_clone": {
        "group": "clippy::nursery",
        "application": "deferred (ratchet to 0)",
        "library": "warn",
        "summary": "Flags a `.clone()` whose original value is never used again.",
        "why": "Unnecessary allocation, often left behind by agents pacifying the borrow checker.",
        "fix": "Move the value directly instead of cloning it.",
    },
    "as_conversions": {
        "group": "clippy::restriction",
        "application": "deferred (ratchet to 0)",
        "library": "warn",
        "summary": "Flags primitive `as` casts.",
        "why": "`as` silently truncates, wraps signs, and loses precision — a classic Python-to-Rust semantic drift bug.",
        "fix": "Use infallible `From::from` for widening or fallible `TryFrom::try_from` for narrowing.",
    },
    "cast_possible_truncation": {
        "group": "clippy::pedantic",
        "application": "deferred (ratchet to 0)",
        "library": "warn",
        "summary": "Flags `as` casts that can truncate bits (e.g., `i64 as i32` or `usize as u32`).",
        "why": "Python ints never truncate; silent bit truncation corrupts IDs, lengths, and pagination offsets.",
        "fix": "Use `i32::try_from(n)` and return an error on out-of-range values.",
    },
    "cast_sign_loss": {
        "group": "clippy::pedantic",
        "application": "deferred (ratchet to 0)",
        "library": "warn",
        "summary": "Flags casting a signed integer to unsigned (e.g., `i64 as usize`).",
        "why": "Negative Python indices or counts wrap to huge `usize` values under `as`.",
        "fix": "Use `usize::try_from(n)` (or `rt::idx` for Python negative-index semantics).",
    },
    "result_large_err": {
        "group": "clippy::correctness / perf",
        "application": "warn (via clippy::all)",
        "library": "warn (via clippy::all)",
        "summary": "Flags `Result<T, E>` where `E` is large on the stack (such as `axum::response::Response`).",
        "why": "Every `Ok` path pays the stack size of the large `Err` type; returning `Result<T, Response>` bloats async state machines.",
        "fix": "Return `Result<T, ApiError>` (preferred) or `Result<T, Box<Response>>`.",
    },
    "too_many_arguments": {
        "group": "clippy::complexity",
        "application": "warn (via clippy::all)",
        "library": "warn (via clippy::all)",
        "summary": "Flags functions taking more than 7 arguments.",
        "why": "Long positional parameter lists are error-prone when porting Python functions that relied on keyword arguments.",
        "fix": "Group related parameters into a private struct (borrowed fields where possible) passed by value.",
    },
    "regex_creation_in_loops": {
        "group": "clippy::perf",
        "application": "warn (via clippy::all)",
        "library": "warn (via clippy::all)",
        "summary": "Flags compiling a `Regex::new(...)` inside a loop.",
        "why": "Recompiling a regex per iteration is orders of magnitude slower than Python's cached `re` module.",
        "fix": 'Hoist the compiled regex into `static RE: LazyLock<Regex> = LazyLock::new(|| Regex::new(...).expect("valid literal regex"));`.',
    },
    "await_holding_lock": {
        "group": "clippy::correctness",
        "application": "warn (via clippy::all)",
        "library": "warn (via clippy::all)",
        "summary": "Flags holding a `std::sync::MutexGuard` or `RwLock*Guard` across an `.await`.",
        "why": "Blocks Tokio worker threads and can deadlock the executor (and makes futures `!Send`).",
        "fix": "Scope the lock in a tight `{ ... }` block and drop the guard before `.await`, or use `tokio::sync::Mutex` only when locking across I/O is genuinely required.",
    },
    "fn_params_excessive_bools": {
        "group": "clippy::pedantic",
        "application": "deferred (ratchet to 0)",
        "library": "warn (max-fn-params-bools = 0)",
        "summary": "Flags functions taking raw `bool` flag parameters.",
        "why": "Call sites like `export(data, true, false)` are unreadable compared to Python keyword arguments.",
        "fix": "Use a two-variant enum (`enum Mode { Strict, Lenient }`) or two named methods.",
    },
    "unsafe_code": {
        "group": "rustc",
        "application": "forbid",
        "library": "warn (via unsafe_op_in_unsafe_fn)",
        "summary": "Forbids `unsafe` blocks and functions across the crate.",
        "why": "Application web backends ported from Python should never need `unsafe`.",
        "fix": "Use safe Rust crates; isolate unavoidable FFI in a dedicated, audited leaf crate.",
    },
    "elided_lifetimes_in_paths": {
        "group": "rustc (rust_2018_idioms)",
        "application": "allow (required for utoipa::path)",
        "library": "warn (via rust_2018_idioms)",
        "summary": "Flags omitted `'_` lifetime parameters in type paths.",
        "why": "`#[utoipa::path(responses((status = 200, body = MyType)))]` cannot spell `<'_>` inside the macro body.",
        "fix": 'Keep `elided_lifetimes_in_paths = "allow"` in FastAPI/utoipa application crates.',
    },
    "missing_docs": {
        "group": "rustc",
        "application": "off (library-only)",
        "library": "warn",
        "summary": "Requires rustdoc comments on all `pub` items.",
        "why": "Essential for published libraries; noisy in internal application crates where handlers and DTOs are internal.",
        "fix": "Enable in `library` crates; keep off in `application` crates (document OpenAPI routes via docstrings instead).",
    },
    "exhaustive_enums": {
        "group": "clippy::restriction",
        "application": "off (library-only)",
        "library": "warn",
        "summary": "Requires `#[non_exhaustive]` on public enums.",
        "why": "Prevents breaking downstream crates when adding variants; unnecessary inside a single application workspace.",
        "fix": "Use in `library` crates; keep off in `application` crates so exhaustive `match` catches missing cases.",
    },
    "unreachable_pub": {
        "group": "rustc",
        "application": "off (or ratchet)",
        "library": "warn",
        "summary": "Flags `pub` items that are not actually exported from the crate root.",
        "why": "Hides dead code from rustc; making items `pub(crate)` or private lets the compiler delete unused code.",
        "fix": "Narrow visibility to `pub(crate)` or private unless exported intentionally.",
    },
    "dbg_macro": {
        "group": "clippy::restriction",
        "application": "warn",
        "library": "warn",
        "summary": "Flags leftover `dbg!(...)` debug macros.",
        "why": "Writes directly to stderr and leaks sensitive data in production services.",
        "fix": "Use structured `tracing::debug!` (without logging secrets) or remove it.",
    },
    "todo": {
        "group": "clippy::restriction",
        "application": "warn",
        "library": "warn",
        "summary": "Flags `todo!()` placeholders.",
        "why": "An unreplaced `todo!()` panics at runtime; production ports must close every TODO.",
        "fix": "Implement the logic and verify with `python2rust apply` / `verify`.",
    },
    "print_stderr": {
        "group": "clippy::restriction",
        "application": "warn",
        "library": "warn",
        "summary": "Flags `eprintln!` / `eprint!` in library and service code.",
        "why": "Bypasses structured telemetry and OpenTelemetry trace correlation.",
        "fix": "Emit structured `tracing::warn!` / `tracing::error!` events instead.",
    },
}


def explain_lint(name: str, *, run_clippy: bool = True) -> dict[str, Any]:
    """Explain a rustc or clippy lint, combining BeautifulRust/application guidance with clippy's own docs."""
    raw = name.strip()
    if not raw:
        raise UsageError("lint name must not be empty")
    short = raw.removeprefix("clippy::").replace("-", "_")
    entry = LINT_GUIDE.get(short)
    clippy_text: str | None = None
    if run_clippy and shutil.which("cargo"):
        try:
            proc = subprocess.run(
                ["cargo", "clippy", "--explain", short],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                clippy_text = proc.stdout.strip()[:4000]
        except OSError, subprocess.SubprocessError:
            clippy_text = None
    if entry is None and clippy_text is None:
        return {
            "lint": short,
            "known": False,
            "group": None,
            "profiles": {"application": None, "library": None},
            "summary": f"No built-in guidance for `{short}`.",
            "why": "Check `cargo clippy --explain <lint>` or https://rust-lang.github.io/rust-clippy/.",
            "fix": "Read the compiler message and fix the underlying issue rather than adding `#[allow]`.",
            "clippy_docs": None,
        }
    return {
        "lint": short,
        "known": True,
        "group": entry["group"] if entry else "clippy",
        "profiles": {
            "application": entry["application"] if entry else "default",
            "library": entry["library"] if entry else "default",
        },
        "summary": entry["summary"] if entry else (clippy_text or "").splitlines()[0],
        "why": entry["why"] if entry else "Reported by clippy.",
        "fix": entry["fix"] if entry else "Follow clippy's suggestion.",
        "clippy_docs": clippy_text,
    }


def count_lint_hits(
    manifest_dir: Path,
    lints: tuple[str, ...] = DEFERRED_APPLICATION_LINTS,
    *,
    timeout: int = 180,
) -> dict[str, Any]:
    """Measure per-lint warning hit counts in a Cargo project for progressive lint promotion."""
    if not (manifest_dir / "Cargo.toml").is_file():
        raise UsageError(f"no Cargo.toml found in {manifest_dir}")
    cargo = shutil.which("cargo")
    if cargo is None:
        return {"available": False, "counts": {}, "ready_to_enable": [], "error": "cargo not found"}
    flags = [f"-Wclippy::{lint}" for lint in lints]
    try:
        proc = subprocess.run(
            [cargo, "clippy", "--all-targets", "--message-format=json", "--", *flags],
            cwd=manifest_dir,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"available": True, "counts": {}, "ready_to_enable": [], "error": "clippy timed out"}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"available": True, "counts": {}, "ready_to_enable": [], "error": str(exc)}
    import json

    counts: Counter[str] = Counter()
    wanted = {f"clippy::{lint}" for lint in lints}
    for line in proc.stdout.splitlines():
        if not line.startswith("{"):
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if msg.get("reason") != "compiler-message":
            continue
        code = ((msg.get("message") or {}).get("code") or {}).get("code")
        if code in wanted:
            counts[code.removeprefix("clippy::")] += 1
    result = {lint: counts.get(lint, 0) for lint in lints}
    ready = [lint for lint, n in result.items() if n == 0]
    return {"available": True, "counts": result, "ready_to_enable": ready, "error": None}
