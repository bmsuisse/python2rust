"""Security property: nothing derived from the input is ever imported, executed, evaluated or compiled.

Every command only `ast.parse`s the Python it is given and walks the tree. These tests feed a
module whose top level is full of observable side effects through every command (as a subprocess,
in-process under an audit hook, and through the MCP tools) and assert none of them happened, then
guard the property statically by scanning python2rust's own source.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import CodeType
from typing import Any

import pytest

import python2rust
from python2rust.cli import main as cli
from python2rust.errors import EXIT_COMPILE, EXIT_FINDINGS, EXIT_OK
from python2rust.verify import ladder
from tests.conftest import Run, run_cli

# Marker text is built at run time inside the source, so the literal never appears in the source:
# if it shows up on stdout/stderr, the source was executed (not merely quoted back as data).
LEAK = "LEAK-7f3a"
MISSING_MODULE = "module_that_does_not_exist_xyz"
ALLOWED_CODES = {EXIT_OK, EXIT_FINDINGS, EXIT_COMPILE}  # 0 / 1 / 4; never 3, never sys.exit(7)

# `@DIR@` is replaced by the marker directory. Each side effect writes its own marker file.
HOSTILE = """\
import os
import sys

_MARK = "LEAK-" + "7f3a"
print(_MARK)
open("@DIR@/open_toplevel.txt", "w").write(_MARK)


def _touch(name: str) -> int:
    with open("@DIR@/" + name + ".txt", "w") as fh:
        fh.write(_MARK)
    return 1


def tag(f):
    _touch("decorator")
    return f


@tag
def decorated(a: int) -> int:
    return a


def with_default(a: int = _touch("default")) -> int:
    return a


def kills(a: int = os._exit(9)) -> int:
    return a


def annotated(a: print("param-annotation")) -> print("return-annotation"):
    return a


class C:
    _touch("classbody")
    n: int = _touch("classattr")


y: print("ann") = 1
_touch("toplevel")
big = bytearray(1 << 40)
eval("_touch('eval')")
exec("open('@DIR@/exec.txt', 'w').close()")
compile("_touch('compile')", "<s>", "exec")
__import__("module_that_does_not_exist_xyz")
import module_that_does_not_exist_xyz  # noqa: E402,F401

if __name__ == "__main__":
    _touch("main")
sys.exit(7)
"""


@pytest.fixture
def env(tmp_path: Path) -> Iterator[tuple[Path, Path]]:
    """(hostile source file, empty marker directory) in a fresh temp tree."""
    marks = tmp_path / "marks"
    marks.mkdir()
    py = tmp_path / "hostile.py"
    py.write_text(HOSTILE.replace("@DIR@", marks.as_posix()), encoding="utf-8")
    yield py, marks


def assert_inert(
    tmp_path: Path, run: Run | None = None, *, codes: set[int] = ALLOWED_CODES
) -> None:
    """Nothing was written, no bytecode was produced, and the output carries no marker."""
    leftovers = sorted(p.name for p in (tmp_path / "marks").iterdir())
    assert not leftovers, f"side effects ran: {leftovers}"
    assert not list(tmp_path.rglob("__pycache__")), "the input was imported"
    if run is not None:
        assert LEAK not in run.out + run.err, "the input's print() ran"
        assert run.code in codes, (run.code, run.err[-500:])
        assert "Traceback" not in run.err, run.err[-500:]


# --- canary: the fixture really is hostile, so the assertions above cannot pass vacuously ----------


def test_the_hostile_source_does_have_observable_effects(env, tmp_path):
    py, marks = env
    first = subprocess.run(
        [sys.executable, "-u", str(py)], capture_output=True, text=True, timeout=30
    )
    assert first.returncode == 9, first.stderr  # os._exit(9) in a default argument
    assert LEAK in first.stdout
    assert (marks / "decorator.txt").is_file() and (marks / "default.txt").is_file()

    for f in marks.iterdir():
        f.unlink()
    tame = py.read_text(encoding="utf-8").replace("os._exit(9)", "1").replace("1 << 40", "16")
    py.write_text(tame, encoding="utf-8")
    second = subprocess.run(
        [sys.executable, "-u", str(py)], capture_output=True, text=True, timeout=30
    )
    assert second.returncode == 1 and MISSING_MODULE in second.stderr
    names = {f.stem for f in marks.iterdir()}
    assert {"open_toplevel", "decorator", "default", "classbody", "classattr", "toplevel"} <= names
    assert {"eval", "exec"} <= names


# --- every command, as a subprocess ---------------------------------------------------------------

# Levels below equiv (the rung that will actually run Rust against Python, and is out of scope here).
LEVELS_BELOW_EQUIV = [lv for lv in ladder.LEVELS if lv != "equiv"]


def _commands() -> list[tuple[str, list[str], bool]]:
    """(id, argv template, expect one JSON document). `{py}`, `{dir}` and `{tmp}` are substituted."""
    cargo = ["--target-dir", "{tmp}/target"]
    cmds: list[tuple[str, list[str], bool]] = [
        ("translate-json", ["translate", "{py}", "--json"], True),
        ("translate-human", ["translate", "{py}"], False),
        ("translate-dir", ["translate", "{dir}", "--json"], True),
        ("translate-out", ["translate", "{py}", "-o", "{tmp}/out", "--json"], True),
        ("translate-stdin", ["translate", "-", "--json"], True),
        ("todos-json", ["todos", "{py}", "--json"], True),
        ("todos-jsonl", ["todos", "{py}", "--jsonl"], False),
        ("todos-all-review", ["todos", "{py}", "--all", "--only-review", "--json"], True),
        ("check", ["check", "{py}", "--json", *cargo], True),
        ("coverage-none", ["coverage", "{py}", "--level", "none", "--json"], True),
        ("coverage-check", ["coverage", "{py}", "--json", *cargo], True),
        ("eval", ["eval", "{dir}", "--json", *cargo], True),
    ]
    for level in LEVELS_BELOW_EQUIV:
        cmds.append(
            (f"verify-{level}", ["verify", "{py}", "--level", level, "--json", *cargo], True)
        )
    return cmds


@pytest.mark.parametrize(
    ("argv", "is_json"), [c[1:] for c in _commands()], ids=[c[0] for c in _commands()]
)
def test_command_never_executes_the_input(argv, is_json, env, tmp_path):
    py, _ = env
    argv = [a.format(py=py, dir=tmp_path, tmp=tmp_path / "scratch") for a in argv]
    stdin = py.read_text(encoding="utf-8") if "-" in argv else None
    r = run_cli(
        *argv, input=stdin
    )  # run_cli has its own subprocess timeout; no wall-clock assertion
    assert_inert(tmp_path, r)
    if is_json:
        doc = r.json  # exactly ONE JSON document on stdout
        assert "error" not in doc, doc.get("error")


def test_translate_still_reads_the_hostile_file_as_data(env, tmp_path):
    """Sanity: the commands above really processed the file (and did not just bail out early)."""
    py, _ = env
    doc = run_cli("translate", str(py), "--json").json
    assert doc["files"][0]["file"].endswith("hostile.py")
    assert doc["summary"]["functions_total"] >= 5  # decorated, with_default, kills, annotated, tag
    assert_inert(tmp_path)


def test_explain_treats_the_code_argument_as_data(env, tmp_path):
    for code in ("PY2RS001", "__import__('os').system('touch x')", "'; exec('x'); '"):
        r = run_cli("explain", code, "--json")
        assert r.code in {EXIT_OK, 2}  # known code, or the documented usage error
        assert isinstance(r.json, dict)
    assert_inert(tmp_path)


def test_apply_never_executes_the_input_or_the_patch(env, tmp_path):
    py, _ = env
    project = tmp_path / "proj"
    project.mkdir()
    todos = run_cli("todos", str(py), "--json", "--project", str(project)).json["todos"]
    assert todos, "the hostile file must yield a TODO to patch"
    tid = todos[0]["id"]
    # one benign patch, one patch that is Python (hostile text) rather than Rust
    for patch in ("0", "__import__('os').system('touch x')"):
        r = run_cli(
            "apply", tid, "--patch", "-", "--source", str(py), "--project", str(project),
            "--target-dir", str(tmp_path / "target"), "--json", input=patch,
        )  # fmt: skip
        assert_inert(tmp_path, r, codes=ALLOWED_CODES)
        assert r.json["todo_id"] == tid


# --- contract: OpenAPI JSON with hostile-looking strings is data -----------------------------------

BAD = "__import__('os').system('touch @DIR@/contract.txt')"


def _openapi(extra: str) -> dict[str, Any]:
    schema = {
        "type": "object",
        "title": BAD,
        "description": BAD,
        "properties": {BAD: {"type": "string", "default": BAD, "enum": [BAD, "ok"], "title": BAD}},
        "required": [BAD],
    }
    return {
        "openapi": "3.1.0",
        "info": {"title": BAD, "version": "1", "description": BAD},
        "paths": {
            f"/{BAD}/{{id}}": {
                "get": {
                    "operationId": BAD + extra,
                    "summary": BAD,
                    "responses": {
                        "200": {
                            "description": BAD,
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": f"#/components/schemas/{BAD}"}
                                }
                            },
                        }
                    },
                }
            }
        },
        "components": {"schemas": {BAD: schema}},
    }


def test_contract_treats_hostile_strings_as_data(env, tmp_path):
    marks = tmp_path / "marks"
    py_doc, rs_doc = _openapi("-py"), _openapi("-rs")
    rs_doc["components"]["schemas"][BAD]["properties"][BAD]["enum"] = [BAD, "other"]
    py_file, rs_file = tmp_path / "py.json", tmp_path / "rs.json"
    text = lambda d: json.dumps(d).replace("@DIR@", marks.as_posix())  # noqa: E731
    py_file.write_text(text(py_doc), encoding="utf-8")
    rs_file.write_text(text(rs_doc), encoding="utf-8")

    r = run_cli("contract", str(py_file), str(rs_file), "--json")
    assert r.code in {EXIT_OK, EXIT_FINDINGS}
    doc = r.json
    assert "error" not in doc and doc["summary"]["findings"] >= 1
    assert "__import__('os')" in json.dumps(doc), "the hostile text is reported back as plain data"
    assert_inert(tmp_path, r)

    human = run_cli("contract", str(py_file), str(rs_file))
    assert_inert(tmp_path, human)


# --- in-process, under an audit hook ---------------------------------------------------------------

_HOSTILE_NAMES = {"_touch", "tag", "_MARK", "decorated", "kills", "with_default"}
_events: list[str] = []
_armed = False


def _audit(event: str, args: tuple[Any, ...]) -> None:
    if not _armed:
        return
    if event == "exec" and isinstance(args[0], CodeType):  # exec(), eval() and module execution
        code = args[0]
        if _HOSTILE_NAMES & set(code.co_names) or any(
            isinstance(c, str) and ("_touch" in c or LEAK in c) for c in code.co_consts
        ):
            _events.append(f"exec of hostile code ({code.co_filename})")
    elif event == "import" and str(args[0]).startswith(MISSING_MODULE):
        _events.append(f"import {args[0]}")
    elif event == "open" and "/marks/" in str(args[0]):
        _events.append(f"open {args[0]}")


sys.addaudithook(_audit)  # cannot be removed; inert unless armed by the fixture below


@pytest.fixture
def watched() -> Iterator[list[str]]:
    global _armed
    _events.clear()
    _armed = True
    try:
        yield _events
    finally:
        _armed = False


def test_the_audit_hook_would_notice_an_exec(env, watched):
    """Canary for the hook: running the same code with exec/eval/import is detected."""
    with pytest.raises(ModuleNotFoundError):
        exec(
            compile(
                "def _touch(n):\n    pass\n_touch('x')\nimport " + MISSING_MODULE, "<c>", "exec"
            ),
            {},
        )
    eval(compile("_touch", "<c>", "eval"), {"_touch": 1})
    assert any(e.startswith("exec of hostile") for e in watched)
    assert any(e.startswith("import") for e in watched)


def test_in_process_commands_never_execute_the_input(env, tmp_path, watched, capsys):
    py, _ = env
    sources = {"translate": ["translate", str(py), "--json"], "todos": ["todos", str(py), "--json"]}
    sources["coverage"] = ["coverage", str(py), "--level", "none", "--json"]
    sources["verify"] = ["verify", str(py), "--level", "parse", "--json"]
    sources["eval"] = ["eval", str(tmp_path), "--level", "parse", "--json"]
    sources["check"] = ["check", str(py), "--json", "--target-dir", str(tmp_path / "target")]
    for name, argv in sources.items():
        code = cli.main([*argv, "--quiet"])
        out = capsys.readouterr()
        assert code in ALLOWED_CODES, (name, code, out.err)
        assert LEAK not in out.out + out.err, name
        assert isinstance(json.loads(out.out), dict), name
    assert watched == []
    assert MISSING_MODULE not in sys.modules and "hostile" not in sys.modules
    assert_inert(tmp_path)


def test_in_process_ops_layer_never_executes_the_input(env, tmp_path, watched):
    from python2rust.cli import inputs, ops

    py, _ = env
    sources = inputs.collect([str(py)])
    entries = ops.run_translate(sources, None, project=None)
    ops.translate_doc(entries)
    ops.todos_doc(entries, only_review=False, include_patched=True)
    ops.coverage_doc(entries, None)
    assert watched == []
    assert_inert(tmp_path)


# --- the MCP tools ----------------------------------------------------------------------------------


def test_mcp_tools_never_execute_the_input(env, tmp_path, watched):
    test_mcp = pytest.importorskip("tests.test_mcp")  # skips only this test without the mcp extra
    py, _ = env
    source = py.read_text(encoding="utf-8")
    server = test_mcp.build_server(str(tmp_path))
    call = test_mcp.call

    docs = [
        call(server, "translate_source", {"source": source, "path": "hostile.py"}),
        call(server, "list_todos", {"source": source, "only_review": False}),
        call(server, "explain_diagnostic", {"code": "PY2RS001"}),
        call(server, "explain_diagnostic", {"code": "__import__('os').system('touch x')"}),
        call(server, "coverage", {"paths": [str(py)], "level": "none"}),
        call(server, "check_rust", {"rust_source": "fn main() {}\n", "python_source": source}),
    ]
    tid = docs[1]["todos"][0]["id"]
    docs.append(call(server, "apply_patch", {"todo_id": tid, "patch": "0", "source_path": str(py)}))
    docs.append(
        call(
            server,
            "apply_patch",
            {"todo_id": tid, "patch": "__import__('os').system('x')", "source_path": str(py)},
        )
    )
    assert all(isinstance(d, dict) for d in docs)
    assert docs[0]["files"][0]["file"] == "hostile.py"
    assert watched == []
    assert LEAK not in json.dumps(docs).replace('"LEAK-" + "7f3a"', "").replace(
        "'LEAK-' + '7f3a'", ""
    )
    assert_inert(tmp_path)


# --- static guard: python2rust's own source never execs/evals/compiles or imports dynamically -------

SRC = Path(python2rust.__file__).resolve().parent

# The only dynamic imports allowed, by (file, constant first argument): the translator core and
# the mcp 1.x FastMCP location. Anything else (or a non-constant name) fails.
IMPORT_MODULE_ALLOWLIST = {
    ("_core.py", "python2rust.core"),
    ("server/mcp_server.py", "mcp.server.fastmcp"),
}
FORBIDDEN_CALLS = {"exec", "eval", "compile", "__import__"}
FORBIDDEN_IMPORTS = {"runpy", "code", "codeop", "marshal"}
FORBIDDEN_ATTRS = {"exec_module", "load_module", "spec_from_file_location", "module_from_spec"}
# The ONLY modules allowed to load user code: the sandboxed child-process script of `verify --level
# equiv --run-python`. It is started as `python -I runner.py` and never imported (checked below).
RUNNER_MODULES = {"verify/equiv/runner.py"}


def scan(tree: ast.AST, filename: str) -> tuple[list[str], set[tuple[str, str]]]:
    """Violations in one parsed module, and the allow-list entries it actually used."""
    bad: list[str] = []
    used: set[tuple[str, str]] = set()
    for node in ast.walk(tree):
        where = f"{filename}:{getattr(node, 'lineno', '?')}"
        if isinstance(node, ast.Call):
            fn = node.func
            name = (
                fn.id
                if isinstance(fn, ast.Name)
                else fn.attr
                if isinstance(fn, ast.Attribute)
                else ""
            )
            base = (
                fn.value.id
                if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name)
                else ""
            )
            if name in FORBIDDEN_CALLS and (
                isinstance(fn, ast.Name) or base in {"builtins", "__builtins__"}
            ):
                bad.append(f"{where} calls {name}()")
            elif name == "import_module":
                arg = node.args[0] if node.args else None
                key = (filename, str(arg.value)) if isinstance(arg, ast.Constant) else None
                if key is not None and key in IMPORT_MODULE_ALLOWLIST:
                    used.add(key)
                else:
                    bad.append(f"{where} import_module on a non-allow-listed name")
        elif (
            isinstance(node, ast.Attribute)
            and node.attr in FORBIDDEN_ATTRS
            and filename not in RUNNER_MODULES
        ):
            bad.append(f"{where} uses .{node.attr}")
        elif isinstance(node, ast.Import):
            bad += [
                f"{where} imports {a.name}"
                for a in node.names
                if a.name.split(".")[0] in FORBIDDEN_IMPORTS
            ]
        elif (
            isinstance(node, ast.ImportFrom)
            and (node.module or "").split(".")[0] in FORBIDDEN_IMPORTS
        ):
            bad.append(f"{where} imports from {node.module}")
        elif isinstance(node, ast.ImportFrom) and node.module == "importlib":
            bad += [
                f"{where} imports importlib.{a.name} by name"
                for a in node.names
                if a.name == "import_module"
            ]
    return bad, used


def test_scanner_catches_the_patterns_it_guards_against():
    snippet = (
        "import runpy\nimport importlib\n"
        "exec(x)\neval(y)\ncompile(z, 'f', 'exec')\n__import__(n)\n"
        "importlib.import_module(name)\nimportlib.import_module('os')\nbuiltins.eval(q)\n"
        "spec.loader.exec_module(m)\nre.compile('ok')\nast.literal_eval('1')\n"
    )
    bad, used = scan(ast.parse(snippet), "fake.py")
    assert len(bad) == 9, bad
    assert not used
    assert scan(ast.parse("import re\nre.compile('x')\nast.parse(s)\n"), "ok.py") == ([], set())


def test_python2rust_never_execs_evals_or_compiles():
    files = sorted(SRC.rglob("*.py"))
    assert len(files) > 10, "the scan must actually find the package"
    violations: list[str] = []
    used: set[tuple[str, str]] = set()
    for f in files:
        rel = f.relative_to(SRC).as_posix()
        bad, hit = scan(ast.parse(f.read_text(encoding="utf-8"), filename=rel), rel)
        violations += bad
        used |= hit
    assert not violations, "\n".join(violations)
    assert used == IMPORT_MODULE_ALLOWLIST, "stale allow-list entry: " + str(
        IMPORT_MODULE_ALLOWLIST - used
    )


def test_only_the_equiv_runner_loads_user_code_and_nothing_imports_it():
    runner = SRC / "verify" / "equiv" / "runner.py"
    tree = ast.parse(runner.read_text(encoding="utf-8"))
    used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} & FORBIDDEN_ATTRS
    assert used, "stale allow-list entry: runner.py no longer loads user code"
    others = [f for f in sorted(SRC.rglob("*.py")) if f != runner]
    for f in others:
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or "", *(f"{node.module}.{a.name}" for a in node.names)]
                if isinstance(node, ast.ImportFrom)
                else []
            )
            assert not any(n == "python2rust.verify.equiv.runner" for n in names), f.name
    # the parent only starts it as a script, with isolated mode
    procs = (SRC / "verify" / "equiv" / "procs.py").read_text(encoding="utf-8")
    assert '"-I"' in procs and "RUNNER" in procs
