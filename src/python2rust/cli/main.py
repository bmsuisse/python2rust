"""Command-line interface.

Contract (stable, see docs/AGENT_WORKFLOW.md):
  * every command accepts --json: stdout is then exactly one JSON document, nothing else;
    human commentary goes to stderr (silenced by --quiet)
  * exit codes: 0 ok, 1 TODOs/errors remain or unverified, 2 usage, 3 internal, 4 does not verify
  * never interactive, output order is stable
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, NoReturn

from python2rust import __version__
from python2rust.agent.agents import BACKENDS
from python2rust.errors import (
    EXIT_COMPILE,
    EXIT_FINDINGS,
    EXIT_INTERNAL,
    EXIT_OK,
    EXIT_USAGE,
    InternalError,
    RustSideError,
    UsageError,
)

EXIT_CODES = {
    "0": "ok: nothing left to do",
    "1": "TODOs or error diagnostics remain, or the result could not be verified (for example no cargo)",
    "2": "usage error: bad flag, missing path, invalid config, unknown id",
    "3": "internal error, missing core or missing optional dependency",
    "4": "the Rust does not compile or verify: compile errors, a failing rung, a rejected fix",
}

EPILOG = """\
exit codes: 0 ok | 1 TODOs/errors remain (or unverified) | 2 usage error | 3 internal error (incl. missing core) | 4 does not compile/verify
every command takes --json (one JSON document on stdout, human text on stderr). `-` reads stdin.
agent workflow: python2rust skill   |   schemas: python2rust schema
"""


@dataclass
class Outcome:
    doc: dict[str, Any]  # the --json document
    code: int = EXIT_OK
    text: str | None = None  # stdout in non-JSON mode
    note: str | None = None  # one human line on stderr (unless --quiet)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise UsageError(message)


def _common() -> _Parser:
    p = _Parser(add_help=False)
    p.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="emit one JSON document on stdout",
    )
    p.add_argument(
        "--quiet",
        "-q",
        action="store_true",
        default=argparse.SUPPRESS,
        help="no human commentary on stderr",
    )
    return p


def _unit_opt(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--unit",
        metavar="UNIT",
        help="a unit of the workflow plan: translate the WHOLE planned project (every module and test, "
        "imports between units resolved) and work on / report only this unit's files; takes no PATH",
    )


def _translate_opts(p: argparse.ArgumentParser, *, unit: bool = False) -> None:
    p.add_argument(
        "paths",
        nargs="*" if unit else "+",
        metavar="PATH",
        help="python files, directories, or - for stdin" + (" (none with --unit)" if unit else ""),
    )
    if unit:
        _unit_opt(p)
    p.add_argument(
        "--config",
        metavar="TOML",
        help="config file: import_map, library_map, type_map, review_patterns, [patch_gate]",
    )
    p.add_argument(
        "--no-fmt", action="store_true", help="skip rustfmt (sets Config.format = false)"
    )
    p.add_argument(
        "--vendor-runtime",
        action="store_true",
        help="emit the runtime helpers into the output instead of depending on python2rust-rt "
        "(sets Config.vendor_runtime = true)",
    )
    p.add_argument(
        "--per-file",
        action="store_true",
        help="translate every file on its own; by default the files under one directory are "
        "translated as a project, so imports between them resolve",
    )
    p.add_argument(
        "--stdin-filename",
        default="<stdin>.py",
        metavar="NAME",
        help="name used for - in diagnostics",
    )
    p.add_argument(
        "--project",
        default=".",
        metavar="DIR",
        help="project root holding .python2rust/ (default: .)",
    )
    p.add_argument("--no-patches", action="store_true", help="do not re-apply stored patches")


def _cargo_opts(p: argparse.ArgumentParser) -> None:
    p.add_argument("--offline", action="store_true", help="pass --offline to cargo")
    p.add_argument(
        "--deps-from", metavar="CARGO_TOML", help="copy the dependency table from this Cargo.toml"
    )
    p.add_argument(
        "--target-dir", metavar="DIR", help="cargo target dir (default: a per-user cache)"
    )
    p.add_argument(
        "--timeout", type=float, default=300, metavar="SECONDS", help="cargo timeout (default 300)"
    )
    p.add_argument(
        "--allow-unvetted-deps",
        action="store_true",
        help="accept a --deps-from table with crates off the vetted allow-list, git or alternate-registry "
        "dependencies, build scripts, [build-dependencies], [patch]. Extend the allow-list with [deps] allow "
        "in python2rust.toml instead where you can",
    )
    p.add_argument(
        "--allow-unsandboxed-compile",
        action="store_true",
        help="compile even when no OS sandbox (sandbox-exec, bwrap) exists. Rust that is compiled "
        "is sandboxed (no network, reads confined) by default; without a sandbox tool the run "
        "refuses unless you pass this, and then cargo, build scripts and proc-macros run with your "
        "full access",
    )


def _equiv_opts(p: argparse.ArgumentParser, *, for_apply: bool = False) -> None:
    """Flags of the `equiv` rung (verify --level equiv, apply --run-python)."""
    g = p.add_argument_group("equivalence (--level equiv): compiles AND gives the same output")
    g.add_argument(
        "--run-python",
        action="store_true",
        help="allow EXECUTING the Python module in a child process with best-effort limits, not an OS sandbox (required for equiv)",
    )
    g.add_argument(
        "--equiv-timeout", type=float, default=5.0, metavar="SECONDS",
        help="per-call timeout for the Python and the Rust side (default 5)",
    )  # fmt: skip
    g.add_argument(
        "--equiv-memory", type=int, default=1024, metavar="MIB",
        help="memory limit of the Python runner (default 1024)",
    )  # fmt: skip
    g.add_argument(
        "--equiv-inputs", type=int, default=50, metavar="N",
        help="generated inputs per function (default 50; doctests and test-file cases come on top)",
    )  # fmt: skip
    g.add_argument("--equiv-seed", type=int, default=0, metavar="N", help="seed of the generator")
    g.add_argument(
        "--compare",
        choices=("functional", "strict", "canonical"),
        default="functional",
        help="strict: byte equality; functional (default): canonical JSON + [equivalence] profile "
        "rules, then the optional judge; canonical: functional without the judge",
    )
    g.add_argument(
        "--parity",
        choices=("bytewise", "technical"),
        default=None,
        help="real-world parity shorthand: bytewise (sets --compare strict) or technical (sets --compare functional)",
    )
    g.add_argument(
        "--python-path", action="append", default=[], metavar="DIR",
        help="extra sys.path entry for the Python runner (repeatable)",
    )  # fmt: skip
    g.add_argument("--no-judge", action="store_true", help="never ask a judge, even with --agent")
    g.add_argument(
        "--judge-budget", type=int, default=20, metavar="N", help="max judge calls (default 20)"
    )
    g.add_argument(
        "--spot-check", type=int, default=0, metavar="N",
        help="re-judge N random judged passes with a third prompt; report the disagreement rate",
    )  # fmt: skip
    g.add_argument(
        "--accept-judged", action="store_true",
        help="count judged passes as verified for the exit code (they stay listed separately)",
    )  # fmt: skip
    g.add_argument(
        "--agent", choices=BACKENDS, default="none",
        help="judge backend for outputs the rules cannot settle; none (default) sends nothing",
    )  # fmt: skip
    g.add_argument("--agent-cmd", metavar="CMD", help='command for --agent cmd (e.g. "claude -p")')
    g.add_argument("--model", metavar="NAME", help="model for anthropic/openai/azure")
    g.add_argument(
        "--base-url", metavar="URL", help="endpoint override (azure: full deployment URL)"
    )
    g.add_argument(
        "--openai-api", choices=("chat", "responses"), default="chat",
        help="OpenAI-compatible API flavour",
    )  # fmt: skip
    g.add_argument("--verbose", action="store_true", help="print judge prompts on stderr")
    if for_apply:
        g.add_argument(
            "--ack-review", metavar="TODO_ID",
            help="accept a judged-only equivalence pass for this needs_review TODO",
        )  # fmt: skip
        g.add_argument(
            "--no-equiv", action="store_true",
            help="accept the fix at check+tests without comparing it with the Python (recorded in the "
            "document and the patch metadata). By default an applicable function needs --run-python",
        )  # fmt: skip
        g.add_argument(
            "--require-equiv", action="store_true",
            help="alias of the default: equivalence is required whenever it is applicable",
        )  # fmt: skip


RUN_PYTHON_WARNING = (
    "python2rust: WARNING: --run-python EXECUTES the Python module (top-level code included) in a "
    "child process with best-effort time, memory, and network limits. It is not an OS sandbox. "
    "Only use it on code you trust."
)


def _equiv_options(args: argparse.Namespace) -> Any:
    """`EquivOptions` from the flags; builds the judge backend (None = nothing is ever sent)."""
    from python2rust.agent import agents
    from python2rust.verify.equiv import EquivOptions
    from python2rust.verify.equiv.compare import load_profile

    effective_compare = (
        ("strict" if args.parity == "bytewise" else "functional")
        if getattr(args, "parity", None)
        else args.compare
    )
    judge_off = args.no_judge or effective_compare in ("strict", "canonical")
    backend = None if judge_off else agents.make_backend(
        args.agent, command=args.agent_cmd, model=args.model, base_url=args.base_url,
        openai_api=args.openai_api, timeout=120, verbose=args.verbose,
    )  # fmt: skip
    if backend is not None:  # always shown, even with --quiet: this is what leaves the machine
        print(
            f"python2rust: --agent {args.agent}: outputs the rules cannot settle are judged by the "
            "agent; it is SENT the function's Python and Rust source and the input and output "
            "values of that case (nothing else). --no-judge or --agent none sends nothing.",
            file=sys.stderr,
        )
    return EquivOptions(
        call_timeout=args.equiv_timeout, memory_mb=args.equiv_memory, inputs=args.equiv_inputs,
        compare="strict" if effective_compare == "strict" else "functional", seed=args.equiv_seed,
        profile=load_profile(args.config), backend=backend, judge_budget=args.judge_budget,
        spot_check=args.spot_check, accept_judged=args.accept_judged,
        judge_cache=Path(args.project) / ".python2rust" / "cache" / "judge",
        python_path=args.python_path, deps_from=args.deps_from, offline=args.offline,
        timeout=args.timeout, target_dir=args.target_dir,
    )  # fmt: skip


def build_parser() -> argparse.ArgumentParser:
    from python2rust.verify.ladder import LEVELS

    common = _common()
    parser = _Parser(
        prog="python2rust",
        description="Typed Python to Rust, built for AI agents.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"python2rust {__version__}")
    parser.add_argument("--json", action="store_true", help="emit one JSON document on stdout")
    parser.add_argument("--quiet", "-q", action="store_true", help="no human commentary on stderr")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND", parser_class=_Parser)

    def add(
        name: str, func: Callable[[argparse.Namespace], Outcome], help: str
    ) -> argparse.ArgumentParser:
        p = sub.add_parser(name, parents=[common], help=help, description=help)
        p.set_defaults(func=func)
        return p

    p = add(
        "translate",
        cmd_translate,
        "translate python files to Rust (+ .todo.json, .rs.map, diagnostics)",
    )
    _translate_opts(p)
    p.add_argument(
        "-o",
        "--out",
        metavar="DIR",
        help="write .rs, .rs.map, .todo.json and .diagnostics.json below DIR",
    )
    p.add_argument(
        "--stdout", action="store_true", help="print the Rust to stdout (single input, no --json)"
    )

    p = add(
        "check",
        cmd_check,
        "translate (or take .rs files), cargo check, errors by category mapped to Python lines",
    )
    _translate_opts(p)
    _cargo_opts(p)
    p.add_argument("--keep", action="store_true", help="keep the scratch crate and print its path")

    p = add("verify", cmd_verify, "run the verification ladder; a verdict per function")
    _translate_opts(p, unit=True)
    _cargo_opts(p)
    _equiv_opts(p)
    p.add_argument(
        "--level", choices=LEVELS, default="check", help="highest rung to run (default: check)"
    )

    p = add("todos", cmd_todos, "list open TODOs as the agent hand-off contract")
    _translate_opts(p, unit=True)
    p.add_argument(
        "-o", "--out", metavar="DIR", help="also write the Rust files so each todo has a rust_file"
    )
    p.add_argument(
        "--only-review",
        action="store_true",
        help="only TODOs flagged needs_review (patched ones too)",
    )
    p.add_argument(
        "--all", action="store_true", help="include TODOs already fixed by a stored patch"
    )
    p.add_argument("--jsonl", action="store_true", help="one JSON object per line on stdout")

    p = add(
        "apply",
        cmd_apply,
        "store a fix for one TODO (anti-cheat gate + cargo check); re-applied by translate",
    )
    p.add_argument("todo_id", metavar="TODO_ID", help="the id from `todos`")
    p.add_argument(
        "--patch",
        metavar="FILE",
        help="Rust replacing the todo!() ; - for stdin. Omitted for an id `fn-...` that `port` stored: "
        "the stored fix goes through the full pipeline (project tests, equivalence, gate) and, if it "
        "passes, is accepted",
    )
    p.add_argument(
        "--source",
        action="append",
        default=[],
        metavar="PATH",
        help="python file(s) holding the TODO. A fix is always judged against the project graph: a "
        "planned file (or none) means the whole planned project, a file below a directory `translate` "
        "was given means that directory",
    )
    p.add_argument(
        "--unit",
        metavar="UNIT",
        help="a unit of the workflow plan: the TODO is looked up in the whole planned project "
        "(every module and test), and the tests that import its file run against the fix",
    )
    p.add_argument(
        "--config", metavar="TOML", help="config file; [patch_gate] allow = [...] relaxes the gate"
    )
    p.add_argument(
        "--allow-constant-body",
        action="store_true",
        help="accept a function-body fix that ignores every parameter the Python uses and is only a "
        "constant (same as `constant-body` in [patch_gate] allow); otherwise it is rejected",
    )
    p.add_argument(
        "--author",
        default="agent",
        metavar="TAG",
        help="who wrote the fix (stored in the metadata)",
    )
    p.add_argument(
        "--project",
        default=".",
        metavar="DIR",
        help="project root holding .python2rust/ (default: .)",
    )
    _cargo_opts(p)
    _equiv_opts(p, for_apply=True)

    p = add(
        "contract",
        cmd_contract,
        "diff the Python app's OpenAPI with the Rust port's (the oracle for FastAPI ports)",
    )
    p.add_argument(
        "python",
        metavar="PYTHON_OPENAPI.json",
        help="app.openapi() of the Python app (.json or .json.gz)",
    )
    p.add_argument(
        "rust",
        nargs="?",
        metavar="RUST_CRATE_OR_OPENAPI.json",
        help="the Rust side: an OpenAPI JSON file, or a crate directory (omit with --generate-inventory-test or --probe-url)",
    )
    p.add_argument(
        "--rust-openapi-cmd",
        metavar="CMD",
        help="command printing the Rust OpenAPI JSON (run in the crate directory)",
    )
    p.add_argument(
        "--bin",
        metavar="NAME",
        help="binary of the crate that takes --print-openapi (default: the package name)",
    )
    p.add_argument(
        "--strict-422",
        action="store_true",
        help="also report FastAPI's Python-only 422 HTTPValidationError response",
    )
    p.add_argument(
        "--ignore-operation-id", action="store_true", help="do not report operationId differences"
    )
    p.add_argument(
        "--generate-inventory-test",
        metavar="OUT.rs",
        help="write a Rust route_inventory_tests.rs harness probing every operation in PYTHON_OPENAPI",
    )
    p.add_argument(
        "--allowlist-file",
        default="rest-coverage-allowlist.json",
        metavar="FILE",
        help="allowlist filename referenced by --generate-inventory-test",
    )
    p.add_argument(
        "--probe-url",
        metavar="URL",
        help="probe a live Rust server (e.g. http://127.0.0.1:8000) for unrouted ops and auth-before-422 leaks",
    )
    p.add_argument(
        "--protected-prefix",
        action="append",
        default=[],
        metavar="PREFIX",
        help="with --probe-url: path prefix that must answer 401/403 (never 422) to anonymous requests (repeatable)",
    )
    p.add_argument(
        "--timeout",
        type=float,
        default=600,
        metavar="SECONDS",
        help="timeout for the Rust OpenAPI command (default 600)",
    )

    p = add(
        "port",
        cmd_port,
        "translate, compile and repair a Python tree into a Rust crate (agent loop; --agent none = dry run)",
    )
    p.add_argument(
        "paths", nargs="*", metavar="PATH", help="python files or directories (none with --unit)"
    )
    _unit_opt(p)
    p.add_argument(
        "-o",
        "--out",
        required=True,
        metavar="CRATE",
        help="the Rust crate directory (Cargo.toml is created if missing)",
    )
    p.add_argument(
        "--agent",
        choices=BACKENDS,
        default="none",
        help="model backend; none (default) is a dry run that sends nothing",
    )
    p.add_argument(
        "--agent-cmd",
        metavar="CMD",
        help='command for --agent cmd: task JSON on stdin, patch on stdout (e.g. "claude -p")',
    )
    p.add_argument(
        "--strong-agent-cmd",
        metavar="CMD",
        help="stronger command used after --escalate-after failed rounds",
    )
    p.add_argument("--model", metavar="NAME", help="model for anthropic/openai/azure")
    p.add_argument(
        "--strong-model",
        metavar="NAME",
        help="stronger model used after --escalate-after failed rounds",
    )
    p.add_argument(
        "--base-url", metavar="URL", help="endpoint override (Azure-style: the full deployment URL)"
    )
    p.add_argument(
        "--openai-api",
        choices=("chat", "responses"),
        default="chat",
        help="OpenAI-compatible API flavour",
    )
    p.add_argument(
        "--budget-iters", type=int, default=8, metavar="N", help="max rounds (default 8)"
    )
    p.add_argument(
        "--budget-tokens", type=int, default=None, metavar="N", help="stop after about N tokens"
    )
    p.add_argument(
        "--budget-seconds", type=float, default=None, metavar="N", help="stop after N seconds"
    )
    p.add_argument(
        "--escalate-after",
        type=int,
        default=2,
        metavar="K",
        help="failed rounds per function before the next fixer (default 2)",
    )
    p.add_argument(
        "--patience",
        type=int,
        default=2,
        metavar="N",
        help="stop after N rounds without progress (default 2)",
    )
    p.add_argument(
        "--workers", type=int, default=4, metavar="N", help="parallel fixers per round (default 4)"
    )
    p.add_argument(
        "--verbose", action="store_true", help="print the prompts sent to the agent to stderr"
    )
    p.add_argument(
        "--no-fmt", action="store_true", help="skip rustfmt (sets Config.format = false)"
    )
    p.add_argument(
        "--vendor-runtime",
        action="store_true",
        help="emit the runtime helpers instead of depending on python2rust-rt",
    )
    p.add_argument(
        "--config", metavar="TOML", help="config file (import_map, library_map, [patch_gate], ...)"
    )
    p.add_argument(
        "--project",
        default=".",
        metavar="DIR",
        help="project root holding .python2rust/ (default: .)",
    )
    p.add_argument(
        "--stdin-filename",
        default="<stdin>.py",
        metavar="NAME",
        help="name used for - in diagnostics",
    )
    _cargo_opts(p)

    p = add("explain", cmd_explain, "explain a diagnostic code: meaning, why, fix, before/after")
    p.add_argument("code", metavar="CODE", help="e.g. PY2RS001")

    p = add(
        "explain-lint",
        cmd_explain_lint,
        "explain a rustc/clippy lint with BeautifulRust application vs library guidance",
    )
    p.add_argument("lint", metavar="LINT", help="e.g. unwrap_used or clippy::result_large_err")
    p.add_argument(
        "--no-clippy",
        action="store_true",
        help="return built-in guidance only without running `cargo clippy --explain`",
    )

    p = add(
        "review",
        cmd_review,
        "review Rust code for BeautifulRust idioms and FastAPI/Axum backend hazards",
    )
    p.add_argument("paths", nargs="+", metavar="PATH", help=".rs files or directories to review")
    p.add_argument(
        "--profile",
        choices=("application", "library", "none"),
        default="application",
        help="lint/review profile (default: application)",
    )
    p.add_argument(
        "--lint-ratchet",
        metavar="CARGO_DIR",
        help="also count deferred clippy lint hits in a Cargo workspace to see which lints are ready to enable",
    )

    p = add(
        "layers",
        cmd_layers,
        "enforce Axum layering ratchet (R1 no HTTP in domain, R2 no DB in HTTP, R4 pure route tables)",
    )
    p.add_argument("path", metavar="DIR", help="Rust source root (e.g. crates/ or src/)")
    p.add_argument("--baseline", metavar="FILE", help="JSON ratchet file (ceilings only move down)")
    p.add_argument(
        "--update",
        action="store_true",
        help="lower ceilings in --baseline to current counts (refuses to raise)",
    )
    p.add_argument("--max", type=int, metavar="N", help="total hit ceiling (use 0 for cutover)")
    p.add_argument(
        "--allow",
        action="append",
        default=[],
        metavar="FILE",
        help="allowlisted filename or relative path for R1 (repeatable)",
    )

    p = add(
        "fallbacks",
        cmd_fallbacks,
        "count strangler-fig Python fallback sites with a shrink-only ratchet (--max 0 for cutover)",
    )
    p.add_argument("path", metavar="DIR", help="Rust source root to scan")
    p.add_argument("--pattern", metavar="REGEX", help="custom regex matching fallback call sites")
    p.add_argument("--baseline", metavar="FILE", help="JSON ratchet file (ceilings only move down)")
    p.add_argument(
        "--update",
        action="store_true",
        help="lower ceilings in --baseline to current counts (refuses to raise)",
    )
    p.add_argument(
        "--max", type=int, metavar="N", help="total fallback site ceiling (0 at cutover)"
    )

    p = add(
        "scaffold",
        cmd_scaffold,
        "generate a clean layered Axum + Utoipa workspace with BeautifulRust lints and ratchet",
    )
    p.add_argument("template", choices=("fastapi",), help="workspace template to generate")
    p.add_argument("-o", "--out", required=True, metavar="DIR", help="output directory")
    p.add_argument("--name", required=True, metavar="NAME", help="base workspace/crate name")
    p.add_argument(
        "--lint-profile",
        choices=("application", "library", "none"),
        default="application",
        help="BeautifulRust lint profile (default: application)",
    )
    p.add_argument(
        "--front-door",
        action="store_true",
        help="add a strangler-fig HTTP front-door proxy forwarding unported routes to UPSTREAM_PYTHON_URL",
    )
    p.add_argument("--force", action="store_true", help="overwrite a non-empty directory")

    p = add(
        "rules",
        cmd_rules,
        "manage persistent project porting rules injected into every agent prompt and unit brief",
    )
    p.add_argument("action", choices=("add", "list", "rm"), help="add, list, or rm a rule")
    p.add_argument("value", nargs="?", help="rule text (for add) or rule ID like R001 (for rm)")
    p.add_argument(
        "--scope",
        default="global",
        help="rule scope for add: global (default), file:<path>, fn:<name>, or route:<path>",
    )
    p.add_argument(
        "--project", default=".", metavar="DIR", help="project root holding .python2rust/"
    )
    p.add_argument("--config", metavar="TOML", help="optional config TOML to include [rules] from")

    p = add(
        "record",
        cmd_record,
        "record black-box HTTP or CLI ground-truth cases (2x run auto-nondeterminism detection)",
    )
    p.add_argument(
        "--kind", choices=("http", "cli"), default="http", help="target kind (default: http)"
    )
    p.add_argument(
        "--url", metavar="URL", help="base URL of reference Python HTTP server (for --kind http)"
    )
    p.add_argument("--cmd", metavar="CMD", help="reference Python CLI command (for --kind cli)")
    p.add_argument("--inputs", metavar="FILE", help="cases file (.jsonl or .json)")
    p.add_argument(
        "--openapi",
        metavar="SPEC",
        help="OpenAPI JSON spec to auto-seed baseline + auth-trap HTTP cases",
    )
    p.add_argument(
        "-o",
        "--out",
        required=True,
        metavar="DIR",
        help="output directory for cases.jsonl and manifest.json",
    )
    p.add_argument(
        "--runs",
        type=int,
        default=2,
        metavar="N",
        help="reference runs per case (default: 2 for nondeterminism detection)",
    )
    p.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        metavar="SECONDS",
        help="per-case timeout (default: 10)",
    )
    p.add_argument(
        "--side-effect-cmd",
        metavar="CMD",
        help="optional shell command capturing DB/webhook side effects after each case",
    )

    p = add(
        "replay",
        cmd_replay,
        "replay recorded HTTP or CLI cases against Rust with bytewise or technical parity",
    )
    p.add_argument("cases_dir", metavar="DIR", help="directory produced by `python2rust record`")
    p.add_argument("--url", metavar="URL", help="base URL of Rust HTTP server")
    p.add_argument("--cmd", metavar="CMD", help="Rust CLI command to execute")
    p.add_argument(
        "--parity",
        choices=("bytewise", "technical"),
        default="technical",
        help="parity mode (default: technical)",
    )
    p.add_argument(
        "--case",
        dest="case_name",
        metavar="NAME",
        help="replay a single case for fast inner-loop fixing",
    )
    p.add_argument(
        "--normalize",
        action="append",
        default=[],
        metavar="SPEC",
        help="normalizer: timestamps, uuids, whitespace, key-order, or name=regex",
    )
    p.add_argument(
        "--float-tolerance",
        type=float,
        default=None,
        metavar="EPS",
        help="numeric tolerance in technical mode",
    )
    p.add_argument(
        "--pin-header",
        action="append",
        default=[],
        metavar="NAME",
        help="HTTP response header to require matching in technical mode",
    )
    p.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        metavar="SECONDS",
        help="per-case timeout (default: 10)",
    )
    p.add_argument(
        "--side-effect-cmd",
        metavar="CMD",
        help="optional shell command capturing side effects after each case",
    )
    p.add_argument(
        "--report-out", metavar="FILE", help="write deterministic replay-report.md to this path"
    )
    p.add_argument(
        "--page",
        type=int,
        default=1,
        metavar="N",
        help="result page (1-based, failing cases first)",
    )
    p.add_argument(
        "--page-size", type=int, default=20, metavar="N", help="cases per page (default: 20)"
    )

    p = add(
        "go",
        cmd_go,
        "token-efficient 4-stage hybrid loop: raw transpile -> autofix -> compile/parity repair -> parity-gated AI cleanup",
    )
    p.add_argument("paths", nargs="*", metavar="PATH", help="python files or directories")
    _unit_opt(p)
    p.add_argument(
        "-o", "--out", required=True, metavar="CRATE", help="target Rust crate directory"
    )
    p.add_argument(
        "--parity",
        choices=("bytewise", "technical"),
        default="technical",
        help="parity bar (default: technical)",
    )
    p.add_argument(
        "--cleanup",
        action="store_true",
        help="run parity-gated BeautifulRust/Axum AI cleanup on flagged functions only",
    )
    p.add_argument(
        "--review-profile",
        choices=("application", "library", "none"),
        default="application",
        help="static review profile for --cleanup",
    )
    p.add_argument(
        "--run-python",
        action="store_true",
        help="enable unit-level equivalence checking and parity repair",
    )
    p.add_argument(
        "--replay-dir",
        metavar="DIR",
        help="recorded cases directory for whole-app parity checking/repair",
    )
    p.add_argument("--replay-url", metavar="URL", help="Rust HTTP server URL for --replay-dir")
    p.add_argument("--replay-cmd", metavar="CMD", help="Rust CLI command for --replay-dir")
    p.add_argument(
        "--normalize",
        action="append",
        default=[],
        metavar="SPEC",
        help="normalizer passed to replay",
    )
    p.add_argument(
        "--float-tolerance",
        type=float,
        default=None,
        metavar="EPS",
        help="float tolerance for technical parity",
    )
    p.add_argument("--side-effect-cmd", metavar="CMD", help="side-effect command passed to replay")
    p.add_argument(
        "--agent",
        choices=BACKENDS,
        default="none",
        help="model backend; none (default) is a dry run",
    )
    p.add_argument("--agent-cmd", metavar="CMD", help='command for --agent cmd (e.g. "claude -p")')
    p.add_argument(
        "--strong-agent-cmd", metavar="CMD", help="stronger command after --escalate-after"
    )
    p.add_argument("--model", metavar="NAME", help="model for anthropic/openai/azure")
    p.add_argument("--strong-model", metavar="NAME", help="stronger model after --escalate-after")
    p.add_argument("--base-url", metavar="URL", help="endpoint override")
    p.add_argument(
        "--openai-api",
        choices=("chat", "responses"),
        default="chat",
        help="OpenAI-compatible API flavour",
    )
    p.add_argument(
        "--budget-iters",
        type=int,
        default=8,
        metavar="N",
        help="max compile-repair rounds (default 8)",
    )
    p.add_argument(
        "--budget-tokens",
        type=int,
        default=None,
        metavar="N",
        help="stop after about N tokens across all stages",
    )
    p.add_argument(
        "--budget-seconds", type=float, default=None, metavar="N", help="stop after N seconds"
    )
    p.add_argument(
        "--escalate-after",
        type=int,
        default=2,
        metavar="K",
        help="failed rounds per function before escalation",
    )
    p.add_argument(
        "--patience", type=int, default=2, metavar="N", help="stop after N stalled rounds"
    )
    p.add_argument("--workers", type=int, default=4, metavar="N", help="parallel fixers per round")
    p.add_argument(
        "--verbose", action="store_true", help="print prompts sent to the agent on stderr"
    )
    p.add_argument("--no-fmt", action="store_true", help="skip rustfmt")
    p.add_argument("--vendor-runtime", action="store_true", help="vendor python2rust-rt helpers")
    p.add_argument("--config", metavar="TOML", help="config file")
    p.add_argument(
        "--project", default=".", metavar="DIR", help="project root holding .python2rust/"
    )
    _cargo_opts(p)

    p = add(
        "obligations",
        cmd_obligations,
        "unified cutover gate (OpenAPI routes, replay evidence, layers, fallbacks, review) with human-only waive/attest",
    )
    p.add_argument(
        "action", choices=("check", "list", "waive", "attest"), help="check, list, waive, or attest"
    )
    p.add_argument(
        "obligation_id", nargs="?", help="obligation ID for waive/attest (e.g. route:GET /health)"
    )
    p.add_argument(
        "--project", default=".", metavar="DIR", help="project root holding .python2rust/"
    )
    p.add_argument("--openapi", metavar="SPEC", help="OpenAPI JSON spec defining route obligations")
    p.add_argument(
        "--replay-dir",
        metavar="DIR",
        help="recorded replay directory with last-replay.json evidence",
    )
    p.add_argument(
        "--rust-dir",
        metavar="DIR",
        help="Rust source root checked by layers, fallbacks, and review",
    )
    p.add_argument(
        "--review-profile",
        choices=("application", "library", "none"),
        default="application",
        help="review profile for gate:review",
    )
    p.add_argument("--reason", metavar="TEXT", help="reason (required for waive)")
    p.add_argument("--evidence", metavar="TEXT", help="evidence description (required for attest)")
    p.add_argument("--by", metavar="NAME", help="human name/handle (required for waive/attest)")

    p = add("coverage", cmd_coverage, "corpus metrics: functions check-clean, TODOs by construct")
    _translate_opts(p)
    _cargo_opts(p)
    p.add_argument(
        "--level",
        choices=("none", *LEVELS),
        default="check",
        help="ladder rung for check-clean (none: no cargo)",
    )

    p = add("eval", cmd_eval, "translate + verify a corpus directory; metrics and a README table")
    p.add_argument(
        "corpus", metavar="CORPUS_DIR", help="directory of .py files (+ optional expected.json)"
    )
    p.add_argument(
        "--baseline",
        metavar="FILE|py2many",
        help="an earlier eval --json file, or py2many to compare",
    )
    p.add_argument(
        "--level", choices=LEVELS, default="check", help="highest rung to run (default: check)"
    )
    p.add_argument(
        "--run-py2many",
        action="store_true",
        help="REQUIRED for --baseline py2many: py2many executes code derived from the corpus "
        "(it evals input-derived text), so use it only on corpora you trust",
    )
    p.add_argument(
        "--py2many-cmd",
        metavar="CMD",
        help="command for py2many (default: `py2many` on PATH; never fetched implicitly)",
    )
    p.add_argument("--config", metavar="TOML", help="config file")
    _cargo_opts(p)

    add("constructs", cmd_constructs, "list Python constructs with status (from the core)")

    p = add("schema", cmd_schema, "print the JSON Schema of a --json output")
    p.add_argument(
        "name",
        nargs="?",
        metavar="NAME",
        help="translate, todos, coverage, check, verify, ... (omit to list)",
    )

    p = add("mcp", cmd_mcp, "run the MCP stdio server (needs the `mcp` extra)")
    p.add_argument(
        "--root", metavar="DIR", default=None, help="paths the tools may read (default: cwd)"
    )
    p.add_argument(
        "--allow-compile",
        action="store_true",
        help="enable the tools that run cargo (check_rust, apply_patch, coverage check+); "
        "cargo executes code, so this is off by default",
    )
    p.add_argument(
        "--allow-build-scripts",
        action="store_true",
        help="with --allow-compile: let deps_from path dependencies have build scripts or be proc-macros",
    )
    p.add_argument(
        "--allow-unsandboxed-compile",
        action="store_true",
        help="with --allow-compile: compile model-submitted Rust even when no OS sandbox (sandbox-exec, "
        "bwrap) exists; without a sandbox such Rust can read host files through the compiler",
    )
    p.add_argument(
        "--allow-unvetted-deps",
        action="store_true",
        help="with --allow-compile: accept deps_from tables with crates off the vetted allow-list, git or "
        "alternate-registry dependencies, [build-dependencies] and [patch] (path dependencies stay "
        "confined to --root)",
    )

    add("skill", cmd_skill, "print the bundled agent skill (SKILL.md)")

    p = add("doctor", cmd_doctor, "check python, core, rustfmt, cargo, clippy, config")
    p.add_argument("--config", metavar="TOML", help="also validate this config file")

    from python2rust.cli import workflow as workflow_cli

    workflow_cli.register(add, _cargo_opts)  # init, plan, next, done, status
    return parser


# --- command handlers ---------------------------------------------------------------------------


def _project(args: argparse.Namespace) -> str | None:
    return None if args.no_patches else args.project


def _need_paths(args: argparse.Namespace) -> None:
    unit = getattr(args, "unit", None)
    if unit and args.paths:
        raise UsageError(
            "--unit translates the whole planned project: give it no PATH (use `python2rust plan` "
            "to change what the project is)"
        )
    if not unit and not args.paths:
        raise UsageError(
            "no input paths given (use a file, a directory, or - for stdin), or --unit"
        )


def _translate_entries(
    args: argparse.Namespace,
) -> tuple[list[Any], list[dict[str, Any]], frozenset[str] | None]:
    """(sources, entries, the unit's own files). With `--unit` every module of the plan and every
    test is translated together; without it, exactly the given paths."""
    from python2rust.cli import inputs, ops

    _need_paths(args)
    if getattr(args, "unit", None):
        from python2rust.workflow import project, state

        if getattr(args, "out", None) is not None:
            raise UsageError("--unit does not write a crate here: `python2rust port --unit` does")
        root, plan, unit = state.unit_scope_args(args.project, args.unit)
        with project.open_unit(root, plan, unit) as scope:
            entries = ops.run_translate(
                scope.sources, args.config, fmt=not args.no_fmt, vendor_runtime=args.vendor_runtime,
                project=_project(args), builtin_errors=ops.WORKFLOW_BUILTIN_ERRORS,
            )  # fmt: skip
        return scope.sources, entries, scope.own
    sources = inputs.collect(args.paths, stdin_filename=args.stdin_filename)
    return (
        sources,
        ops.run_translate(
            sources,
            args.config,
            fmt=not args.no_fmt,
            vendor_runtime=args.vendor_runtime,
            project=_project(args),
            per_file=args.per_file,
        ),
        None,
    )


def _cargo_kwargs(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "deps_from": args.deps_from,
        "offline": args.offline,
        "timeout": args.timeout,
        "target_dir": args.target_dir,
    }


def _summary_line(doc: dict[str, Any]) -> str:
    s = doc["summary"]
    return (
        f"{s['files']} file(s): {s['files_clean']} clean, {s['files_with_todos']} with open TODOs, "
        f"{s['files_not_clean']} with unchecked behavior, {s['files_failed']} failed; {s['todo_count']} open TODO(s) ({s['todos_patched']} patched), "
        f"{s['error_count']} error(s), {s['warning_count']} warning(s), "
        f"{s['drift_count']} drift note(s)"
    )


def _write_all(args: argparse.Namespace, sources: list[Any], entries: list[dict[str, Any]]) -> None:
    from python2rust.agent import apply, patches
    from python2rust.cli import inputs, ops

    inputs.check_rel_collisions(sources)
    for src, entry in zip(sources, entries, strict=True):
        ops.write_outputs(entry, src.rel, Path(args.out))
    ops.write_crate_glue(entries, Path(args.out))
    if not args.no_patches:
        patches.update_index(Path(args.project), entries)
        apply.remember_roots(Path(args.project), sources)


def cmd_translate(args: argparse.Namespace) -> Outcome:
    from python2rust.cli import ops

    if args.stdout and args.json:
        raise UsageError(
            "--stdout and --json both claim stdout; --json already includes the Rust inline"
        )
    sources, entries, _ = _translate_entries(args)
    if len(sources) > 1 and args.out is None and not args.json:
        raise UsageError("several inputs need -o DIR (or --json, which returns the Rust inline)")
    # Rust goes to stdout for one input unless it is being written to -o (then only with --stdout).
    text = None
    if not args.json and len(sources) == 1 and (args.out is None or args.stdout):
        text = entries[0]["rust"]
    if args.out is not None:
        _write_all(args, sources, entries)
    doc, code = ops.translate_doc(entries)
    for e in entries:
        if e["error"]:
            print(f"error: {e['file']}: {e['error']}", file=sys.stderr)
    return Outcome(doc, code, text, _summary_line(doc))


def cmd_todos(args: argparse.Namespace) -> Outcome:
    from python2rust.cli import ops

    sources, entries, own = _translate_entries(args)
    if args.out is not None:
        _write_all(args, sources, entries)
    if own is not None:  # the project was translated whole; the work list is the unit's
        entries = [e for e in entries if e["file"] in own]
    doc, code = ops.todos_doc(entries, only_review=args.only_review, include_patched=args.all)
    lines = [json.dumps(t, ensure_ascii=False) for t in doc["todos"]]
    human = "\n".join(lines) + ("\n" if lines else "")
    if not args.jsonl:
        human = "".join(
            f"{t['file']}:{t['line']}  {t['id']}  {t['code']}  {t['kind']}"
            f"{'  [patched]' if t['state'] == 'patched' else ''}"
            f"{'  [needs review]' if t['needs_review'] else ''}\n"
            for t in doc["todos"]
        )
    note = f"{doc['count']} TODO(s)" + (
        "" if args.jsonl else " (use --json or --jsonl for the full hand-off objects)"
    )
    return Outcome(doc, code, human, note)


def _modules(
    args: argparse.Namespace,
) -> tuple[list[dict[str, Any]], list[Any], frozenset[str] | None]:
    """Entries, Rust modules and (with --unit) the unit's own files for check/verify: .py is
    translated first, .rs is taken as it is. With --unit the modules are what the unit needs to
    compile and test: itself, what it imports and the tests that import it."""
    from python2rust.cli import inputs, ops
    from python2rust.verify import check

    if getattr(args, "unit", None):
        from python2rust.workflow import project

        sources, entries, own = _translate_entries(args)
        if own is None:
            raise InternalError("--unit gave no unit scope")
        keep = project.compile_scope(sources, entries, own)
        entries = [entries[i] for i in keep]
        return entries, ops.modules_for([sources[i] for i in keep], entries), own
    _need_paths(args)
    sources = inputs.collect(
        args.paths, suffixes=(".py", ".rs"), stdin_filename=args.stdin_filename
    )
    py = [s for s in sources if not s.display.endswith(".rs")]
    rs = [s for s in sources if s.display.endswith(".rs")]
    entries = (
        ops.run_translate(
            py,
            args.config,
            fmt=not args.no_fmt,
            vendor_runtime=args.vendor_runtime,
            project=_project(args),
            per_file=args.per_file,
            # a built-in error is a Result the equivalence rung can compare by kind
            builtin_errors=ops.WORKFLOW_BUILTIN_ERRORS
            if getattr(args, "level", None) == "equiv"
            else None,
        )
        if py
        else []
    )
    modules = ops.modules_for(py, entries)
    for s in rs:
        if s.text is None:
            raise UsageError(s.read_error or f"cannot read {s.display}")
        sidecar = Path(s.display + ".map")
        smap = None
        if sidecar.is_file():
            try:
                smap = json.loads(sidecar.read_text(encoding="utf-8"))
            except ValueError:
                smap = None
        modules.append(check.CheckModule(s.display, s.text, source_map=smap))
    modules.sort(key=lambda m: m.name)
    return entries, modules, None


def cmd_check(args: argparse.Namespace) -> Outcome:
    from python2rust.cli import ops
    from python2rust.verify import check

    entries, modules, _ = _modules(args)
    cargo = check.run_check(modules, keep=args.keep, **_cargo_kwargs(args))
    doc, code = ops.check_doc(entries, cargo)
    cats = ", ".join(f"{k}={v}" for k, v in cargo["errors_by_category"].items()) or "none"
    note = f"cargo check: {cargo['status']} ({cargo['errors']} error(s); categories: {cats})"
    if cargo["reason"]:
        note += f"\n{cargo['reason']}"
    lines = [
        f"{e['file'] or '?'}:{e['python_line'] or '?'}  {e['category']}  {e['code'] or ''}  {e['message']}"
        f"{'  (approximate line)' if e['mapped_by'] == 'approximate' else ''}"
        for e in cargo["diagnostics"]
    ]
    return Outcome(doc, code, "\n".join(lines) + ("\n" if lines else ""), note)


def cmd_verify(args: argparse.Namespace) -> Outcome:
    from python2rust.cli import ops
    from python2rust.verify import ladder

    equiv_opts = None
    if args.level == "equiv":
        if not args.run_python:
            raise UsageError(
                "--level equiv EXECUTES your Python module to compare its output with the Rust; "
                "pass --run-python to allow it (nothing is run otherwise)"
            )
        print(RUN_PYTHON_WARNING, file=sys.stderr)  # a safety notice: shown even with --quiet
        equiv_opts = _equiv_options(args)
    entries, modules, own = _modules(args)
    if own is not None and equiv_opts is not None:
        # the equivalence rung loads the Python by path: absolute names resolve from any directory
        root = Path(args.project).resolve()
        modules = [replace(m, name=str(root / m.name)) for m in modules]
    result = ladder.verify_units(modules, args.level, equiv=equiv_opts, **_cargo_kwargs(args))
    if own is not None:  # compiled together with what it needs; judged: the unit's files
        for fl in result["files"]:
            if equiv_opts is not None:
                fl["file"] = Path(fl["file"]).relative_to(Path(args.project).resolve()).as_posix()
        result["files"] = [fl for fl in result["files"] if fl["file"] in own]
        entries = [e for e in entries if e["file"] in own]
    doc, code = ops.verify_doc(entries, result)
    s = doc["summary"]
    lines = []
    for fl in doc["files"]:
        for fn in fl["functions"]:
            lines.append(
                f"{fl['file']}  {fn['function']}  highest={fn['highest_rung'] or 'none'}  "
                + " ".join(f"{k}={v}" for k, v in fn["rungs"].items())
                + (
                    f"  equiv: {fn['equiv']} ({fn['equiv_reason']})"
                    if fn.get("equiv_reason")
                    else ""
                )
            )
    note = (
        f"verify --level {args.level}: {s['functions_total']} function(s), "
        f"check-clean {s['functions_check_clean']}, failing {s['failing_functions']}, "
        f"{s['drift_count']} drift note(s)"
    )
    if args.level == "equiv" and s.get("equivalent_by_rules") is not None:
        note += (
            f"; equivalent by rules {s['equivalent_by_rules']}, "
            f"functionally equivalent (rules + judge) {s['functionally_equivalent']}"
        )
    return Outcome(doc, code, "\n".join(lines) + ("\n" if lines else ""), note)


def cmd_apply(args: argparse.Namespace) -> Outcome:
    from python2rust.agent import apply

    if args.patch is None:
        patch = None
    elif args.patch == "-":
        patch = sys.stdin.read()
    else:
        try:
            patch = Path(args.patch).read_text(encoding="utf-8")
        except OSError as exc:
            raise UsageError(f"cannot read patch {args.patch}: {exc}") from exc
    equiv_opts = None
    if args.run_python:
        print(RUN_PYTHON_WARNING, file=sys.stderr)
        equiv_opts = _equiv_options(args)
    doc, code = apply.apply_patch(
        args.todo_id, patch, paths=args.source, config_path=args.config, project=args.project,
        author=args.author, equiv=equiv_opts, ack_review=args.ack_review,
        require_equiv=args.require_equiv, no_equiv=args.no_equiv,
        allow_constant_body=args.allow_constant_body, unit=args.unit, **_cargo_kwargs(args),
    )  # fmt: skip
    text = (
        f"{doc['status']}: {args.todo_id}" + (f" ({doc['reason']})" if doc["reason"] else "") + "\n"
    )
    return Outcome(doc, code, text, None)


def cmd_contract(args: argparse.Namespace) -> Outcome:
    from python2rust.cli import ops
    from python2rust.report import contract

    if args.generate_inventory_test:
        spec = contract.load_json(args.python)
        rust_text = contract.generate_inventory_test(spec, allowlist_file=args.allowlist_file)
        dest = Path(args.generate_inventory_test)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(rust_text, encoding="utf-8")
        doc = ops.envelope(
            "contract",
            ok=True,
            mode="inventory-test",
            python=args.python,
            out=str(dest),
            allowlist_file=args.allowlist_file,
        )
        return Outcome(doc, EXIT_OK, f"wrote {dest}\n")

    if args.probe_url:
        spec = contract.load_json(args.python)
        res = contract.probe_live_service(
            spec,
            args.probe_url,
            protected_prefixes=tuple(args.protected_prefix),
            timeout=args.timeout,
        )
        code = EXIT_OK if res["ok"] else EXIT_FINDINGS
        doc = ops.envelope("contract", mode="live-probe", **res)
        lines = [
            f"probed {res['probed']} operation(s) at {res['base_url']}: "
            f"{res['unrouted_count']} unrouted, {res['auth_before_422_count']} auth-before-422 violation(s)"
        ]
        for bad in res["auth_before_422"]:
            lines.append(f"  AUTH-BEFORE-422 {bad['operation']} -> {bad['status']}")
        for miss in res["unrouted"]:
            lines.append(f"  UNROUTED {miss['operation']} -> {miss['status'] or miss['error']}")
        return Outcome(doc, code, "\n".join(lines) + "\n")

    if not args.rust:
        raise UsageError(
            "missing RUST_CRATE_OR_OPENAPI.json (or pass --generate-inventory-test / --probe-url)"
        )
    doc, code = contract.contract_doc(
        args.python, args.rust, command=args.rust_openapi_cmd, bin_name=args.bin,
        timeout=args.timeout, strict_422=args.strict_422, ignore_operation_id=args.ignore_operation_id,
    )  # fmt: skip
    s = doc["summary"]
    note = (
        f"contract: {s['findings']} finding(s) ({s['errors']} error(s), {s['warnings']} warning(s))"
    )
    return Outcome(doc, code, doc["markdown"], note)


def cmd_port(args: argparse.Namespace) -> Outcome:
    from python2rust.agent import agents, loop, port

    backend = agents.make_backend(
        args.agent, command=args.agent_cmd, model=args.model, base_url=args.base_url,
        openai_api=args.openai_api, timeout=args.timeout, verbose=args.verbose,
    )  # fmt: skip
    strong = None
    if backend is not None and (args.strong_agent_cmd or args.strong_model):
        strong = agents.make_backend(
            args.agent, command=args.strong_agent_cmd or args.agent_cmd, model=args.strong_model or args.model,
            base_url=args.base_url, openai_api=args.openai_api, timeout=args.timeout, verbose=args.verbose,
        )  # fmt: skip
    if backend is not None:  # always shown, even with --quiet: this is what leaves the machine
        print(
            f"python2rust: --agent {args.agent}: for each failing function, its Python source, the generated "
            "Rust, the compiler errors and signatures of the items it uses are SENT to the agent "
            "(nothing else from the project). Use --agent none for a dry run that prints the tasks instead.",
            file=sys.stderr,
        )

    def run(**scope: Any) -> tuple[dict[str, Any], int]:
        return port.port_project(
            args.paths, args.out, config_path=args.config, project=args.project, backend=backend,
            strong_backend=strong, budget=loop.Budget(args.budget_iters, args.budget_tokens, args.budget_seconds),
            escalate_after=args.escalate_after, patience=args.patience, workers=args.workers,
            offline=args.offline, timeout=args.timeout, target_dir=args.target_dir,
            stdin_filename=args.stdin_filename, fmt=not args.no_fmt, vendor_runtime=args.vendor_runtime,
            **scope,
        )  # fmt: skip

    _need_paths(args)
    if args.unit:
        from python2rust.workflow import project, state

        root, plan, unit = state.unit_scope_args(args.project, args.unit)
        with project.open_unit(root, plan, unit) as scope:
            doc, code = run(sources=scope.sources, only=scope.own)
    else:
        doc, code = run()
    t = doc["totals"]
    lines = []
    for r in doc["rounds"]:
        lines.append(
            f"round {r['round']}: errors {r['errors_before']} -> {r['errors_after']}, "
            f"failing {r['failing_before']} -> {r['failing_after']}, fixed {r['fixed'] or '{}'}, {r['tokens']} tokens"
        )
    for task in doc["tasks"]:
        lines.append(json.dumps(task, ensure_ascii=False))
    note = (
        f"port {doc['status']}: {t['functions_failing']} failing function(s), {t['compile_errors']} compile error(s), "
        f"{t['todos_left']} todo(s) left, {t['cargo_checks']} cargo check(s), {t['tokens']} tokens"
    )
    if doc["dry_run"] and doc["tasks"]:
        note += f"\n{len(doc['tasks'])} task(s) listed on stdout WOULD be sent with --agent; nothing was sent"
    return Outcome(doc, code, "\n".join(lines) + ("\n" if lines else ""), note)


def cmd_explain(args: argparse.Namespace) -> Outcome:
    from python2rust.report import explain

    doc = explain.explain_doc(args.code)
    return Outcome(doc, EXIT_OK, explain.explain_text(doc))


def cmd_explain_lint(args: argparse.Namespace) -> Outcome:
    from python2rust.cli import ops
    from python2rust.verify import lints

    info = lints.explain_lint(args.lint, run_clippy=not args.no_clippy)
    doc = ops.envelope("explain-lint", ok=info["known"], **info)
    lines = [
        f"{info['lint']} ({info['group'] or 'unknown'}): {info['summary']}",
        f"  application profile: {info['profiles']['application']}",
        f"  library profile:     {info['profiles']['library']}",
        f"  why: {info['why']}",
        f"  fix: {info['fix']}",
    ]
    return Outcome(doc, EXIT_OK if info["known"] else EXIT_FINDINGS, "\n".join(lines) + "\n")


def cmd_review(args: argparse.Namespace) -> Outcome:
    from python2rust.agent import idiom_review
    from python2rust.cli import ops
    from python2rust.verify import lints

    report = idiom_review.review_paths(args.paths, profile=args.profile)
    ratchet = lints.count_lint_hits(Path(args.lint_ratchet)) if args.lint_ratchet else None
    ok = report["finding_count"] == 0
    doc = ops.envelope("review", ok=ok, **report, lint_ratchet=ratchet)
    lines = [
        f"[{f['severity'].upper()}] {f['rule']} {f['file']}:{f['line']}  {f['message']}\n  fix: {f['fix']}"
        for f in report["findings"]
    ]
    if ratchet and ratchet.get("available") and not ratchet.get("error"):
        lines.append(
            "lint-ratchet ready to enable (0 hits): "
            + (", ".join(ratchet["ready_to_enable"]) or "none")
        )
    note = (
        f"review ({args.profile}): {report['files_scanned']} file(s), "
        f"{report['finding_count']} finding(s) "
        f"(critical={report['by_severity']['critical']}, high={report['by_severity']['high']}, "
        f"medium={report['by_severity']['medium']}, low={report['by_severity']['low']})"
    )
    return Outcome(
        doc, EXIT_OK if ok else EXIT_FINDINGS, "\n".join(lines) + ("\n" if lines else ""), note
    )


def cmd_layers(args: argparse.Namespace) -> Outcome:
    from python2rust.cli import ops
    from python2rust.verify import layers

    res = layers.check_layers(
        Path(args.path),
        baseline_path=Path(args.baseline) if args.baseline else None,
        update=args.update,
        max_total=args.max,
        r1_allow=set(args.allow),
    )
    doc = ops.envelope("layers", **res)
    t = res["totals"]
    lines = [f"layers: R1={t['r1']} R2={t['r2']} R4={t['r4']} (total {res['total_hits']})"]
    lines += [f"  FAIL {p['message']}" for p in res["problems"]]
    return Outcome(doc, EXIT_OK if res["ok"] else EXIT_FINDINGS, "\n".join(lines) + "\n")


def cmd_fallbacks(args: argparse.Namespace) -> Outcome:
    from python2rust.cli import ops
    from python2rust.verify import layers

    res = layers.check_fallbacks(
        Path(args.path),
        pattern=args.pattern or layers.DEFAULT_FALLBACK_PATTERN,
        baseline_path=Path(args.baseline) if args.baseline else None,
        update=args.update,
        max_total=args.max,
    )
    doc = ops.envelope("fallbacks", **res)
    lines = [f"fallbacks: {res['total_sites']} site(s) across {len(res['by_file'])} file(s)"]
    lines += [f"  FAIL {p['message']}" for p in res["problems"]]
    return Outcome(doc, EXIT_OK if res["ok"] else EXIT_FINDINGS, "\n".join(lines) + "\n")


def cmd_scaffold(args: argparse.Namespace) -> Outcome:
    from python2rust.cli import ops
    from python2rust.workflow import scaffold

    res = scaffold.scaffold_fastapi(
        Path(args.out),
        args.name,
        lint_profile=args.lint_profile,
        front_door=args.front_door,
        force=args.force,
    )
    doc = ops.envelope("scaffold", template=args.template, **res)
    extra = " (+ front-door proxy)" if args.front_door else ""
    text = f"scaffolded {args.template} workspace `{args.name}`{extra} in {res['out_dir']} ({len(res['files'])} files)\n"
    return Outcome(doc, EXIT_OK, text)


def cmd_rules(args: argparse.Namespace) -> Outcome:
    from python2rust.cli import ops
    from python2rust.workflow import rules

    changed = None
    if args.action == "add":
        if not args.value:
            raise UsageError("`rules add` requires rule text")
        changed = rules.add_rule(args.project, args.value, scope=args.scope)
    elif args.action == "rm":
        if not args.value:
            raise UsageError("`rules rm` requires a rule ID (e.g. R001)")
        changed = rules.remove_rule(args.project, args.value)
    all_rules = rules.load_rules(args.project, config_path=args.config)
    payload = rules.rules_doc(args.action, all_rules, project=args.project, changed=changed)
    doc = ops.envelope("rules", ok=True, **payload)
    lines = [f"{r.id} [{r.scope}] ({r.source}): {r.text}" for r in all_rules] or ["(no rules)"]
    return Outcome(doc, EXIT_OK, "\n".join(lines) + "\n")


def cmd_record(args: argparse.Namespace) -> Outcome:
    import shlex

    from python2rust.cli import ops
    from python2rust.verify import replay

    cases: list[dict[str, Any]] = []
    if args.openapi:
        spec_path = Path(args.openapi)
        if not spec_path.is_file():
            raise UsageError(f"OpenAPI file not found: {spec_path}")
        cases.extend(
            replay.seed_http_cases_from_openapi(json.loads(spec_path.read_text(encoding="utf-8")))
        )
    if args.inputs:
        cases.extend(replay.load_input_cases(Path(args.inputs)))
    cmd_argv = shlex.split(args.cmd) if args.cmd else None
    res = replay.record_cases(
        Path(args.out),
        kind=args.kind,
        cases=cases,
        url=args.url,
        cmd=cmd_argv,
        runs=args.runs,
        timeout=args.timeout,
        side_effect_cmd=args.side_effect_cmd,
    )
    doc = ops.envelope("record", ok=True, **res)
    text = (
        f"recorded {res['cases_recorded']} {res['kind']} case(s) into {res['out_dir']} "
        f"({res['volatile_cases']} with 2x-run nondeterminism)\n"
    )
    return Outcome(doc, EXIT_OK, text)


def cmd_replay(args: argparse.Namespace) -> Outcome:
    import shlex

    from python2rust.cli import ops
    from python2rust.verify import replay

    cmd_argv = shlex.split(args.cmd) if args.cmd else None
    res = replay.replay_cases(
        Path(args.cases_dir),
        url=args.url,
        cmd=cmd_argv,
        parity=args.parity,
        normalizers=args.normalize,
        float_tolerance=args.float_tolerance,
        pinned_headers=args.pin_header,
        case_name=args.case_name,
        timeout=args.timeout,
        side_effect_cmd=args.side_effect_cmd,
        report_out=Path(args.report_out) if args.report_out else None,
        page=args.page,
        page_size=args.page_size,
    )
    doc = ops.envelope("replay", **res)
    t = res["totals"]
    note = (
        f"replay ({args.parity}): {t['passed']}/{t['total']} passed ({t['pass_pct']}%), "
        f"{t['failed']} failed"
    )
    return Outcome(doc, EXIT_OK if res["ok"] else EXIT_FINDINGS, res["markdown"], note)


def cmd_go(args: argparse.Namespace) -> Outcome:
    import shlex

    from python2rust.agent import agents, hybrid, loop
    from python2rust.cli import inputs

    if args.unit and args.paths:
        raise UsageError("--unit takes no PATH arguments")
    if not args.unit and not args.paths:
        raise UsageError("pass at least one PATH or --unit UNIT")
    if args.run_python:
        print(RUN_PYTHON_WARNING, file=sys.stderr)

    backend = agents.make_backend(
        args.agent,
        command=args.agent_cmd,
        model=args.model,
        base_url=args.base_url,
        openai_api=args.openai_api,
        verbose=args.verbose,
    )
    strong = (
        agents.make_backend(
            args.agent,
            command=args.strong_agent_cmd or args.agent_cmd,
            model=args.strong_model or args.model,
            base_url=args.base_url,
            openai_api=args.openai_api,
            verbose=args.verbose,
        )
        if (args.strong_model or args.strong_agent_cmd) and args.agent != "none"
        else None
    )
    opts = hybrid.HybridOptions(
        parity=args.parity,
        cleanup=args.cleanup,
        review_profile=args.review_profile,
        run_python=args.run_python,
        replay_dir=Path(args.replay_dir) if args.replay_dir else None,
        replay_url=args.replay_url,
        replay_cmd=shlex.split(args.replay_cmd) if args.replay_cmd else None,
        replay_normalizers=tuple(args.normalize),
        float_tolerance=args.float_tolerance,
        side_effect_cmd=args.side_effect_cmd,
        budget=loop.Budget(
            iterations=args.budget_iters, tokens=args.budget_tokens, seconds=args.budget_seconds
        ),
        escalate_after=args.escalate_after,
        patience=args.patience,
        workers=args.workers,
        offline=args.offline,
        timeout=args.timeout,
        target_dir=args.target_dir,
        fmt=not args.no_fmt,
        vendor_runtime=args.vendor_runtime,
    )
    if args.unit:
        from python2rust.workflow import project, state

        root, plan, unit = state.unit_scope_args(args.project, args.unit)
        with project.open_unit(root, plan, unit) as scope:
            doc, code = hybrid.run_hybrid_loop(
                args.paths,
                args.out,
                config_path=args.config,
                project=args.project,
                backend=backend,
                strong_backend=strong,
                options=opts,
                sources=scope.sources,
                only=scope.own,
            )
    else:
        doc, code = hybrid.run_hybrid_loop(
            args.paths,
            args.out,
            config_path=args.config,
            project=args.project,
            backend=backend,
            strong_backend=strong,
            options=opts,
            sources=inputs.collect(args.paths),
            only=None,
        )
    lev = doc["leverage"]
    text = (
        f"go ({doc['status']}, parity={doc['parity']}): "
        f"{lev['mechanical_lines']} mechanical lines ({lev['mechanical_pct']}% zero-token), "
        f"{lev['ai_touched_functions']} AI-touched fn(s) ({lev['ai_touched_lines']} lines), "
        f"{lev['total_tokens']} token(s)\n"
    )
    return Outcome(doc, code, text)


def cmd_obligations(args: argparse.Namespace) -> Outcome:
    from python2rust.cli import ops
    from python2rust.verify import obligations

    if args.action == "waive":
        if not args.obligation_id:
            raise UsageError("`obligations waive` requires an obligation ID")
        entry = obligations.waive_obligation(
            args.project, args.obligation_id, reason=args.reason or "", by=args.by or ""
        )
        doc = ops.envelope("obligations", ok=True, action="waive", entry=entry)
        return Outcome(doc, EXIT_OK, f"waived {entry['id']} (by {entry['by']})\n")
    if args.action == "attest":
        if not args.obligation_id:
            raise UsageError("`obligations attest` requires an obligation ID")
        entry = obligations.attest_obligation(
            args.project, args.obligation_id, evidence=args.evidence or "", by=args.by or ""
        )
        doc = ops.envelope("obligations", ok=True, action="attest", entry=entry)
        return Outcome(doc, EXIT_OK, f"attested {entry['id']} (by {entry['by']})\n")
    res = obligations.check_obligations(
        args.project,
        openapi=Path(args.openapi) if args.openapi else None,
        replay_dir=Path(args.replay_dir) if args.replay_dir else None,
        rust_dir=Path(args.rust_dir) if args.rust_dir else None,
        review_profile=args.review_profile,
    )
    doc = ops.envelope("obligations", action=args.action, **res)
    lines = [
        f"[{item['status'].upper()}] {item['id']} — {item['description']} ({item['detail']})"
        for item in res["obligations"]
    ] or ["(no obligations configured; pass --openapi, --replay-dir, or --rust-dir)"]
    code = EXIT_OK if (args.action == "list" or res["ok"]) else EXIT_FINDINGS
    return Outcome(doc, code, "\n".join(lines) + "\n")


def cmd_coverage(args: argparse.Namespace) -> Outcome:
    from python2rust.cli import ops
    from python2rust.verify import ladder

    sources, entries, _ = _translate_entries(args)
    result = None
    if args.level != "none":
        modules = ops.modules_for(sources, entries)
        result = ladder.verify_units(modules, args.level, **_cargo_kwargs(args))
    doc, code = ops.coverage_doc(entries, result)
    t = doc["totals"]
    clean = (
        "not verified"
        if t["functions_check_clean"] is None
        else f"{t['functions_check_clean']}/{t['functions_total']} check-clean"
    )
    return Outcome(doc, code, doc["markdown"], f"{clean}, {t['todo_count']} open TODO(s)")


def cmd_eval(args: argparse.Namespace) -> Outcome:
    from python2rust.report import corpus

    doc, code = corpus.eval_corpus(
        args.corpus,
        level=args.level,
        config_path=args.config,
        baseline=args.baseline,
        run_py2many_baseline=args.run_py2many,
        py2many_cmd=args.py2many_cmd,
        **_cargo_kwargs(args),
    )
    m = doc["metrics"]
    note = f"{m['functions_total']} function(s), check-clean {m['functions_check_clean_pct']}%, {m['todos_per_100_lines']} TODOs/100 lines"
    if doc["expectations_failed"]:
        note += "\nexpectations failed: " + "; ".join(doc["expectations_failed"])
    return Outcome(doc, code, doc["markdown"], note)


def cmd_constructs(args: argparse.Namespace) -> Outcome:
    from python2rust.report import constructs

    doc = constructs.constructs_doc()
    return Outcome(doc, EXIT_OK, constructs.constructs_text(doc))


def cmd_schema(args: argparse.Namespace) -> Outcome:
    from python2rust.cli import ops
    from python2rust.report.schemas import SCHEMAS

    if args.name is None:
        doc = ops.envelope("schema", schemas=sorted(SCHEMAS), exit_codes=EXIT_CODES)
        return Outcome(doc, EXIT_OK, "\n".join(doc["schemas"]) + "\n")
    if args.name not in SCHEMAS:
        raise UsageError(f"unknown schema {args.name!r}; known: {', '.join(sorted(SCHEMAS))}")
    return Outcome(SCHEMAS[args.name], EXIT_OK, json.dumps(SCHEMAS[args.name], indent=2) + "\n")


def skill_text() -> str:
    from importlib.resources import files

    return files("python2rust").joinpath("skill/SKILL.md").read_text(encoding="utf-8")


def cmd_skill(args: argparse.Namespace) -> Outcome:
    from python2rust.cli import ops

    text = skill_text()
    return Outcome(ops.envelope("skill", name="python2rust", text=text), EXIT_OK, text)


def cmd_doctor(args: argparse.Namespace) -> Outcome:
    from python2rust.cli import doctor

    doc, code = doctor.doctor_doc(args.config)
    text = "".join(f"{c['status']:<5}{c['name']:<9}{c['detail']}\n" for c in doc["checks"])
    return Outcome(doc, code, text)


def cmd_mcp(args: argparse.Namespace) -> Outcome:
    import importlib.util

    from python2rust._core import get_core

    get_core()  # no core: refuse to start (exit 3) instead of failing on every tool call
    if importlib.util.find_spec("mcp") is None:
        raise InternalError(
            "the MCP SDK is not installed; run: pip install 'python2rust[mcp]'",
            kind="missing_dependency",
        )
    from python2rust.server.mcp_server import serve

    serve(
        args.root,
        allow_compile=args.allow_compile,
        allow_build_scripts=args.allow_build_scripts,
        allow_unsandboxed_compile=args.allow_unsandboxed_compile,
        allow_unvetted_deps=args.allow_unvetted_deps,
    )
    return Outcome({}, EXIT_OK)


# --- entry point --------------------------------------------------------------------------------


def _emit(out: Outcome, args: argparse.Namespace) -> None:
    if args.json:
        sys.stdout.write(json.dumps(out.doc, indent=2, ensure_ascii=False) + "\n")
    elif out.text:
        sys.stdout.write(out.text)
    if out.note and not args.quiet:
        print(out.note, file=sys.stderr)


def _fail(kind: str, message: str, code: int, as_json: bool, quiet: bool) -> int:
    from python2rust.cli.ops import error_doc

    if as_json:
        sys.stdout.write(json.dumps(error_doc(kind, message), indent=2) + "\n")
    if not quiet or not as_json:
        print(f"python2rust: error: {message}", file=sys.stderr)
    return code


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    for stream in (sys.stdout, sys.stderr):
        if reconfigure := getattr(stream, "reconfigure", None):
            reconfigure(encoding="utf-8")
    as_json, quiet = "--json" in argv, "--quiet" in argv or "-q" in argv
    try:
        parser = build_parser()
        args = parser.parse_args(argv)
        if not getattr(args, "func", None):
            parser.print_help(sys.stderr)
            raise UsageError("no command given")
        as_json, quiet = args.json, args.quiet
        if getattr(args, "allow_unvetted_deps", False):
            from python2rust.verify import check

            check.ALLOW_UNVETTED_DEFAULT = (
                True  # every --deps-from read in this run is accepted as is
            )
        if args.command != "mcp" and hasattr(args, "allow_unsandboxed_compile"):
            from python2rust.verify import sandbox

            sandbox.configure_cli(args.allow_unsandboxed_compile)  # every cargo run is confined
        out = args.func(args)
        if args.command != "mcp":
            _emit(out, args)
        return out.code
    except UsageError as exc:
        return _fail("usage", str(exc), EXIT_USAGE, as_json, quiet)
    except RustSideError as exc:
        return _fail("rust_openapi", str(exc), EXIT_COMPILE, as_json, quiet)
    except InternalError as exc:
        return _fail(exc.kind, str(exc), EXIT_INTERNAL, as_json, quiet)
    except BrokenPipeError:
        # the reader went away before the output was complete: that is a failure, not success
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return EXIT_FINDINGS
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        if not quiet:
            traceback.print_exc()
        return _fail("internal", f"{type(exc).__name__}: {exc}", EXIT_INTERNAL, as_json, True)


if __name__ == "__main__":
    sys.exit(main())
