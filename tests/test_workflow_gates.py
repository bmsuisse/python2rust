"""`done` must not record a unit that is not finished, and must not run Python nobody allowed.

Synthetic one-file units only. Cargo-dependent tests skip without cargo.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from python2rust.agent import finish
from python2rust.verify.check import CheckModule
from tests.conftest import run_cli

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")

ANSWERS: dict[str, Any] = {
    "goal": "full-port", "scope": ["."], "equivalence": "functional", "run_python": "no",
    "oracles": ["existing-tests"], "backend": "none", "review_areas": [], "output_tier": "draft",
}  # fmt: skip


def make(tmp_path: Path, files: dict[str, str], **answers: Any) -> Path:
    for rel, text in files.items():
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    (tmp_path / "a.json").write_text(json.dumps({**ANSWERS, **answers}), encoding="utf-8")
    p = str(tmp_path)
    assert (
        run_cli("init", "--answers", str(tmp_path / "a.json"), "--project", p, "--json").code == 0
    )
    r = run_cli("plan", "--project", p, "--json")
    assert r.code == 0, r.err
    return tmp_path


def done(proj: Path, unit: str, *flags: str):
    return run_cli("done", unit, "--project", str(proj), "--offline", *flags, "--json")


def state(proj: Path) -> dict[str, Any]:
    return json.loads((proj / ".python2rust" / "state.json").read_text(encoding="utf-8"))


# --- (2) every todo!() blocks `done`, wherever it sits ---------------------------------------------


def _module(rust: str, todos: list[dict[str, Any]] | None = None) -> CheckModule:
    return CheckModule("m.py", rust, todos or [], None, None)


def test_todo_findings_see_items_outside_functions_and_ignore_noise():
    rust = (
        '// todo!("in a comment")\n'
        'const S: &str = "unimplemented!( in a string";\n'
        "fn py2rs_todo_t0aaaaaaa() {\n"
        '    todo!("python2rust t0aaaaaaa PY2RS013: class Weird at m.py:11")\n'
        "}\n"
        "pub fn f() -> i64 {\n"
        "    unimplemented!()\n"
        "}\n"
    )
    todo = {"id": "t0aaaaaaa", "line": 11, "rust_line": 3, "kind": "class", "state": "open"}
    got = finish.todo_findings(_module(rust, [todo]))
    assert [(g["id"], g["line"], g["rust_line"]) for g in got] == [
        (None, None, 7),
        ("t0aaaaaaa", 11, 4),
    ]
    assert all(g["rung"] == "todo" and g["file"] == "m.py" for g in got)
    assert finish.todo_findings(_module('// todo!()\nfn f() { let s = "todo!("; }\n')) == []


def test_an_open_core_todo_blocks_even_without_a_stub_call_and_a_patched_one_does_not():
    todos = [
        {"id": "t1111111", "line": 4, "rust_line": 9, "kind": "stmt", "state": "open"},
        {"id": "t2222222", "line": 6, "rust_line": 12, "kind": "stmt", "state": "patched"},
    ]
    got = finish.todo_findings(_module("pub fn f() -> i64 { 1 }\n", todos))
    assert [(g["id"], g["line"]) for g in got] == [("t1111111", 4)]


CLASS_ONLY = "class Weird(ExternalBase):\n    def go(self) -> int:\n        return 1\n"
MODULE_LEVEL = "import weird_lib\n\nLIMIT = weird_lib.compute(3)\n\n\ndef ok(a: int) -> int:\n    return a + 1\n"
IN_FUNCTION = "import weird_lib\n\n\ndef f(a: int) -> int:\n    return weird_lib.go(a)\n"


@needs_cargo
@pytest.mark.parametrize(
    "text",
    [CLASS_ONLY, MODULE_LEVEL, IN_FUNCTION],
    ids=["class-only-stub-item", "module-level", "inside-a-function"],
)
def test_done_refuses_a_unit_with_a_todo_anywhere(tmp_path, target_dir, text):
    proj = make(tmp_path, {"pkg/__init__.py": "", "pkg/m.py": text})
    r = done(proj, "pkg.m", "--target-dir", target_dir)
    assert r.code == 1, (r.out, r.err)
    doc = r.json
    assert doc["ok"] is False and doc["recorded"] is False
    todos = [m for m in doc["missing"] if m["rung"] == "todo"]
    assert todos and all(m["file"] == "pkg/m.py" and m["id"] and m["line"] for m in todos)
    assert "pkg.m" not in state(proj)["done"]
    status = run_cli("status", "--project", str(proj), "--json").json
    assert status["phase"] != "complete"


@needs_cargo
def test_done_records_a_unit_without_any_todo(tmp_path, target_dir):
    proj = make(
        tmp_path, {"pkg/__init__.py": "", "pkg/m.py": "def f(a: int) -> int:\n    return a + 1\n"}
    )
    r = done(proj, "pkg.m", "--target-dir", target_dir)
    assert r.code == 0, (r.out, r.err)
    assert r.json["missing"] == [] and r.json["recorded"] is True


# --- (10) running the user's Python needs --run-python on the very run -----------------------------

HELPER = """\
import json
import os

with open({marker!r}, "w") as _f:
    json.dump({{"pid": os.getpid(), "secret": os.environ.get("P2R_TEST_SECRET")}}, _f)
"""
# `import helper` alone is no TODO: unit `m` is clean, importing it runs helper's top level
SIDE_EFFECT_FILES = {"m.py": "import helper\n\n\ndef f(a: int) -> int:\n    return a + 1\n"}


def side_effect_project(tmp_path: Path, **answers: Any) -> tuple[Path, Path]:
    marker = tmp_path / "marker.json"
    files = {**SIDE_EFFECT_FILES, "helper.py": HELPER.format(marker=str(marker))}
    answers = {"output_tier": "verified", "run_python": "yes", **answers}
    return make(tmp_path, files, **answers), marker


@needs_cargo
def test_done_without_the_flag_runs_no_python_and_records_what_ran(tmp_path, target_dir):
    proj, marker = side_effect_project(tmp_path)
    r = done(proj, "m", "--target-dir", target_dir)
    doc = r.json
    assert r.code == 0, (r.out, r.err)
    assert not marker.exists()  # nothing executed the module
    assert doc["recorded"] is True and doc["rungs"] == {"check": "pass"}
    assert doc["tier"] == "compiled" and doc["requested_tier"] == "verified"
    (nv,) = doc["not_verified"]
    assert (
        nv["rung"] == "equiv"
        and nv["command"] == "python2rust done m --project . --run-python --json"
    )
    assert state(proj)["done"]["m"]["tier"] == "compiled"
    status = run_cli("status", "--project", str(proj), "--json").json
    assert status["progress"]["units_by_tier"]["compiled"] == 1
    assert status["progress"]["units_below_requested_tier"] == 1
    assert any("--run-python" in w and "'compiled'" in w for w in status["warnings"])


@needs_cargo
def test_done_with_the_flag_runs_python_only_in_the_sandboxed_runner(tmp_path, target_dir):
    import os

    proj, marker = side_effect_project(tmp_path)
    env = {**os.environ, "P2R_TEST_SECRET": "hunter2"}
    r = run_cli("done", "m", "--project", str(proj), "--offline", "--run-python", "--json",
                "--target-dir", target_dir, env=env)  # fmt: skip
    assert r.code == 0, (r.out, r.err)
    assert "EXECUTES" in r.err  # the safety notice is shown
    ran = json.loads(marker.read_text(encoding="utf-8"))
    assert ran["pid"] != os.getpid()  # a child process, not this one
    assert ran["secret"] is None  # the runner's environment is scrubbed
    doc = r.json
    assert doc["rungs"] == {"check": "pass", "equiv": "pass"} and doc["not_verified"] == []
    assert doc["tier"] == "verified"


@needs_cargo
def test_the_flag_does_not_override_a_run_python_no_answer(tmp_path, target_dir):
    proj, marker = side_effect_project(tmp_path, run_python="no")
    r = done(proj, "m", "--run-python", "--target-dir", target_dir)
    assert r.code == 0, (r.out, r.err)
    assert not marker.exists()
    doc = r.json
    assert doc["tier"] == "compiled" and "run_python=no" in doc["not_verified"][0]["reason"]


@pytest.mark.parametrize(
    ("rungs", "tier"),
    [
        ({"check": "pass"}, "compiled"),
        ({"check": "pass", "equiv": "skipped"}, "compiled"),
        ({"check": "pass", "equiv": "unverified"}, "compiled"),
        ({"check": "pass", "clippy": "pass", "test": "pass"}, "tested"),
        ({"check": "pass", "clippy": "pass", "test": "skipped"}, "compiled"),
        ({"check": "pass", "equiv": "pass"}, "verified"),
        ({"check": "pass", "clippy": "pass", "test": "pass", "equiv": "pass"}, "production"),
    ],
)
def test_the_recorded_tier_is_what_passed(rungs, tier):
    from python2rust.workflow import state as workflow

    assert workflow.achieved_tier(rungs) == tier
    assert tier in workflow.TIERS


def test_next_and_status_print_the_flag_when_the_tier_needs_equivalence(tmp_path, monkeypatch):
    from python2rust.workflow import state as workflow

    miss = [{"rung": "check", "file": "m.py", "reason": "r"}]
    fake = {"level": "check", "required_rungs": ["check"], "rungs": {}, "missing": miss,
            "not_verified": [], "caveats": [], "review_pending": []}  # fmt: skip
    monkeypatch.setattr(finish, "verify_unit", lambda *a, **k: fake)
    for answers, flagged in [
        ({"output_tier": "verified", "run_python": "yes"}, True),
        ({"output_tier": "production", "run_python": "yes"}, True),
        ({"output_tier": "verified", "run_python": "no"}, False),
        ({"output_tier": "draft", "run_python": "yes"}, False),
    ]:
        proj = make(tmp_path / f"{answers['output_tier']}-{answers['run_python']}", SIDE_EFFECT_FILES
                    | {"helper.py": "X: int = 1\n"}, **answers)  # fmt: skip
        brief = run_cli("next", "--project", str(proj), "--json").json
        step = {c["step"]: c["command"] for c in brief["commands"]}
        workflow.done_unit(str(proj), brief["unit"]["id"])  # refused: the unit is now `verifying`
        status = workflow.status_project(str(proj))[0]
        assert status["phase"] == "verifying"
        for cmd in (step["done"], status["next_command"]):
            assert cmd.startswith("python2rust done ") and ("--run-python" in cmd) is flagged, cmd


# --- (10) a model cannot grant it over MCP ----------------------------------------------------------


def _mcp(proj: Path, allow_compile: bool = False):
    pytest.importorskip("mcp")
    from python2rust.server.mcp_server import build_server
    from tests import test_mcp

    server = build_server(str(proj), allow_compile=allow_compile)
    return lambda name, args=None: test_mcp.call(server, name, args or {})


def test_mcp_init_apply_cannot_set_run_python(tmp_path):
    base = {k: v for k, v in ANSWERS.items() if k != "run_python"}
    call = _mcp(tmp_path)
    for force in (False, True):
        r = call("init_apply", {"answers": {**base, "run_python": "yes"}, "force": force})
        assert r["ok"] is False and "'run_python'" in r["error"]["message"]
        assert not (tmp_path / "python2rust.toml").exists()  # nothing was written
    ok = call("init_apply", {"answers": base})
    assert ok["ok"] is True and ok["answers"]["run_python"] == "no"
    # with defaults=true the human question is still not defaulted into a "yes"
    only_defaults = call("init_apply", {"defaults": True, "force": True})
    assert only_defaults["answers"]["run_python"] == "no"
    assert state(tmp_path)["answers"]["run_python"] == "no"


@pytest.mark.parametrize(
    ("answer", "value"),
    [
        ("backend", "cmd"),
        ("agent_cmd", "echo"),
        ("model", "example"),
        ("equivalence", "functional-judge"),
    ],
)
def test_mcp_init_cannot_enable_execution_settings(tmp_path, answer, value):
    call = _mcp(tmp_path)
    result = call("init_apply", {"answers": {answer: value}, "defaults": True})
    assert result["ok"] is False
    assert "must be" in result["error"]["message"]
    assert not (tmp_path / "python2rust.toml").exists()


def test_mcp_force_preserves_user_backend_and_command(tmp_path):
    make(tmp_path, {"m.py": "x: int = 1\n"}, backend="cmd", agent_cmd="echo",
         budget_tokens=1, budget_seconds=1)  # fmt: skip
    call = _mcp(tmp_path)
    result = call("init_apply", {"defaults": True, "force": True})
    assert result["ok"] is True
    assert result["answers"]["backend"] == "cmd"
    assert result["answers"]["agent_cmd"] == "echo"


def test_mcp_force_keeps_the_users_own_run_python_consent(tmp_path):
    make(tmp_path, {"m.py": "def f(a: int) -> int:\n    return a\n"}, run_python="yes")
    call = _mcp(tmp_path)
    base = {k: v for k, v in ANSWERS.items() if k not in ("run_python", "output_tier")}
    r = call("init_apply", {"answers": {**base, "output_tier": "production"}, "force": True})
    assert r["ok"] is True and r["answers"]["run_python"] == "yes"  # the user's, untouched
    assert r["answers"]["output_tier"] == "production"


def test_mcp_mark_done_never_passes_run_python(tmp_path, monkeypatch):
    make(tmp_path, {"m.py": "def f(a: int) -> int:\n    return a\n"}, run_python="yes",
         output_tier="verified")  # fmt: skip
    seen: dict[str, Any] = {}

    def fake(root, plan, unit, a, **k):
        seen.update(k)
        return {"level": "check", "required_rungs": ["check"], "rungs": {"check": "pass"},
                "missing": [], "not_verified": [{"rung": "equiv", "reason": "r"}],
                "caveats": [], "review_pending": []}  # fmt: skip

    monkeypatch.setattr(finish, "verify_unit", fake)
    r = _mcp(tmp_path, allow_compile=True)("mark_done", {"unit": "m"})
    assert r["recorded"] is True and r["tier"] == "compiled"
    assert not seen.get("run_python")


# --- (11) every value in a command is shell-quoted ---------------------------------------------------

HOSTILE_STEMS = [
    "a b",
    "q'uo\"te",
    "$(touch PWN)",
    "`touch PWN`",
    "semi;colon",
    "amp&pipe|x",
    "new\nline",
    "glob*?[x]",
    "~tilde #hash",
]
HOSTILE_ANSWERS = {
    "backend": "cmd",
    "agent_cmd": "my agent --flag 'x'; $(touch PWN) `touch PWN` \"q\"\nline2",
    "budget_tokens": 7,
    "budget_seconds": 9,
    "output_tier": "verified",
    "run_python": "yes",
}


def unquoted_metachars(cmd: str) -> list[str]:
    """Shell metacharacters outside quotes (shlex.quote only uses single quotes, and double quotes
    around a lone apostrophe)."""
    bad, state = [], None
    for ch in cmd:
        if state is None:
            if ch in "'\"":
                state = ch
            elif ch in "$`;&|<>()*?[]{}~#!\\\n":
                bad.append(ch)
        elif ch == state:
            state = None
        elif state == '"' and ch in "$`\\!":
            bad.append(ch)
    return bad


def test_every_command_in_the_brief_survives_a_hostile_project(tmp_path):
    import subprocess

    from python2rust.workflow import brief

    files = {f"{stem}.py": "def f(a: int) -> int:\n    return a\n" for stem in HOSTILE_STEMS}
    proj = make(tmp_path / "proj", files, **HOSTILE_ANSWERS)
    plan = json.loads((proj / ".python2rust" / "plan.json").read_text(encoding="utf-8"))
    answers = state(proj)["answers"]
    assert len(plan["units"]) == len(HOSTILE_STEMS)
    out = tmp_path / "out"
    out.mkdir()
    for u in plan["units"]:
        cmds = {c["step"]: c["command"] for c in brief.commands(u, answers, proj)}
        agent = ["--agent", "cmd", "--agent-cmd", answers["agent_cmd"],
                 "--budget-tokens", "7", "--budget-seconds", "9"]  # fmt: skip
        cfg = ["--project", ".", "--config", "python2rust.toml"]
        want = {
            "port": ["port", "--unit", u["id"], "-o", "rust/ported", *cfg, *agent, "--json"],
            "todos": ["todos", "--unit", u["id"], *cfg, "--json"],
            "apply": ["apply", "TODO_ID", "--patch", "FILE", "--unit", u["id"], *cfg, "--run-python", "--json"],
            "verify": ["verify", "--unit", u["id"], "--level", "equiv", *cfg, "--run-python", "--compare", "functional", "--json"],
            "done": ["done", u["id"], "--project", ".", "--run-python", "--json"],
        }  # fmt: skip
        for step, argv in want.items():
            cmd = cmds[step]
            assert shlex_split(cmd) == ["python2rust", *argv], (step, cmd)
            assert unquoted_metachars(cmd) == [], (step, cmd)
            # and a real shell hands exactly these words to the program, running nothing else
            script = "python2rust() { printf '%s\\0' \"$@\"; }\n" + cmd
            run = subprocess.run(["sh", "-c", script], cwd=out, capture_output=True, check=True)
            assert run.stdout.decode().split("\0")[:-1] == argv, (step, cmd)
    assert list(out.iterdir()) == [] and not (tmp_path / "PWN").exists()


def shlex_split(cmd: str) -> list[str]:
    import shlex

    return shlex.split(cmd)


def test_status_next_command_quotes_a_hostile_unit_id(tmp_path, monkeypatch):
    import subprocess

    from python2rust.workflow import state as workflow

    stem = "u v';$(touch PWN)`x`\nz"
    proj = make(tmp_path, {f"{stem}.py": "def f(a: int) -> int:\n    return a\n"})
    miss = [{"rung": "check", "file": "x", "reason": "r"}]
    fake = {"level": "check", "required_rungs": ["check"], "rungs": {}, "missing": miss,
            "not_verified": [], "caveats": [], "review_pending": []}  # fmt: skip
    monkeypatch.setattr(finish, "verify_unit", lambda *a, **k: fake)
    plan = json.loads((proj / ".python2rust" / "plan.json").read_text(encoding="utf-8"))
    uid = plan["order"][0]
    assert uid == stem
    workflow.done_unit(str(proj), uid)
    cmd = workflow.status_project(str(proj))[0]["next_command"]
    assert shlex_split(cmd) == ["python2rust", "done", uid, "--project", ".", "--json"]
    assert unquoted_metachars(cmd) == []
    run = subprocess.run(
        ["sh", "-c", "python2rust() { printf '%s\\0' \"$@\"; }\n" + cmd],
        cwd=tmp_path, capture_output=True, check=True,
    )  # fmt: skip
    assert run.stdout.decode().split("\0")[:-1] == ["done", uid, "--project", ".", "--json"]
    assert not (tmp_path / "PWN").exists()


def test_a_flag_looking_file_name_is_not_read_as_an_option(tmp_path):
    from python2rust.workflow import brief

    proj = make(tmp_path, {"-rf.py": "def f(a: int) -> int:\n    return a\n"})
    plan = json.loads((proj / ".python2rust" / "plan.json").read_text(encoding="utf-8"))
    cmds = {
        c["step"]: c["command"]
        for c in brief.commands(plan["units"][0], state(proj)["answers"], proj)
    }
    # a unit id that looks like a flag is joined to --unit, never read as an option of its own
    assert shlex_split(cmds["todos"])[2] == "--unit=-rf"
    assert "--unit=-rf" in shlex_split(cmds["apply"])


# --- (9b) floats are compared exactly unless the user chose a tolerance -------------------------------


def _toml_tolerance(tmp_path: Path, **answers: Any) -> dict[str, Any]:
    import tomllib

    make(tmp_path, {"m.py": "def f(a: int) -> int:\n    return a\n"}, **answers)
    cfg = tomllib.loads((tmp_path / "python2rust.toml").read_text(encoding="utf-8"))
    return cfg["equivalence"]["float_tolerance"]


@pytest.mark.parametrize("equivalence", ["functional", "strict"])
def test_init_defaults_to_exact_floats(tmp_path, equivalence):
    assert _toml_tolerance(tmp_path, equivalence=equivalence) == {"rel": 0.0, "abs": 0.0}
    answers = state(tmp_path)["answers"]
    assert answers.get("float_tolerance", "exact") == "exact"


def test_a_chosen_tolerance_is_written_and_read_back(tmp_path):
    from python2rust.verify.equiv.compare import load_profile

    assert _toml_tolerance(tmp_path, float_tolerance="1e-6") == {"rel": 1e-6, "abs": 0.0}
    assert load_profile(str(tmp_path / "python2rust.toml")).rel == 1e-6
    # strict is byte for byte whatever was asked, and the question is skipped for it
    strict = tmp_path / "strict"
    assert _toml_tolerance(strict, equivalence="strict") == {"rel": 0.0, "abs": 0.0}
    assert state(strict)["answer_sources"]["float_tolerance"] == "skipped"


@pytest.mark.parametrize("bad", ["loose", "-1", "1e999", "2", "0.1.2"])
def test_a_bad_tolerance_is_a_usage_error(tmp_path, bad):
    (tmp_path / "a.json").write_text(
        json.dumps({**ANSWERS, "float_tolerance": bad}), encoding="utf-8"
    )
    r = run_cli("init", "--answers", str(tmp_path / "a.json"), "--project", str(tmp_path), "--json")
    assert r.code == 2 and "float_tolerance" in r.json["error"]["message"]
    assert not (tmp_path / "python2rust.toml").exists()


def test_the_tolerance_question_is_not_a_human_decision_but_defaults_to_exact():
    from python2rust.workflow import interview

    q = interview.BY_ID["float_tolerance"]
    assert q["default"] == "exact" and q["ask_human"] is False
    assert q["options"][0]["value"] == "exact" and all(o["consequence"] for o in q["options"])
