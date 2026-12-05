"""Command-line interface.

Contract (stable, see docs/AGENT_WORKFLOW.md):
  * every command accepts --json: stdout is then exactly one JSON document, nothing else;
    human commentary goes to stderr (silenced by --quiet)
  * exit codes: 0 ok, 1 translated with TODOs/errors (or compile errors), 2 usage, 3 internal
  * never interactive, output order is stable
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

from python2rust import __version__
from python2rust.errors import (
    EXIT_INTERNAL,
    EXIT_OK,
    EXIT_USAGE,
    InternalError,
    UsageError,
)

EPILOG = """\
exit codes: 0 ok | 1 translated with TODOs/errors (or compile errors) | 2 usage error | 3 internal error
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


def _translate_opts(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "paths", nargs="+", metavar="PATH", help="python files, directories, or - for stdin"
    )
    p.add_argument(
        "--config",
        metavar="TOML",
        help="config file: import_map, library_map, type_map, review_patterns",
    )
    p.add_argument(
        "--no-fmt", action="store_true", help="skip rustfmt (when the core supports the switch)"
    )
    p.add_argument(
        "--stdin-filename",
        default="<stdin>.py",
        metavar="NAME",
        help="name used for - in diagnostics",
    )


def build_parser() -> argparse.ArgumentParser:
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
        "translate", cmd_translate, "translate python files to Rust (+ .todo.json and diagnostics)"
    )
    _translate_opts(p)
    p.add_argument(
        "-o", "--out", metavar="DIR", help="write .rs, .todo.json and .diagnostics.json below DIR"
    )
    p.add_argument(
        "--stdout", action="store_true", help="print the Rust to stdout (single input, no --json)"
    )

    p = add(
        "check",
        cmd_check,
        "translate (or take .rs files), compile-check with cargo, report errors by category",
    )
    _translate_opts(p)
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
    p.add_argument("--keep", action="store_true", help="keep the scratch crate and print its path")

    p = add("todos", cmd_todos, "list TODOs as the agent hand-off contract")
    _translate_opts(p)
    p.add_argument(
        "-o", "--out", metavar="DIR", help="also write the Rust files so each todo has a rust_file"
    )
    p.add_argument("--only-review", action="store_true", help="only TODOs flagged needs_review")
    p.add_argument("--jsonl", action="store_true", help="one JSON object per line on stdout")

    p = add("explain", cmd_explain, "explain a diagnostic code: meaning, why, fix, before/after")
    p.add_argument("code", metavar="CODE", help="e.g. PY2RS001")

    p = add("coverage", cmd_coverage, "corpus metrics: functions/models clean, TODOs by construct")
    _translate_opts(p)

    add("constructs", cmd_constructs, "list Python constructs with status and phase")

    p = add("schema", cmd_schema, "print the JSON Schema of a --json output")
    p.add_argument(
        "name",
        nargs="?",
        metavar="NAME",
        help="translate, todos, coverage, check, ... (omit to list)",
    )

    p = add("mcp", cmd_mcp, "run the MCP stdio server (needs the `mcp` extra)")
    p.add_argument(
        "--root", metavar="DIR", default=None, help="paths the tools may read (default: cwd)"
    )

    add("skill", cmd_skill, "print the bundled agent skill (SKILL.md)")

    p = add("doctor", cmd_doctor, "check python, core, rustfmt, cargo, config")
    p.add_argument("--config", metavar="TOML", help="also validate this config file")
    return parser


# --- command handlers ---------------------------------------------------------------------------


def _translate_entries(args: argparse.Namespace) -> tuple[list[Any], list[dict[str, Any]]]:
    from python2rust import inputs, ops

    sources = inputs.collect(args.paths, stdin_filename=args.stdin_filename)
    return sources, ops.run_translate(sources, args.config, fmt=not args.no_fmt)


def _summary_line(doc: dict[str, Any]) -> str:
    s = doc["summary"]
    return (
        f"{s['files']} file(s): {s['files_clean']} clean, {s['files_with_todos']} with TODOs, "
        f"{s['files_failed']} failed; {s['todo_count']} TODO(s), {s['error_count']} error(s), "
        f"{s['warning_count']} warning(s)"
    )


def cmd_translate(args: argparse.Namespace) -> Outcome:
    from python2rust import inputs, ops

    if args.stdout and args.json:
        raise UsageError(
            "--stdout and --json both claim stdout; --json already includes the Rust inline"
        )
    sources, entries = _translate_entries(args)
    if len(sources) > 1 and args.out is None and not args.json:
        raise UsageError("several inputs need -o DIR (or --json, which returns the Rust inline)")
    # Rust goes to stdout for one input unless it is being written to -o (then only with --stdout).
    text = None
    if not args.json and len(sources) == 1 and (args.out is None or args.stdout):
        text = entries[0]["rust"]
    if args.out is not None:
        inputs.check_rel_collisions(sources)
        for src, entry in zip(sources, entries, strict=True):
            ops.write_outputs(entry, src.rel, Path(args.out))
    doc, code = ops.translate_doc(entries)
    for e in entries:
        if e["error"]:
            print(f"error: {e['file']}: {e['error']}", file=sys.stderr)
    return Outcome(doc, code, text, _summary_line(doc))


def cmd_todos(args: argparse.Namespace) -> Outcome:
    from python2rust import inputs, ops

    sources, entries = _translate_entries(args)
    if args.out is not None:
        inputs.check_rel_collisions(sources)
        for src, entry in zip(sources, entries, strict=True):
            ops.write_outputs(entry, src.rel, Path(args.out))
    doc, code = ops.todos_doc(entries, only_review=args.only_review)
    lines = [json.dumps(t, ensure_ascii=False) for t in doc["todos"]]
    human = "\n".join(lines) + ("\n" if lines else "")
    if not args.jsonl:
        human = "".join(
            f"{t['file']}:{t['line']}  {t['id']}  {t['code']}  {t['kind']}"
            f"{'  [needs review]' if t['needs_review'] else ''}\n"
            for t in doc["todos"]
        )
    note = f"{doc['count']} TODO(s)" + (
        " (use --json or --jsonl for the full hand-off objects)" if not args.jsonl else ""
    )
    return Outcome(doc, code, human, note)


def cmd_check(args: argparse.Namespace) -> Outcome:
    from python2rust import check, inputs, ops

    # .rs files are compiled as they are; everything else is translated first.
    sources = inputs.collect(
        args.paths, suffixes=(".py", ".rs"), stdin_filename=args.stdin_filename
    )
    py = [s for s in sources if not s.display.endswith(".rs")]
    rs = [s for s in sources if s.display.endswith(".rs")]
    entries = ops.run_translate(py, args.config, fmt=not args.no_fmt)
    modules = [
        check.CheckModule(s.display, e["rust"], e["todos"], s.text)
        for s, e in zip(py, entries, strict=True)
        if e["rust"]
    ]
    for s in rs:
        if s.text is None:
            raise UsageError(s.read_error or f"cannot read {s.display}")
        modules.append(check.CheckModule(s.display, s.text))
    modules.sort(key=lambda m: m.name)
    cargo = check.run_check(
        modules,
        deps_from=args.deps_from,
        offline=args.offline,
        timeout=args.timeout,
        target_dir=args.target_dir,
        keep=args.keep,
    )
    return _check_outcome(entries, cargo)


def _check_outcome(entries: list[dict[str, Any]], cargo: dict[str, Any]) -> Outcome:
    from python2rust import ops

    doc, code = ops.check_doc(entries, cargo)
    cats = ", ".join(f"{k}={v}" for k, v in cargo["errors_by_category"].items()) or "none"
    note = f"cargo check: {cargo['status']} ({cargo['errors']} error(s); categories: {cats})"
    if cargo["reason"]:
        note += f"\n{cargo['reason']}"
    lines = [
        f"{e['file'] or '?'}:{e['python_line'] or '?'}  {e['category']}  {e['code'] or ''}  {e['message']}"
        for e in cargo["diagnostics"]
    ]
    return Outcome(doc, code, "\n".join(lines) + ("\n" if lines else ""), note)


def cmd_explain(args: argparse.Namespace) -> Outcome:
    from python2rust import explain

    doc = explain.explain_doc(args.code)
    return Outcome(doc, EXIT_OK, explain.explain_text(doc))


def cmd_coverage(args: argparse.Namespace) -> Outcome:
    from python2rust import ops

    _, entries = _translate_entries(args)
    doc, code = ops.coverage_doc(entries)
    t = doc["totals"]
    note = (
        f"{t['functions_clean']}/{t['functions_total']} functions clean, {t['todo_count']} TODO(s)"
    )
    return Outcome(doc, code, doc["markdown"], note)


def cmd_constructs(args: argparse.Namespace) -> Outcome:
    from python2rust import constructs

    doc = constructs.constructs_doc()
    return Outcome(doc, EXIT_OK, constructs.constructs_text(doc))


def cmd_schema(args: argparse.Namespace) -> Outcome:
    from python2rust import ops
    from python2rust.schemas import SCHEMAS

    if args.name is None:
        doc = ops.envelope("schema", schemas=sorted(SCHEMAS))
        return Outcome(doc, EXIT_OK, "\n".join(doc["schemas"]) + "\n")
    if args.name not in SCHEMAS:
        raise UsageError(f"unknown schema {args.name!r}; known: {', '.join(sorted(SCHEMAS))}")
    return Outcome(SCHEMAS[args.name], EXIT_OK, json.dumps(SCHEMAS[args.name], indent=2) + "\n")


def skill_text() -> str:
    from importlib.resources import files

    return files("python2rust").joinpath("skill/SKILL.md").read_text(encoding="utf-8")


def cmd_skill(args: argparse.Namespace) -> Outcome:
    from python2rust import ops

    text = skill_text()
    return Outcome(ops.envelope("skill", name="python2rust", text=text), EXIT_OK, text)


def cmd_doctor(args: argparse.Namespace) -> Outcome:
    from python2rust import doctor

    doc, code = doctor.doctor_doc(args.config)
    text = "".join(f"{c['status']:<5}{c['name']:<9}{c['detail']}\n" for c in doc["checks"])
    return Outcome(doc, code, text)


def cmd_mcp(args: argparse.Namespace) -> Outcome:
    import importlib.util

    if importlib.util.find_spec("mcp") is None:
        raise InternalError("the MCP SDK is not installed; run: pip install 'python2rust[mcp]'")
    from python2rust.mcp_server import serve

    serve(args.root)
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
    from python2rust.ops import error_doc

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
        out = args.func(args)
        if args.command != "mcp":
            _emit(out, args)
        return out.code
    except UsageError as exc:
        return _fail("usage", str(exc), EXIT_USAGE, as_json, quiet)
    except InternalError as exc:
        kind = "missing_dependency" if "not installed" in str(exc) else "internal"
        return _fail(kind, str(exc), EXIT_INTERNAL, as_json, quiet)
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return EXIT_OK
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        if not quiet:
            traceback.print_exc()
        return _fail("internal", f"{type(exc).__name__}: {exc}", EXIT_INTERNAL, as_json, True)


if __name__ == "__main__":
    sys.exit(main())
