"""`port` end to end with the real core, real cargo and fake agents."""

from __future__ import annotations

import json
import shutil
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from python2rust import _core
from python2rust.agent import loop, port
from python2rust.agent.patches import py_function_ids, strip_noise
from python2rust.core import Config, TranslateResult
from tests.conftest import run_cli

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")

SHOP = (
    "MAX: int = 10\n\n"
    "def add(a: int, b: int) -> int:\n    return a + b\n\n"
    "def get(o: str, name: str) -> str:\n    return getattr(o, name)\n\n"
    "def pick(xs: list[int]) -> int:\n    return eval('xs[0]')\n"
)

AGENT = """\
import json, sys
req = json.load(sys.stdin)
with open({log!r}, "a") as fh:
    fh.write(req["task"]["task_id"] + "\\n")
fn = req["task"]["task_id"]
body = {body!r} or ('format!("{{o}}{{name}}")' if "::get#" in fn else "xs.borrow()[0]")
print(json.dumps({{"replacement": body, "tokens": 100}}))
"""


@pytest.fixture
def proj(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "shop.py").write_text(SHOP, encoding="utf-8")
    return tmp_path


def agent_cmd(tmp_path: Path, body: str = "") -> tuple[str, Path]:
    log = tmp_path / "agent.log"
    script = tmp_path / "agent.py"
    script.write_text(AGENT.format(log=str(log), body=body), encoding="utf-8")
    return f"{sys.executable} {script}", log


def calls(log: Path) -> list[str]:
    return log.read_text().splitlines() if log.exists() else []


def port_cli(proj: Path, *extra: str, agent: str | None = None):
    args = [
        "port",
        str(proj / "src"),
        "-o",
        str(proj / "crate"),
        "--project",
        str(proj),
        "--offline",
        "--json",
    ]
    if agent:
        args += ["--agent", "cmd", "--agent-cmd", agent]
    return run_cli(*args, *extra)


def test_function_patch_ids_distinguish_identical_functions_in_different_modules():
    source = "def value() -> int:\n    return 1\n"
    assert py_function_ids(source, "a.py").keys().isdisjoint(py_function_ids(source, "b.py").keys())


def test_dry_run_prints_the_tasks_and_sends_nothing(proj, schema_check):
    r = port_cli(proj)  # no --agent: nothing can be sent
    doc = r.json
    schema_check("port", doc)
    assert doc["dry_run"] is True and doc["sends_data"] is False and doc["agent"] is None
    assert doc["status"] in ("dry_run", "converged")
    if cargo := shutil.which(
        "cargo"
    ):  # with cargo the two todo!() functions are found and described
        assert cargo and {t["function"] for t in doc["tasks"]} == {"get", "pick"}
        for t in doc["tasks"]:
            assert (
                t["python"]["snippet"] and t["rust"]["function"] and "Python function" in t["user"]
            )
            assert t["system"].startswith("You repair one Rust function")
        assert r.code == 1


@needs_cargo
def test_converges_with_a_cmd_agent_and_the_crate_compiles(proj, tmp_path, schema_check):
    cmd, log = agent_cmd(proj)
    r = port_cli(proj, agent=cmd)
    doc = r.json
    schema_check("port", doc)
    assert r.code == 0 and doc["status"] == "converged" and doc["sends_data"] is True
    assert "SENT to the agent" in r.err  # the privacy notice names what leaves the machine
    assert doc["rounds"][0]["errors_before"] == 2 and doc["rounds"][0]["errors_after"] == 0
    assert doc["rounds"][0]["fixed"] == {"agent": 2} and doc["totals"]["tokens"] == 200
    assert sorted(c.rsplit("/", 1)[-1] for c in calls(log)) == ["shop.py::get#1", "shop.py::pick#1"]
    assert "todo!(" not in strip_noise((proj / "crate/src/shop.rs").read_text())  # not the header
    assert (proj / "crate/Cargo.toml").is_file() and (proj / "crate/src/lib.rs").is_file()
    assert (
        sorted(p.name for p in (proj / ".python2rust/patches").glob("fn-*.rs"))
        and doc["review_queue"] == []
    )


@needs_cargo
def test_second_run_reuses_only_promoted_fixes(proj):
    cmd, log = agent_cmd(proj)
    candidate = port_cli(proj, agent=cmd)
    assert candidate.code == 0
    target = str(proj / "src")
    original = run_cli("translate", target, "--project", str(proj), "--json").json
    assert original["summary"]["todo_count"] == 2
    for fix in candidate.json["unverified_patches"]:
        applied = run_cli(
            "apply", fix["id"], "--source", target, "--project", str(proj),
            "--no-equiv", "--offline", "--json",
        )  # fmt: skip
        assert applied.code == 0, applied.json
        assert applied.json["status"] == "accepted"
    first = len(calls(log))
    r = port_cli(proj, agent=cmd)
    doc = r.json
    assert r.code == 0 and doc["status"] == "converged"
    assert len(calls(log)) == first  # no new agent call
    assert doc["totals"]["fixed_by_tier"]["overlay"] == 2 and doc["totals"]["tokens"] == 0
    assert doc["cache"] == {"hits": 1, "misses": 0} and doc["rounds"] == []
    # the single-step commands see the stored fixes too: translate no longer lists open todos
    t = run_cli("translate", str(proj / "src" / "shop.py"), "--project", str(proj), "--json").json
    assert t["summary"]["todo_count"] == 0 and t["summary"]["todos_patched"] == 2
    # ... and a changed function is a new function: its fix is orphaned, the other one still applies
    (proj / "src" / "shop.py").write_text(
        SHOP.replace("eval('xs[0]')", "eval('xs[-1]')"), encoding="utf-8"
    )
    again = port_cli(proj, agent=cmd).json
    assert any(p["status"] == "orphaned" for p in again["overlay"]["details"])
    assert again["totals"]["fixed_by_tier"]["overlay"] == 1 and len(calls(log)) == first + 1


@needs_cargo
def test_anti_cheat_gate_in_the_real_stack(proj):
    cmd, _ = agent_cmd(proj, body='todo!("later")')
    r = port_cli(proj, "--patience", "1", agent=cmd)
    doc = r.json
    assert r.code == 1 and doc["status"] in ("no_progress", "exhausted")
    assert doc["rounds"][0]["gate_rejected"] == 2 and doc["totals"]["todos_left"] == 2
    assert {q["function"] for q in doc["review_queue"]} == {"get", "pick"}
    assert not (proj / ".python2rust" / "patches").exists()  # nothing was stored


def test_agent_options_are_validated(proj):
    assert (
        run_cli("port", str(proj / "src"), "-o", str(proj / "c"), "--agent", "cmd", "--json").code
        == 2
    )
    r = run_cli(
        "port",
        str(proj / "src"),
        "-o",
        str(proj / "c"),
        "--agent",
        "anthropic",
        "--model",
        "m",
        "--json",
    )
    assert r.code == 2 and "ANTHROPIC_API_KEY" in r.json["error"]["message"]
    assert run_cli("port", str(proj / "src")).code == 2  # -o is required


# --- deterministic autofix, with a scripted core that emits fixable Rust ---------------------------

PY = "def count(xs: list[int]) -> int:\n    return len(xs)\n\n\ndef label() -> str:\n    return 'x'\n"
RS = (
    "pub fn count(xs: Vec<i64>) -> i64 {\n"
    "    let m: HashMap<i64, i64> = HashMap::new();\n"
    "    m.len() as i64\n"
    "}\n\n"
    "pub fn label() -> String {\n"
    '    let s: String = "x";\n'
    "    s\n"
    "}\n"
)
SMAP = [
    {"rust_line": 1, "py_file": "m.py", "py_line": 1, "py_end_line": 2, "item": "count"},
    {"rust_line": 6, "py_file": "m.py", "py_line": 5, "py_end_line": 6, "item": "label"},
]


@pytest.fixture
def scripted_core():
    mod: Any = types.ModuleType("scripted_core")
    mod.DIAGNOSTIC_CODES = {"PY2RS001": "x"}
    mod.Config = Config
    mod.load_config = lambda path: None

    def translate_source(source, path="<string>", config=None):
        return TranslateResult(
            RS,
            (),
            (),
            {"functions_total": 2},
            [dict(e, py_file=path) for e in SMAP],  # ty: ignore[invalid-argument-type]
        )

    mod.translate_source = translate_source
    _core.set_core(mod)
    yield mod
    _core.set_core(None)


@needs_cargo
def test_autofix_applies_compiler_suggestions_without_any_agent(scripted_core, tmp_path):
    (tmp_path / "m.py").write_text(PY, encoding="utf-8")
    doc, code = port.port_project(
        [str(tmp_path / "m.py")], str(tmp_path / "crate"), config_path=None, project=str(tmp_path),
        backend=None, budget=loop.Budget(4), offline=True,
    )  # fmt: skip
    assert doc["status"] == "converged" and code == 0
    assert doc["totals"]["fixed_by_tier"] == {"overlay": 0, "autofix": 2}
    assert doc["totals"]["tokens"] == 0 and doc["sends_data"] is False
    written = (tmp_path / "crate/src/m.rs").read_text()
    assert "use std::collections::HashMap;" in written and '"x".to_string()' in written
    assert not (
        tmp_path / ".python2rust" / "patches"
    ).exists()  # deterministic fixes are re-derived, not stored


@needs_cargo
def test_errors_outside_any_function_cannot_converge(scripted_core, tmp_path, monkeypatch):
    (tmp_path / "m.py").write_text(PY, encoding="utf-8")
    original = scripted_core.translate_source
    scripted_core.translate_source = lambda s, p="<string>", c=None: (
        lambda r: TranslateResult(
            "use nonexistent_crate::Thing;\n" + r.rust,
            (),
            (),
            r.stats,
            [dict(e, rust_line=e["rust_line"] + 1) for e in r.source_map],  # ty: ignore[invalid-argument-type]
        )
    )(original(s, p, c))
    doc, code = port.port_project(
        [str(tmp_path / "m.py")], str(tmp_path / "crate"), config_path=None, project=str(tmp_path),
        backend=None, budget=loop.Budget(3), offline=True,
    )  # fmt: skip
    assert code == 4 and doc["status"] != "converged"
    assert any(q["reason"] == "unattributed" for q in doc["review_queue"])


def test_missing_cargo_is_reported_not_converged(scripted_core, tmp_path, monkeypatch):
    (tmp_path / "m.py").write_text(PY, encoding="utf-8")
    monkeypatch.setattr(port.check.shutil, "which", lambda name: None)
    doc, code = port.port_project(
        [str(tmp_path / "m.py")], str(tmp_path / "crate"), config_path=None, project=str(tmp_path),
        backend=None, budget=loop.Budget(2), offline=True,
    )  # fmt: skip
    assert code != 0 and doc["status"] != "converged"
    assert any("cargo" in n for n in doc["notes"])


def test_json_round_log_contract(proj):
    doc = port_cli(proj).json
    for r in doc["rounds"]:
        assert {"round", "errors_before", "errors_after", "fixed", "tokens"} <= r.keys()
        assert {"rejected", "gate_rejected", "invalid"} <= r.keys()
    assert json.dumps(doc)  # serialisable


@needs_cargo
def test_item_level_todos_are_never_reported_as_converged(tmp_path):
    src = "def g(o):\n    return o\n\n\ndef f() -> int:\n    return 1\n"
    (tmp_path / "m.py").write_text(src, encoding="utf-8")
    doc, code = port.port_project(
        [str(tmp_path / "m.py")], str(tmp_path / "crate"), config_path=None, project=str(tmp_path),
        backend=None, budget=loop.Budget(2), offline=True,
    )  # fmt: skip
    assert doc["status"] != "converged" and doc["totals"]["todos_left"] == 1
    assert doc["totals"]["compile_errors"] == 0 and code == 1


GET_KEY = "def get(d: dict[str, int], k: str) -> int:\n    return d[k]\n"


def test_workflow_translation_makes_every_builtin_error_a_result(tmp_path):
    """`port` translates with builtin_errors = "always", so an error is comparable by its kind."""
    from python2rust.cli import ops

    assert ops.load_config(None) is None  # the core's defaults
    assert ops.load_config(None, builtin_errors="always").builtin_errors == "always"
    src = tmp_path / "src"
    src.mkdir()
    (src / "m.py").write_text(GET_KEY, encoding="utf-8")
    r = run_cli(
        "port", str(src), "-o", str(tmp_path / "crate"), "--project", str(tmp_path),
        "--offline", "--json",
    )  # fmt: skip
    assert r.code in (0, 1, 4), r.err
    rust = (tmp_path / "crate" / "src" / "m.rs").read_text(encoding="utf-8")
    assert "-> Result<i64, rt::PyError>" in rust
    plain = ops.run_translate([_source(src / "m.py")], None)[0]["rust"]
    assert "-> i64" in plain and "Result<i64" not in plain  # the default is unchanged elsewhere


def _source(path: Path):
    from python2rust.cli import inputs

    return inputs.collect([str(path)])[0]
