"""MCP stdio server: the CLI's operations as tools for an LLM client.

Every tool returns the same JSON document as the matching CLI command (`--json`), or the shared
error document `{"schema_version": 1, "ok": false, "error": {...}}` instead of raising.
Works with both the `mcp` 1.x (`FastMCP`) and 2.x (`MCPServer`) SDKs.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import anyio.to_thread

from python2rust.agent import apply
from python2rust.agent.patches import host_access_violations
from python2rust.cli import inputs, ops
from python2rust.errors import InternalError, UsageError
from python2rust.report import explain
from python2rust.verify import check, ladder, sandbox

COMPILE_OFF = (
    "compiling is disabled on this server: cargo executes code (build scripts, proc-macros) and "
    "this tool would compile Rust supplied through MCP. Start the server with --allow-compile "
    "to enable check_rust, apply_patch and coverage levels check/clippy/test"
)

INSTRUCTIONS = (
    "python2rust translates typed Python to Rust. To port a project start with init_questions: ask "
    "the human ALL questions in one message (never answer an ask_human question yourself), then "
    "init_apply, plan, and loop next_unit -> port -> mark_done; call status whenever unsure. "
    "Per unit the loop is: translate_source -> read `todos` "
    "(each has an `instruction`) -> write the Rust for each todo!() and submit it with apply_patch "
    "(never edit generated files) -> check_rust -> repeat. "
    "Anything with needs_review=true must be reviewed by a human or a stronger model. "
    "Never claim success while todos or compile errors remain."
)


def _server_class() -> Any:
    try:
        from mcp.server.mcpserver import MCPServer  # mcp >= 2

        return MCPServer
    except ImportError:
        import importlib

        fastmcp: Any = importlib.import_module("mcp.server.fastmcp")  # mcp 1.x
        return fastmcp.FastMCP


def _guard(root: Path, raw: str) -> str:
    """Resolve a path the model supplied and refuse anything outside the allowed root."""
    p = Path(raw)
    p = (p if p.is_absolute() else root / p).resolve()
    if not p.is_relative_to(root):
        raise UsageError(f"path {raw!r} is outside the allowed root {root}")
    return str(p)


async def _run(fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Run blocking work off the event loop and turn failures into the shared error document."""
    try:
        return await anyio.to_thread.run_sync(fn)
    except UsageError as exc:
        return ops.error_doc("usage", str(exc))
    except InternalError as exc:
        return ops.error_doc("internal", str(exc))
    except Exception as exc:
        return ops.error_doc("internal", f"{type(exc).__name__}: {exc}")


def build_server(
    root: str | None = None,
    *,
    allow_compile: bool = False,
    allow_build_scripts: bool = False,
    allow_unsandboxed_compile: bool = False,
    allow_unvetted_deps: bool = False,
) -> Any:
    """Create the server. `root` limits which local paths (config files, coverage paths) may be read.

    Compiling is OFF unless `allow_compile`: cargo runs code on this machine (build scripts,
    proc-macros), and `check_rust` compiles Rust that the model supplies. With it on, submitted Rust
    is first scanned for host access (include!, env!, #[path], macros, ...) and every cargo run is
    sandboxed (no network, reads confined; verify/sandbox.py). Without a sandbox tool on the machine
    compiling is refused unless `allow_unsandboxed_compile`. `deps_from` path dependencies are
    confined to `root` and may not have build scripts or be proc-macros unless `allow_build_scripts`;
    registry crates must be on the vetted allow-list ([deps] allow in `root`/python2rust.toml extends
    it), and git/alternate-registry dependencies, [build-dependencies] and [patch] are refused, unless
    `allow_unvetted_deps`.
    """
    base = Path(root or ".").resolve()
    server = _server_class()("python2rust", instructions=INSTRUCTIONS)

    def need_compile() -> None:
        if not allow_compile:
            raise UsageError(COMPILE_OFF)
        if sandbox.find() is None and not allow_unsandboxed_compile:
            raise UsageError(sandbox.MISSING)

    async def run(fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """`_run`, with every cargo run inside it sandboxed (a missing tool refuses, see need_compile)."""

        def confined() -> dict[str, Any]:
            if sandbox.find() is None and allow_unsandboxed_compile:
                return fn()
            with sandbox.confine():
                return fn()

        return await _run(confined)

    def one_file(source: str, path: str, config_path: str | None) -> list[dict[str, Any]]:
        cfg = _guard(base, config_path) if config_path else None
        src = inputs.Source(path, Path(path).name, source)
        return ops.run_translate([src], cfg)

    @server.tool()
    async def translate_source(
        source: str, path: str = "<string>.py", config_path: str | None = None
    ) -> dict[str, Any]:
        """Translate a string of typed Python 3.14 source to Rust.

        Use this first, on one module at a time. Returns the same JSON as
        `python2rust translate - --json`: `files[0].rust` is the Rust source, `files[0].todos`
        lists every place the translator gave up (each is a `todo!()` in the Rust) and
        `files[0].diagnostics` the machine-readable reasons (codes PY2RSnnn; use explain_diagnostic).
        Act on it: for every todo, write the Rust yourself following its `instruction`, then
        verify with check_rust. `status` is clean only when there are no todos and no errors.
        `path` is only a label for diagnostics. `config_path` is an optional TOML config file
        (import_map, library_map, type_map, review_patterns) below the server root.
        """
        return await run(lambda: ops.translate_doc(one_file(source, path, config_path))[0])

    @server.tool()
    async def list_todos(
        source: str,
        path: str = "<string>.py",
        config_path: str | None = None,
        only_review: bool = False,
    ) -> dict[str, Any]:
        """List the TODOs for a Python source as agent hand-off tasks, without the full Rust.

        Same JSON as `python2rust todos - --json`. Each todo has `id`, `python_snippet`,
        `rust_context`, `rust_line`, `needs_review` and an `instruction` that says exactly what to do.
        Set only_review=true to see just the ones a human or stronger model must look at.
        Use translate_source instead when you also need the Rust text.
        """
        return await run(
            lambda: ops.todos_doc(one_file(source, path, config_path), only_review=only_review)[0]
        )

    @server.tool()
    async def explain_diagnostic(code: str) -> dict[str, Any]:
        """Explain a python2rust diagnostic code such as PY2RS001.

        Returns the meaning, why it happens, the typical fix and a Python/Rust before-and-after
        example (same JSON as `python2rust explain CODE --json`). Call it when a diagnostic or todo
        carries a code you do not recognise, before deciding how to fix the Rust.
        """
        return await run(lambda: explain.explain_doc(code))

    @server.tool()
    async def check_rust(
        rust_source: str,
        python_source: str | None = None,
        deps_from: str | None = None,
        offline: bool = False,
    ) -> dict[str, Any]:
        """Compile-check Rust source with `cargo check` in a throwaway crate.

        Use after you edited generated Rust. Returns the `check` JSON: `cargo.status` is ok,
        errors, skipped (cargo missing) or failed (cargo itself failed, see `reason`);
        `cargo.diagnostics` has each rustc error with its code, `category` (type-mismatch,
        use-after-move, unresolved-import, ...) and the Rust line. Pass the original
        `python_source` to also get `python_line` for errors inside a translated function.
        `deps_from` is a Cargo.toml (below the server root) whose [dependencies] the crate should
        use; without it only std is available, so crate imports show up as unresolved-import.
        Done means cargo.status == "ok" and no `todo!()` left that you did not intend.
        Only available when the server was started with --allow-compile. Rejects Rust that reads
        host files or runs host code (include!, env!, #[path], macro_rules, std::fs/process/net/env,
        inner attributes, ...) and compiles inside an OS sandbox (no network, reads confined).
        """

        def work() -> dict[str, Any]:
            need_compile()
            if found := host_access_violations(rust_source):
                v = found[0]
                raise UsageError(
                    f"rejected before compiling: {v['token']} at line {v['line']}: {v['message']}"
                )
            deps = _guard(base, deps_from) if deps_from else None
            cargo = check.run_check(
                [check.CheckModule("<rust>", rust_source, [], python_source)],
                deps_from=deps,
                offline=offline,
                deps_root=base,
                allow_build_scripts=allow_build_scripts,
                allow_unvetted_deps=allow_unvetted_deps,
            )
            return ops.check_doc([], cargo)[0]

        return await run(work)

    @server.tool()
    async def coverage(
        paths: list[str], config_path: str | None = None, level: str | None = None
    ) -> dict[str, Any]:
        """Measure how much of a Python corpus translates cleanly.

        `paths` are files or directories below the server root. Returns the `coverage` JSON:
        totals, TODOs by construct and a `markdown` table. The headline is
        `totals.functions_check_clean`: functions with Rust output, no todo!() left, that pass
        `cargo check` (null when cargo is missing: nothing was compiled, so no claim is made).
        `level` is the ladder rung to run (parse, fmt, check, clippy, test) or `none` to skip
        compiling; the default is `check` when the server allows compiling (--allow-compile) and
        `none` otherwise. It translates everything but writes nothing.
        """

        def work() -> dict[str, Any]:
            cfg = _guard(base, config_path) if config_path else None
            srcs = inputs.collect([_guard(base, p) for p in paths])
            entries = ops.run_translate(srcs, cfg)
            chosen = level or ("check" if allow_compile else "none")
            if chosen != "none" and chosen not in ladder.LEVELS:
                raise UsageError(f"level must be none or one of {', '.join(ladder.LEVELS)}")
            if chosen not in ("none", "parse", "fmt"):
                need_compile()  # check, clippy and test run cargo
            result = None
            if chosen != "none":
                result = ladder.verify_units(ops.modules_for(srcs, entries), chosen)
            return ops.coverage_doc(entries, result)[0]

        return await run(work)

    @server.tool()
    async def apply_patch(
        todo_id: str,
        patch: str,
        source_path: str,
        config_path: str | None = None,
        author: str = "mcp-agent",
    ) -> dict[str, Any]:
        """Store your fix for one TODO. This is how a fix is submitted; never edit generated Rust.

        `patch` is only the Rust that replaces the todo!() (an expression, or statements ending in
        the value); `todo_id` comes from list_todos; `source_path` is the Python file holding the
        TODO, below the server root. The fix is saved under `.python2rust/patches/` in the server
        root and re-applied by every later translate. It is rejected (status "rejected") if it
        contains todo!, unimplemented!, unwrap(, expect(, panic!, #[allow, a Default::default()
        stand-in or unsafe, and accepted only if the touched function passes `cargo check`
        ("failed" lists the compile errors, "unverified" means cargo is missing and the fix is NOT
        accepted). Returns the `apply` JSON; act on `status` and `reason`.
        """

        def work() -> dict[str, Any]:
            need_compile()  # a fix is only accepted after cargo check
            cfg = _guard(base, config_path) if config_path else None
            return apply.apply_patch(
                todo_id, patch, paths=[_guard(base, source_path)], config_path=cfg,
                project=str(base), author=author,
            )[0]  # fmt: skip

        return await run(work)

    @server.tool()
    async def review_rust(
        rust_source: str,
        profile: str = "application",
        path: str = "<string>.rs",
    ) -> dict[str, Any]:
        """Review Rust code for BeautifulRust idioms and FastAPI/Axum backend hazards.

        Read-only static analysis (never runs cargo). Checks Axum extractor ordering (401/403 before
        422), utoipa multi-path `routes!()` startup panics, sync locks held across `.await`,
        blocking I/O in `async fn`, reachable panics, bare `#[allow]`, `unsafe`, and `rt::Shared`
        leaks in public signatures. `profile` is `application` (default), `library`, or `none`.
        """
        from python2rust.agent import idiom_review

        def work() -> dict[str, Any]:
            if profile not in ("application", "library", "none"):
                raise UsageError("profile must be application, library, or none")
            findings = idiom_review.review_source(rust_source, path, profile=profile)
            by_sev = {
                s: sum(1 for f in findings if f.severity == s) for s in idiom_review.SEVERITY_RANK
            }
            by_rule: dict[str, int] = {}
            for f in findings:
                by_rule[f.rule] = by_rule.get(f.rule, 0) + 1
            return ops.envelope(
                "review",
                ok=not findings,
                profile=profile,
                files_scanned=1,
                finding_count=len(findings),
                by_severity=by_sev,
                by_rule=dict(sorted(by_rule.items())),
                findings=[f.as_dict() for f in findings],
                lint_ratchet=None,
            )

        return await run(work)

    @server.tool()
    async def explain_lint(lint: str) -> dict[str, Any]:
        """Explain a rustc or clippy lint with BeautifulRust application vs library profile guidance.

        Read-only lookup (never compiles project code). Use when `verify --level clippy` or
        `review_rust` flags a lint you want to understand before fixing it cleanly.
        """
        from python2rust.verify import lints

        def work() -> dict[str, Any]:
            info = lints.explain_lint(lint, run_clippy=False)
            return ops.envelope("explain-lint", ok=info["known"], **info)

        return await run(work)

    @server.tool()
    async def check_layers(
        path: str = ".",
        baseline: str | None = None,
        max_total: int | None = None,
    ) -> dict[str, Any]:
        """Check Axum layering rules (R1 no HTTP in domain, R2 no DB in HTTP, R4 pure route tables).

        Read-only static check below the server root. Returns per-rule counts and any ratchet
        violations against `baseline`.
        """
        from python2rust.verify import layers

        def work() -> dict[str, Any]:
            target = Path(_guard(base, path))
            base_file = Path(_guard(base, baseline)) if baseline else None
            res = layers.check_layers(target, baseline_path=base_file, max_total=max_total)
            return ops.envelope("layers", **res)

        return await run(work)

    @server.tool()
    async def list_rules(
        config_path: str | None = None,
        file: str | None = None,
        function: str | None = None,
    ) -> dict[str, Any]:
        """List persisted human porting rules from `.python2rust/rules.json` (and optional config TOML).

        Read-only. Call before repairing or refactoring a function so you honour every human
        convention recorded for this project. Only humans add or remove rules via the CLI.
        """
        from python2rust.workflow import rules

        def work() -> dict[str, Any]:
            cfg = _guard(base, config_path) if config_path else None
            loaded = rules.load_rules(base, config_path=cfg, file=file, function=function)
            return ops.envelope("rules", ok=True, **rules.rules_doc("list", loaded, project=base))

        return await run(work)

    @server.tool()
    async def replay_cases(
        cases_dir: str,
        url: str | None = None,
        parity: str = "technical",
        case_name: str | None = None,
        page: int = 1,
        page_size: int = 10,
    ) -> dict[str, Any]:
        """Replay recorded black-box HTTP cases against a running Rust server and return a compact diff summary.

        Returns failing cases first with at most 5 concise path-level diffs per case (paged so
        large suites stay token-efficient). Pass `case_name` to re-check one failing case fast.
        `parity` is `technical` (default: canonical JSON, 2x auto-wildcards, 422 shape parity) or
        `bytewise` (exact status, headers, and bytes).
        """
        from python2rust.verify import replay

        def work() -> dict[str, Any]:
            target = Path(_guard(base, cases_dir))
            if not url:
                raise UsageError(
                    "replay_cases over MCP supports HTTP replay only and requires `url`"
                )
            res = replay.replay_cases(
                target,
                url=url,
                parity=parity,
                case_name=case_name,
                page=page,
                page_size=page_size,
            )
            # Keep MCP payloads compact: drop full markdown table when structured results are returned.
            compact = {k: v for k, v in res.items() if k != "markdown"}
            return ops.envelope("replay", **compact)

        return await run(work)

    @server.tool()
    async def check_obligations(
        openapi: str | None = None,
        replay_dir: str | None = None,
        rust_dir: str | None = None,
        review_profile: str = "application",
    ) -> dict[str, Any]:
        """Check unified cutover obligations (OpenAPI route replay coverage, layers, fallbacks, review).

        Read-only. Returns satisfied, waived, attested, and open obligations. Agents cannot waive
        or attest obligations — only a human can run `python2rust obligations waive|attest`.
        """
        from python2rust.verify import obligations

        def work() -> dict[str, Any]:
            oa = Path(_guard(base, openapi)) if openapi else None
            rd = Path(_guard(base, replay_dir)) if replay_dir else None
            rs = Path(_guard(base, rust_dir)) if rust_dir else None
            res = obligations.check_obligations(
                base, openapi=oa, replay_dir=rd, rust_dir=rs, review_profile=review_profile
            )
            return ops.envelope("obligations", action="check", **res)

        return await run(work)

    from python2rust.server import mcp_workflow

    mcp_workflow.register(
        server, base, run, allow_compile, _guard
    )  # init, plan, next, done, status
    return server


def serve(
    root: str | None = None,
    *,
    allow_compile: bool = False,
    allow_build_scripts: bool = False,
    allow_unsandboxed_compile: bool = False,
    allow_unvetted_deps: bool = False,
) -> None:
    build_server(
        root,
        allow_compile=allow_compile,
        allow_build_scripts=allow_build_scripts,
        allow_unsandboxed_compile=allow_unsandboxed_compile,
        allow_unvetted_deps=allow_unvetted_deps,
    ).run("stdio")
