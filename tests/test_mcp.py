"""MCP server tests through the SDK's in-memory client (skipped when the `mcp` extra is absent)."""

from __future__ import annotations

import json
import os
import shutil
from contextlib import asynccontextmanager
from typing import Any

import anyio
import pytest

pytest.importorskip("mcp")

from python2rust.server.mcp_server import build_server
from python2rust.verify import sandbox
from tests.conftest import CLEAN, DYNAMIC

# These tests compile through the server's OS sandbox. A machine without one FAILS them (a silent
# fallback would leave the sandbox path untested on exactly the machines that lack it) unless
# PYTHON2RUST_TESTS_ALLOW_UNSANDBOXED=1 says the run is deliberately unsandboxed.
UNSANDBOXED_OK = os.environ.get("PYTHON2RUST_TESTS_ALLOW_UNSANDBOXED") == "1"
COMPILE = {"allow_compile": True, "allow_unsandboxed_compile": UNSANDBOXED_OK}


def test_the_machine_has_a_compile_sandbox_or_the_run_says_it_is_unsandboxed():
    assert sandbox.find() is not None or UNSANDBOXED_OK, (
        "no compile sandbox tool (sandbox-exec on macOS, a working bwrap on Linux): install one, "
        "or set PYTHON2RUST_TESTS_ALLOW_UNSANDBOXED=1 to run these tests unsandboxed on purpose"
    )


TOOLS = {
    "translate_source",
    "list_todos",
    "explain_diagnostic",
    "explain_lint",
    "review_rust",
    "check_layers",
    "list_rules",
    "replay_cases",
    "check_obligations",
    "check_rust",
    "coverage",
    "apply_patch",
    # the agent-first workflow (tests/test_workflow.py)
    "init_questions",
    "init_apply",
    "plan",
    "next_unit",
    "mark_done",
    "status",
}


@asynccontextmanager
async def session(server: Any):
    """Connect an in-process client; works with the mcp 2.x Client and the 1.x memory session."""
    try:
        from mcp.client import Client
    except ImportError:
        import importlib

        memory: Any = importlib.import_module("mcp.shared.memory")  # mcp 1.x
        async with memory.create_connected_server_and_client_session(server._mcp_server) as client:
            yield client
    else:
        async with Client(server) as client:
            yield client


def _doc(result: Any) -> dict[str, Any]:
    assert not getattr(result, "is_error", getattr(result, "isError", False)), result
    return json.loads(result.content[0].text)


def call(server: Any, name: str, args: dict[str, Any]) -> dict[str, Any]:
    async def go() -> dict[str, Any]:
        async with session(server) as client:
            return _doc(await client.call_tool(name, args))

    return anyio.run(go)


@pytest.fixture
def server(tmp_path):
    return build_server(str(tmp_path), **COMPILE)


def test_lists_the_tools_with_llm_facing_descriptions(server):
    async def go():
        async with session(server) as client:
            return (await client.list_tools()).tools

    tools = {t.name: t for t in anyio.run(go)}
    assert set(tools) == TOOLS
    for t in tools.values():
        assert len(t.description or "") > 150, f"{t.name} needs a real description"
    assert "todo" in tools["translate_source"].description.lower()
    assert "needs_review" in tools["list_todos"].description


def test_translate_source_returns_cli_json(server, schema_check):
    doc = call(server, "translate_source", {"source": CLEAN})
    schema_check("translate", doc)
    assert doc["ok"] is True and doc["files"][0]["rust"]


def test_translate_source_with_todos_and_path_label(server, schema_check):
    doc = call(server, "translate_source", {"source": DYNAMIC, "path": "pkg/m.py"})
    schema_check("translate", doc)
    assert doc["ok"] is False and doc["files"][0]["file"] == "pkg/m.py"
    assert doc["files"][0]["todos"]


def test_list_todos(server, schema_check):
    doc = call(server, "list_todos", {"source": DYNAMIC})
    schema_check("todos", doc)
    assert doc["count"] >= 1 and "instruction" in doc["todos"][0]
    assert call(server, "list_todos", {"source": CLEAN})["todos"] == []


def test_explain_diagnostic(server, schema_check):
    from python2rust._core import get_core

    code = sorted(get_core().DIAGNOSTIC_CODES)[0]
    doc = call(server, "explain_diagnostic", {"code": code})
    schema_check("explain", doc)
    assert doc["code"] == code
    err = call(server, "explain_diagnostic", {"code": "PY2RS999"})
    assert err["ok"] is False and err["error"]["kind"] == "usage"


@pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")
def test_check_rust(server, schema_check):
    ok = call(server, "check_rust", {"rust_source": "pub fn f() -> i64 { 1 }\n"})
    schema_check("check", ok)
    assert ok["cargo"]["status"] == "ok" and ok["translation"] is None
    bad = call(server, "check_rust", {"rust_source": "pub fn f() -> String { 1 }\n"})
    assert bad["cargo"]["errors_by_category"] == {"type-mismatch": 1}


def test_coverage_over_paths_below_the_root(tmp_path, schema_check):
    (tmp_path / "a.py").write_text(CLEAN, encoding="utf-8")
    doc = call(build_server(str(tmp_path)), "coverage", {"paths": ["a.py"]})
    schema_check("coverage", doc)
    assert doc["totals"]["files"] == 1


def test_paths_outside_the_root_are_refused(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "secret.py").write_text(CLEAN, encoding="utf-8")
    srv = build_server(str(root))
    res = call(srv, "coverage", {"paths": ["../secret.py"]})
    assert res["ok"] is False and "outside" in res["error"]["message"]
    res = call(srv, "translate_source", {"source": CLEAN, "config_path": "../x.toml"})
    assert res["ok"] is False and "outside" in res["error"]["message"]


def test_stdio_server_starts_and_lists_tools(tmp_path):
    """The real `python2rust mcp` process speaks MCP on stdio (raw JSON-RPC, no SDK client)."""
    import subprocess
    import sys

    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0"},
        },
    }
    msgs = [
        init,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    proc = subprocess.Popen(
        [sys.executable, "-m", "python2rust", "mcp", "--root", str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert proc.stdin and proc.stdout
    try:
        # keep stdin open until the reply arrives: EOF makes the server exit
        proc.stdin.write("".join(json.dumps(m) + "\n" for m in msgs))
        proc.stdin.flush()
        listing = None
        while listing is None:
            line = proc.stdout.readline()
            assert line, "server closed stdout before answering tools/list"
            reply = json.loads(line)
            listing = reply if reply.get("id") == 2 else None
    finally:
        proc.kill()
        proc.wait()
    assert {t["name"] for t in listing["result"]["tools"]} == TOOLS


@pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")
def test_apply_patch_tool_gates_and_stores(tmp_path, schema_check):
    (tmp_path / "m.py").write_text(DYNAMIC, encoding="utf-8")
    srv = build_server(str(tmp_path), **COMPILE)
    tid = call(srv, "list_todos", {"source": DYNAMIC})["todos"][0]["id"]
    rejected = call(srv, "apply_patch", {"todo_id": tid, "patch": "todo!()", "source_path": "m.py"})
    schema_check("apply", rejected)
    assert rejected["status"] == "rejected"
    ok = call(srv, "apply_patch", {"todo_id": tid, "patch": "()", "source_path": "m.py"})
    schema_check("apply", ok)
    assert (
        ok["status"] == "accepted" and (tmp_path / ".python2rust/patches" / f"{tid}.rs").is_file()
    )
    out = call(srv, "apply_patch", {"todo_id": tid, "patch": "()", "source_path": "../x.py"})
    assert out["ok"] is False and "outside" in out["error"]["message"]


def test_coverage_tool_makes_no_check_clean_claim_without_compiling(tmp_path):
    (tmp_path / "a.py").write_text(CLEAN, encoding="utf-8")
    doc = call(build_server(str(tmp_path)), "coverage", {"paths": ["a.py"], "level": "none"})
    assert doc["totals"]["functions_check_clean"] is None


def test_compile_tools_are_off_by_default(tmp_path):
    (tmp_path / "m.py").write_text(DYNAMIC, encoding="utf-8")
    srv = build_server(str(tmp_path))  # default: cargo never runs
    off = call(srv, "check_rust", {"rust_source": "pub fn f() {}"})
    assert off["ok"] is False and "--allow-compile" in off["error"]["message"]
    assert (
        "--allow-compile"
        in call(srv, "apply_patch", {"todo_id": "abc", "patch": "()", "source_path": "m.py"})[
            "error"
        ]["message"]
    )
    assert (
        "--allow-compile"
        in call(srv, "coverage", {"paths": ["m.py"], "level": "check"})["error"]["message"]
    )
    plain = call(
        srv, "coverage", {"paths": ["m.py"]}
    )  # the default level is none without --allow-compile
    assert plain["totals"]["functions_check_clean"] is None and plain["level"] is None
    assert (
        call(srv, "translate_source", {"source": DYNAMIC})["ok"] is False
    )  # translating still works (todo present)


@pytest.mark.parametrize(
    "rust",
    [
        'pub fn f() -> String { include_str!("/etc/hostname").to_string() }',
        'pub const X: &[u8] = include_bytes!("../../secret");',
        'include!("/tmp/x.rs");',
        'pub const H: &str = env!("HOME");',
        '#[path = "/etc/passwd"]\nmod m;',
    ],
)
def test_host_reading_rust_is_rejected_before_compiling(tmp_path, rust):
    srv = build_server(str(tmp_path), **COMPILE)
    doc = call(srv, "check_rust", {"rust_source": rust})
    assert doc["ok"] is False and "rejected before compiling" in doc["error"]["message"]


def _write_crate(path, *, build=False, proc_macro=False):
    (path / "src").mkdir(parents=True)
    extra = "\n[lib]\nproc-macro = true" if proc_macro else ""
    (path / "Cargo.toml").write_text(
        f'[package]\nname = "{path.name}"\nversion = "0.1.0"\nedition = "2021"{extra}\n'
    )
    (path / "src" / "lib.rs").write_text("pub fn one() -> i64 { 1 }\n")
    if build:
        (path / "build.rs").write_text("fn main() {}\n")


def _manifest(path, dep_path):
    path.write_text(
        f'[package]\nname = "app"\nversion = "0.1.0"\n[dependencies]\ndep = {{ path = "{dep_path}" }}\n'
    )


def test_deps_from_path_dependencies_are_confined_to_the_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    _write_crate(tmp_path / "outside")
    _manifest(root / "Cargo.toml", "../outside")
    srv = build_server(str(root), **COMPILE)
    doc = call(srv, "check_rust", {"rust_source": "pub fn f() {}", "deps_from": "Cargo.toml"})
    assert doc["ok"] is False and "outside the allowed root" in doc["error"]["message"]


@pytest.mark.parametrize("kind", ["build", "proc_macro"])
def test_path_dependencies_with_build_scripts_or_proc_macros_need_an_opt_in(tmp_path, kind):
    _write_crate(tmp_path / "dep", build=kind == "build", proc_macro=kind == "proc_macro")
    _manifest(tmp_path / "Cargo.toml", "dep")
    refused = call(
        build_server(str(tmp_path), **COMPILE),
        "check_rust",
        {"rust_source": "pub fn f() {}", "deps_from": "Cargo.toml"},
    )
    assert refused["ok"] is False and "--allow-build-scripts" in refused["error"]["message"]
    from python2rust.verify import check

    deps = check.read_dependencies(
        str(tmp_path / "Cargo.toml"), root=tmp_path, allow_build_scripts=True
    )
    assert deps["dep"]["path"].endswith("dep")


@pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")
def test_plain_path_dependency_inside_the_root_still_works(tmp_path):
    _write_crate(tmp_path / "dep")
    (
        tmp_path / "proj"
    ).mkdir()  # the manifest must not sit above the dependency (workspace discovery)
    _manifest(tmp_path / "proj" / "Cargo.toml", "../dep")
    srv = build_server(str(tmp_path), **COMPILE)
    doc = call(
        srv,
        "check_rust",
        {
            "rust_source": "pub fn f() -> i64 { dep::one() }",
            "deps_from": "proj/Cargo.toml",
            "offline": True,
        },
    )
    assert doc["cargo"]["status"] == "ok", doc["cargo"]["reason"]
