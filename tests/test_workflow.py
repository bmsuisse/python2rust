"""The agent-first workflow: init -> plan -> next -> done, status, and the MCP tools.

Everything runs on a small synthetic project written to tmp_path. The core is the bundled stub (see
conftest.py); cargo-dependent steps skip without cargo.
"""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

from python2rust.agent import finish
from python2rust.workflow import interview
from python2rust.workflow import state as workflow
from tests.conftest import run_cli

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")

FILES = {
    "src/shop/__init__.py": "",
    "src/shop/pricing.py": "def add(a: int, b: int) -> int:\n    return a + b\n",
    "src/shop/errors.py": (
        "class ShopError(Exception):\n    pass\n\n\nclass OutOfStock(ShopError):\n    pass\n"
    ),
    "src/shop/cart.py": (
        "import subprocess\n\nfrom shop import errors\nfrom shop.pricing import add\n\n\n"
        "async def total(a: int, b: int) -> int:\n    try:\n        return add(a, b)\n"
        "    except errors.ShopError:\n        raise\n\n\n"
        "def dyn(o, n: str):\n    return getattr(o, n)\n"
    ),
    "src/shop/secure.py": (
        "import hashlib\n\n\ndef digest(x: int) -> int:\n"
        "    return len(hashlib.sha1(b'a').hexdigest()) + x\n"
    ),
    "src/shop/a.py": "from shop import b\n\n\ndef fa() -> int:\n    return 1\n",
    "src/shop/b.py": "from shop import a\n\n\ndef fb() -> int:\n    return 2\n",
    "tests/test_cart.py": "from shop.cart import total\n\n\ndef test_total():\n    assert total\n",
}
ANSWERS: dict[str, Any] = {
    "goal": "full-port",
    "scope": ["src"],
    "equivalence": "functional",
    "oracles": ["existing-tests", "doctests"],
    "run_python": "no",
    "backend": "none",
    "review_areas": ["crypto", "subprocess"],
    "output_tier": "draft",
}


MCP_ANSWERS = {k: v for k, v in ANSWERS.items() if k != "run_python"}  # a model cannot answer it


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    for rel, text in FILES.items():
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    return tmp_path


@pytest.fixture(scope="module")
def target_dir(tmp_path_factory) -> str:
    return str(tmp_path_factory.mktemp("workflow-target"))


def p2r(proj: Path, *args: str):
    return run_cli(*args, "--project", str(proj), "--json")


def at_root(proj: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the CLI the way the briefs say: from the project root, with relative paths."""
    cmd = [sys.executable, "-m", "python2rust", *args, "--project", ".", "--json"]
    return subprocess.run(cmd, cwd=proj, capture_output=True, text=True, timeout=300)


def init(proj: Path, **over: Any):
    f = proj / "answers.json"
    f.write_text(json.dumps({**ANSWERS, **over}), encoding="utf-8")
    return run_cli("init", "--answers", str(f), "--project", str(proj), "--json")


def ready(proj: Path, **over: Any) -> dict[str, Any]:
    assert init(proj, **over).code == 0
    r = p2r(proj, "plan")
    assert r.code == 0, r.err
    return r.json


def read_json(proj: Path, name: str) -> dict[str, Any]:
    return json.loads((proj / ".python2rust" / name).read_text(encoding="utf-8"))


def unit_of(plan: dict[str, Any], uid: str) -> dict[str, Any]:
    return next(u for u in plan["units"] if u["id"] == uid)


# --- init --questions ---------------------------------------------------------------------------


def test_questions_are_valid_and_complete(cli, schema_check):
    r = cli("init", "--questions", "--json")
    doc = r.json
    schema_check("init-questions", doc)
    assert r.code == 0 and "init-questions" in cli("schema").out
    ids = [q["id"] for q in doc["questions"]]
    assert len(ids) == len(set(ids))
    for q in doc["questions"]:
        assert {"id", "question", "why_it_matters", "options", "default", "ask_human"} <= set(q)
        assert isinstance(q["ask_human"], bool) and q["why_it_matters"] and q["question"]
        interview.check_answer(q, q["default"])  # every default is a valid answer
        assert q["options"] and all(o["consequence"] for o in q["options"])
    humans = {q["id"] for q in doc["questions"] if q["ask_human"]}
    assert {"goal", "equivalence", "run_python", "backend", "output_tier"} <= humans
    assert "ask the human" in doc["instructions"].lower()


def test_questions_cover_the_interview_topics():
    ids = {q["id"] for q in interview.QUESTIONS}
    topics = {"goal", "scope", "equivalence", "oracles", "run_python", "backend", "budget_tokens",
              "crate_name", "error_style", "int_overflow", "ordering", "async_http",
              "review_areas", "commit_policy", "output_tier"}  # fmt: skip
    assert topics <= ids
    run_python = interview.BY_ID["run_python"]
    assert run_python["default"] == "no" and "executes" in run_python["why_it_matters"].lower()


# --- init answers -------------------------------------------------------------------------------


def test_unknown_id_and_bad_value_are_exit_2_with_a_precise_message(proj):
    r = run_cli("init", "--answer", "colour=red", "--project", str(proj), "--json")
    assert r.code == 2 and r.json["error"]["kind"] == "usage"
    assert "colour" in r.json["error"]["message"] and "known ids" in r.json["error"]["message"]
    r = run_cli(
        "init", "--answer", "equivalence=bogus", "--defaults", "--project", str(proj), "--json"
    )
    msg = r.json["error"]["message"]
    assert r.code == 2 and "'equivalence'" in msg and "strict, functional, functional-judge" in msg
    for bad, needle in [("budget_tokens=-3", "integer"), ("crate_name=Bad Name", "match"),
                        ("review_areas=auth,magic", "magic"), ("backend=none,cmd", "allowed")]:  # fmt: skip
        r = run_cli("init", "--answer", bad, "--defaults", "--project", str(proj), "--json")
        assert r.code == 2 and needle in r.json["error"]["message"], bad
    assert not (proj / "python2rust.toml").exists()


def test_judge_needs_a_backend(proj):
    r = init(proj, equivalence="functional-judge", backend="none")
    assert r.code == 2 and "backend" in r.json["error"]["message"]


def test_missing_human_answers_are_an_error_unless_defaults(proj, schema_check):
    r = run_cli("init", "--answer", "goal=hot-path", "--project", str(proj), "--json")
    msg = r.json["error"]["message"]
    assert (
        r.code == 2
        and "run_python" in msg
        and "output_tier" in msg
        and "goal" not in msg.split(":")[1]
    )
    r = run_cli("init", "--answer", "goal=hot-path", "--defaults", "--project", str(proj), "--json")
    doc = r.json
    schema_check("init", doc)
    assert r.code == 0 and doc["answers"]["goal"] == "hot-path"
    assert (
        doc["answer_sources"]["goal"] == "answer"
        and doc["answer_sources"]["run_python"] == "default"
    )
    assert (
        "run_python" in doc["needs_human_confirmation"]
        and "goal" not in doc["needs_human_confirmation"]
    )
    # the questions that only apply to a chosen backend are skipped, not asked
    assert doc["answer_sources"]["budget_tokens"] == "skipped"


def test_full_answers_write_toml_and_state(proj, schema_check):
    r = init(proj, backend="cmd", agent_cmd="echo x", output_tier="production")
    assert r.code == 2 and "budget_tokens" in r.json["error"]["message"]  # a backend needs a budget
    r = init(
        proj,
        backend="cmd",
        agent_cmd="echo x",
        output_tier="production",
        budget_tokens=10,
        budget_seconds=5,
    )
    schema_check("init", r.json)
    assert r.code == 0 and r.json["needs_human_confirmation"] == []
    cfg = tomllib.loads((proj / "python2rust.toml").read_text(encoding="utf-8"))
    assert cfg["patch_gate"]["allow"] == [] and cfg["int_overflow"] == "checked"
    assert cfg["agent"]["backend"] == "cmd" and cfg["agent"]["cmd"] == "echo x"
    assert isinstance(cfg["review_patterns"], list) and cfg["review_patterns"]
    state = json.loads((proj / ".python2rust" / "state.json").read_text(encoding="utf-8"))
    assert state["answers"]["output_tier"] == "production" and state["phase"] == "plan needed"
    assert state["tool_version"] and state["created"]
    assert workflow.status_project(str(proj))[0]["phase"] == "plan needed"


def test_generated_toml_is_read_by_the_existing_code(proj):
    from python2rust.agent.patches import gate_allowlist
    from python2rust.verify.equiv.compare import load_profile

    init(proj, equivalence="strict")
    cfg = str(proj / "python2rust.toml")
    assert gate_allowlist(cfg) == []
    assert load_profile(cfg).bigint == "fail" and load_profile(cfg).error_text_ignore is False
    r = run_cli("translate", str(proj / "src/shop/pricing.py"), "--config", cfg, "--json")
    assert r.code == 0, r.err


def test_rerun_refuses_without_force_and_force_keeps_done_units(proj):
    init(proj)
    toml = proj / "python2rust.toml"
    before = toml.read_text(encoding="utf-8")
    r = init(proj, goal="prototype")
    msg = r.json["error"]["message"]
    assert r.code == 2 and "python2rust.toml" in msg and "state.json" in msg and "--force" in msg
    assert toml.read_text(encoding="utf-8") == before
    state_file = proj / ".python2rust" / "state.json"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    state["done"]["shop"] = {"review_pending": [], "caveats": [], "not_verified": []}
    state_file.write_text(json.dumps(state), encoding="utf-8")
    f = proj / "answers.json"
    r = run_cli(
        "init",
        "--answers",
        str(f),
        "--answer",
        "goal=prototype",
        "--force",
        "--project",
        str(proj),
        "--json",
    )
    assert r.code == 0 and r.json["kept_done"] == ["shop"]
    assert json.loads(state_file.read_text(encoding="utf-8"))["answers"]["goal"] == "prototype"


# --- plan ---------------------------------------------------------------------------------------


def test_plan_orders_units_by_dependency_and_groups_the_cycle(proj, schema_check):
    doc = ready(proj)
    schema_check("plan", doc)
    order = doc["order"]
    assert doc["cycles"] == [["shop.a", "shop.b"]]
    assert "shop.a+shop.b" in order and "shop.a" not in order
    assert order.index("shop.pricing") < order.index("shop.cart")
    assert order.index("shop.errors") < order.index("shop.cart")
    cart = unit_of(doc, "shop.cart")
    assert cart["depends_on"] == ["shop.errors", "shop.pricing"]
    assert cart["level"] == 1 and unit_of(doc, "shop.pricing")["level"] == 0
    levels = [unit_of(doc, i)["level"] for i in order]
    assert levels == sorted(levels)  # leaves first
    assert unit_of(doc, "shop.a+shop.b")["risk"]["cycle"] is True
    assert (proj / ".python2rust" / "plan.json").is_file()
    again = p2r(proj, "plan").json  # deterministic
    assert again == doc


def test_plan_finds_tests_and_static_facts(proj):
    doc = ready(proj)
    assert unit_of(doc, "shop.cart")["tests"] == ["tests/test_cart.py"]
    assert unit_of(doc, "shop.pricing")["tests"] == []
    cart, errors = unit_of(doc, "shop.cart"), unit_of(doc, "shop.errors")
    assert cart["async_functions"] == 1 and cart["try_blocks"] == 1
    assert cart["risk"]["dynamic"] == ["getattr"] and "subprocess" in cart["risk"]["io"]
    assert cart["risk"]["areas"] == ["subprocess"]
    assert errors["exception_classes"] == ["OutOfStock", "ShopError"]
    assert unit_of(doc, "shop.secure")["risk"]["areas"] == ["crypto"]
    assert cart["size"]["functions"] == 2 and cart["coverage"]["functions_total"] == 2
    assert cart["difficulty"]["score"] > unit_of(doc, "shop.pricing")["difficulty"]["score"]
    assert cart["difficulty"]["reasons"]
    review = unit_of(doc, "shop.secure")["coverage"]["needs_review_todos"]
    assert review and all("hashlib" in t["reason"] or "crypto" in t["reason"] for t in review)
    assert doc["core"]["name"] == "python2rust.core"


def test_plan_keep_python_and_unparsable(proj):
    init(proj, keep_python=["src/shop/pricing.py"])
    (proj / "src/shop/broken.py").write_text("def f(:\n", encoding="utf-8")
    r = p2r(proj, "plan")
    doc = r.json
    assert r.code == 1 and doc["ok"] is False
    assert doc["unparsable"][0]["file"] == "src/shop/broken.py"
    assert doc["kept_python"] == ["shop.pricing"] and "shop.pricing" not in doc["order"]
    assert unit_of(doc, "shop.cart")["depends_on_python"] == ["shop.pricing"]


def test_plan_needs_init_and_a_real_scope(proj):
    r = p2r(proj, "plan")
    assert r.code == 2 and "init" in r.json["error"]["message"]
    init(proj)
    r = p2r(proj, "plan", str(proj.parent / "elsewhere"))
    assert r.code == 2


def test_nothing_executes_the_users_code(proj):
    marker = proj / "marker.txt"
    evil = f"open({str(marker)!r}, 'w').write('ran')\n\n\ndef f() -> int:\n    return 1\n"
    (proj / "src/shop/evil.py").write_text(evil, encoding="utf-8")
    (proj / "src/shop/uses_evil.py").write_text("import shop.evil\n", encoding="utf-8")
    ready(proj)
    assert p2r(proj, "next").code == 0
    p2r(proj, "done", "shop.evil")
    p2r(proj, "status")
    assert not marker.exists()


# --- next ----------------------------------------------------------------------------------------


def test_done_requires_explicit_judged_acceptance(tmp_path):
    answers = {
        **ANSWERS,
        "equivalence": "functional-judge",
        "backend": "cmd",
        "agent_cmd": "echo",
        "model": "",
    }
    config = tmp_path / "python2rust.toml"
    config.write_text("[equivalence]\n", encoding="utf-8")
    assert not finish._equiv_options(answers, str(config), tmp_path).judged_accepted
    config.write_text("[equivalence]\naccept_judged = true\n", encoding="utf-8")
    assert finish._equiv_options(answers, str(config), tmp_path).judged_accepted


def test_next_is_a_self_contained_brief_and_writes_porting_md(proj, schema_check):
    ready(proj)
    r = p2r(proj, "next")
    doc = r.json
    schema_check("next", doc)
    assert r.code == 0 and doc["complete"] is False and doc["remaining"] == 6
    uid = doc["unit"]["id"]
    assert p2r(proj, "next").json["unit"]["id"] == uid  # idempotent until done
    steps = {c["step"]: c["command"] for c in doc["commands"]}
    assert list(steps) == ["port", "todos", "apply", "verify", "review", "done"]
    assert steps["done"].startswith("python2rust done ")
    assert "--level check" in steps["verify"] and "--config python2rust.toml" in steps["port"]
    assert "--agent" not in steps["port"] and "dry run" in doc["commands"][0]["purpose"]
    assert doc["markdown"].startswith(f"# Next unit: {uid}")
    text = (proj / "PORTING.md").read_text(encoding="utf-8")
    assert "## Decisions for the whole port" in text
    for u in read_json(proj, "plan.json")["units"]:
        assert f"## Unit: {u['id']}" in text
    r = run_cli("next", "--project", str(proj))  # non-JSON output is the markdown
    assert r.code == 0 and r.out.startswith("# Next unit:")


def test_porting_md_keeps_human_notes_and_refreshes_generated_blocks(proj):
    ready(proj)
    p2r(proj, "next")
    path = proj / "PORTING.md"
    path.write_text(
        path.read_text(encoding="utf-8") + "\nHUMAN NOTE: keep Decimal.\n", encoding="utf-8"
    )
    state_file = proj / ".python2rust" / "state.json"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    state["answers"]["int_overflow"] = "wrapping"
    state_file.write_text(json.dumps(state), encoding="utf-8")
    p2r(proj, "next")
    text = path.read_text(encoding="utf-8")
    assert "HUMAN NOTE: keep Decimal." in text and "wrapping arithmetic" in text
    assert text.count("<!-- python2rust:begin global -->") == 1


def test_brief_follows_the_answers(proj):
    ready(proj, run_python="yes", output_tier="production", equivalence="strict", backend="cmd",
          agent_cmd="my-agent", budget_tokens=1000, budget_seconds=60)  # fmt: skip
    doc = p2r(proj, "next").json
    steps = {c["step"]: c["command"] for c in doc["commands"]}
    assert "--agent cmd" in steps["port"] and "--budget-tokens 1000" in steps["port"]
    assert "--level equiv" in steps["verify"] and "--compare strict" in steps["verify"]
    assert "--run-python" in steps["verify"]
    acc = " ".join(doc["acceptance"])
    assert "clippy" in acc and "byte for byte" in acc
    draft = ready_brief(proj, output_tier="draft", run_python="no")
    assert "clippy" not in " ".join(draft["acceptance"])


def ready_brief(proj: Path, **over: Any) -> dict[str, Any]:
    r = run_cli("init", "--answer", "output_tier=" + over["output_tier"], "--answer",
                "run_python=" + over["run_python"], "--force", "--defaults",
                "--project", str(proj), "--json")  # fmt: skip
    assert r.code == 0, r.err
    return p2r(proj, "next").json


# --- done ---------------------------------------------------------------------------------------


def test_done_refuses_while_a_todo_is_left_and_unknown_unit_is_exit_2(
    proj, schema_check, target_dir
):
    ready(proj)
    r = p2r(proj, "done", "shop.cart", "--target-dir", target_dir, "--offline")
    doc = r.json
    schema_check("done", doc)
    assert r.code == 1 and doc["ok"] is False and doc["recorded"] is False
    todo = [m for m in doc["missing"] if m["rung"] == "todo"]
    assert len(todo) >= 2 and all(m["id"] and m["line"] and m["file"] for m in todo)
    assert {m["line"] for m in todo} & {10, 13}  # `total` (async/try) and `dyn` (getattr)
    assert "shop.cart" not in json.loads((proj / ".python2rust/state.json").read_text())["done"]
    r = p2r(proj, "done", "no.such.unit")
    assert (
        r.code == 2
        and "unknown unit" in r.json["error"]["message"]
        and "shop.cart" in r.json["error"]["message"]
    )


def _fake(**r: Any):
    base = {"level": "check", "required_rungs": ["check"], "rungs": {"check": "pass"}, "missing": [],
            "not_verified": [], "caveats": [], "review_pending": []}  # fmt: skip
    return lambda *a, **k: {**base, **r}


def test_done_records_only_when_nothing_is_missing(proj, monkeypatch):
    ready(proj)
    root = str(proj)
    miss = [{"rung": "check", "file": "src/shop/pricing.py", "status": "fail", "reason": "E0308"}]
    monkeypatch.setattr(finish, "verify_unit", _fake(missing=miss, rungs={"check": "fail"}))
    doc, code = workflow.done_unit(root, "shop.pricing")
    assert code == 1 and doc["missing"] == miss
    assert workflow.status_project(root)[0]["blockers"]
    monkeypatch.setattr(finish, "verify_unit", _fake())
    doc, code = workflow.done_unit(root, "shop.pricing")
    assert code == 0 and doc["recorded"] is True
    state = read_json(proj, "state.json")
    assert "shop.pricing" in state["done"] and not state["attempts"]


def test_rungs_follow_the_tier_and_the_python_permission():
    a = {"output_tier": "production", "run_python": "yes"}
    level, required, nv = finish.rungs_for(a, run_python=True)
    assert level == "equiv" and required == ["check", "clippy", "test", "equiv"] and nv == []
    level, required, nv = finish.rungs_for({**a, "run_python": "no"}, run_python=True)
    assert level == "test" and "equiv" not in required and nv[0]["rung"] == "equiv"
    assert "run_python=no" in nv[0]["reason"]
    level, required, nv = finish.rungs_for(a, unit_id="shop.cart")  # no flag on this run
    assert level == "test" and "equiv" not in required
    assert nv[0]["command"] == "python2rust done shop.cart --project . --run-python --json"
    assert "--run-python" in nv[0]["reason"]
    assert finish.rungs_for({"output_tier": "draft", "run_python": "yes"}, run_python=True)[:2] == (
        "check",
        ["check"],
    )
    level, required, _ = finish.rungs_for(
        {"output_tier": "verified", "run_python": "no"}, run_python=True
    )
    assert (level, required) == ("check", ["check"])


def test_done_states_what_could_not_be_verified(proj, monkeypatch):
    ready(proj, output_tier="verified", run_python="no")
    seen = {}

    def fake(root, plan, unit, a, **k):
        seen.update(k)
        return _fake(
            not_verified=[
                {"rung": "equiv", "reason": "you did not allow running your Python (run_python=no)"}
            ]
        )()

    monkeypatch.setattr(finish, "verify_unit", fake)
    doc, code = workflow.done_unit(str(proj), "shop.pricing")
    assert code == 0 and doc["not_verified"][0]["rung"] == "equiv"
    s = workflow.status_project(str(proj))[0]
    assert s["progress"]["units_with_caveats"] == 1


@needs_cargo
def test_done_passes_for_a_clean_unit_with_real_cargo(proj, target_dir):
    ready(proj)
    r = p2r(proj, "done", "shop.pricing", "--target-dir", target_dir, "--offline")
    assert r.code == 0, (r.out, r.err)
    assert r.json["rungs"] == {"check": "pass"} and r.json["recorded"] is True
    assert (
        any(n["rung"] == "equiv" for n in r.json["not_verified"]) is False
    )  # draft tier needs no equiv


AGENT = """\
import json, re, sys

req = json.load(sys.stdin)
fn = req["task"]["rust"]["function"]  # the generated signature: answer with a body of its type
ret = fn.split("->", 1)[1].split("{")[0].strip() if "->" in fn else ""
value = "Ok(0)" if ret.startswith("Result<i64") else "0" if ret == "i64" else "()"
params = re.findall(r"(\\w+)\\s*:(?!:)", fn.split("(", 1)[1].rsplit(")", 1)[0].split("{")[0])
# a body that uses its inputs: a bare constant is a placeholder the gate rejects
uses = f"let _inputs = ({', '.join('&' + p for p in params)},);\\n" if params else ""
print(json.dumps({"replacement": uses + value, "tokens": 100}))
"""


def brief_argv(brief: dict[str, Any], step: str, target_dir: str) -> list[str]:
    """A brief command exactly as printed, as an argv for this interpreter (+ offline cargo)."""
    argv = shlex.split(next(c["command"] for c in brief["commands"] if c["step"] == step))
    assert argv[0] == "python2rust"
    extra = (
        ["--offline", "--target-dir", target_dir]
        if step in ("port", "verify", "done", "apply")
        else []
    )
    return [sys.executable, "-m", "python2rust", *argv[1:], *extra]


def run_brief(proj: Path, argv: list[str]) -> tuple[int, dict[str, Any]]:
    r = subprocess.run(argv, cwd=proj, capture_output=True, text=True, timeout=600)
    return r.returncode, json.loads(r.stdout) if r.stdout.lstrip().startswith("{") else {
        "err": r.stderr
    }


def promote_the_ports_fixes(
    proj: Path, brief: dict[str, Any], port: dict[str, Any], target_dir: str, schema_check
) -> None:
    """`port` only proves a model's fix compiles: it is stored unverified, `done` refuses the unit,
    and each fix is promoted by the brief's own `apply` (project tests, gate, equivalence rule)."""
    fixes = port["unverified_patches"]
    for f in fixes:
        stored = read_patch_record(proj, f["id"])
        assert stored["status"] == "unverified" and stored["author"].startswith("port:")
    if not fixes:
        return
    code, refused = run_brief(proj, brief_argv(brief, "done", target_dir))
    schema_check("done", refused)
    assert code == 1 and refused["recorded"] is False
    assert {m["id"] for m in refused["missing"] if m["rung"] == "patches"} == {
        f["id"] for f in fixes
    }
    for f in fixes:
        argv = brief_argv(brief, "apply", target_dir)
        argv[argv.index("TODO_ID")] = f["id"]
        argv[argv.index("FILE")] = f["patch_path"]
        code, applied = run_brief(proj, argv)
        assert code == 0 and applied["status"] == "accepted", (f, applied)
        assert applied["equiv"]["status"] in ("opted-out", "not-applicable")  # run_python=no
        assert read_patch_record(proj, f["id"])["status"] == "accepted"


def read_patch_record(proj: Path, pid: str) -> dict[str, Any]:
    return json.loads((proj / ".python2rust/patches" / f"{pid}.json").read_text(encoding="utf-8"))


def crate_file(unit: dict[str, Any], rel: str) -> str:
    """Where a unit's module lives in the crate: src/shop/cart.py -> shop/cart.rs, __init__ -> mod.rs."""
    p = Path(rel).relative_to("src")
    return (p.parent / ("mod.rs" if p.stem == "__init__" else p.stem + ".rs")).as_posix()


def assert_the_crate_is_the_project(proj: Path, plan: dict[str, Any], target_dir: str) -> None:
    crate = proj / "rust" / "ported"
    lib = (crate / "src" / "lib.rs").read_text(encoding="utf-8")
    assert "pub mod shop;" in lib  # shop/__init__.py is `mod shop`, not src/mod.rs
    assert not (crate / "src" / "mod.rs").exists() and not (crate / "src" / "pricing.rs").exists()
    package = (crate / "src" / "shop" / "mod.rs").read_text(encoding="utf-8")
    for name in ("a", "b", "cart", "errors", "pricing", "secure"):
        assert f"pub mod {name};" in package, name  # every done unit, orphaned by none
    cart = (crate / "src" / "shop" / "cart.rs").read_text(encoding="utf-8")
    assert "use crate::shop::pricing::add;" in cart  # the cross-unit import resolves
    assert (
        "unknown function add" not in cart and "PY2RS019: call to unknown function add" not in cart
    )
    check = subprocess.run(
        ["cargo", "check", "--offline", "--target-dir", target_dir],
        cwd=crate, capture_output=True, text=True, timeout=600,
    )  # fmt: skip
    assert check.returncode == 0, check.stderr[-2000:]  # the whole crate compiles


@needs_cargo
def test_whole_flow_with_a_fake_agent(proj, tmp_path_factory, target_dir, schema_check):
    """init -> plan -> next -> port -> verify -> done, running the brief's own commands, real cargo."""
    agent = tmp_path_factory.mktemp("agent") / "agent.py"
    agent.write_text(AGENT, encoding="utf-8")
    init(proj, backend="cmd", agent_cmd=f"{sys.executable} {agent}", budget_tokens=100000,
         budget_seconds=600)  # fmt: skip
    assert p2r(proj, "status").json["phase"] == "plan needed"
    plan = p2r(proj, "plan").json
    assert p2r(proj, "status").json["phase"] == "porting"
    seen = []
    with_todos = {"shop.cart", "shop.secure"}  # getattr and try/except; hashlib (needs a human)
    for _ in range(10):
        brief = p2r(proj, "next").json
        schema_check("next", brief)
        if brief["complete"]:
            break
        uid = brief["unit"]["id"]
        seen.append(uid)
        steps = {c["step"]: c["command"] for c in brief["commands"]}
        assert "--agent cmd" in steps["port"] and "--budget-tokens 100000" in steps["port"]
        if uid in with_todos:  # honest refusal before anything was ported
            code, refused = run_brief(proj, brief_argv(brief, "done", target_dir))
            schema_check("done", refused)
            assert code == 1 and refused["recorded"] is False and refused["tier"] is None
            assert refused["missing"] and {m["rung"] for m in refused["missing"]} == {"todo"}
            assert uid not in read_json(proj, "state.json")["done"]
            status = p2r(proj, "status").json
            assert status["phase"] == "verifying" and uid in status["next_command"]
            assert any("was refused" in b for b in status["blockers"])
        code, port = run_brief(proj, brief_argv(brief, "port", target_dir))
        assert code == 0 and port["status"] == "converged", port
        promote_the_ports_fixes(proj, brief, port, target_dir, schema_check)
        _, verify = run_brief(proj, brief_argv(brief, "verify", target_dir))
        # parse and check pass for every file (the `fmt` rung is not judged here: an applied patch
        # body is spliced without rustfmt's indentation, a patch-pipeline matter outside `done`)
        for fl in verify["files"]:
            assert fl["rungs"]["parse"]["status"] == fl["rungs"]["check"]["status"] == "pass", uid
        code, done = run_brief(proj, brief_argv(brief, "done", target_dir))
        schema_check("done", done)
        assert code == 0 and done["recorded"] is True, (uid, done["missing"])
        assert done["rungs"] == {"check": "pass"} and done["not_verified"] == []
        assert done["tier"] == "compiled" and done["requested_tier"] == "draft"
        # the crate is the whole project: every unit done so far is still in it, under its own path
        crate = proj / "rust" / "ported" / "src"
        for finished in seen:
            for rel in unit_of(plan, finished)["files"]:
                assert (crate / crate_file(unit_of(plan, finished), rel)).is_file(), (uid, finished)
    assert seen == p2r(proj, "plan").json["order"]  # units were worked leaves first
    assert_the_crate_is_the_project(proj, plan, target_dir)
    final = p2r(proj, "status").json
    schema_check("status", final)
    assert final["phase"] == "complete" and final["next_command"] is None
    assert final["progress"]["units_done"] == final["progress"]["units_total"] == 6
    assert final["progress"]["units_by_tier"]["compiled"] == 6
    # the hashlib function was patched by an agent: it waits for a human, who confirms with --reviewed
    assert final["review_queue"]["units"] == ["shop.secure"]
    assert any("wait for a human" in b for b in final["blockers"])
    r = p2r(proj, "done", "shop.secure", "--reviewed", "--target-dir", target_dir, "--offline")
    assert r.code == 0 and r.json["reviewed"] is True, r.json["missing"]
    assert p2r(proj, "status").json["review_queue"]["units"] == []


@needs_cargo
def test_flow_with_the_equivalence_tier_records_what_ran(proj, target_dir, schema_check):
    """A verified-tier unit is `verified` only when the equivalence rung really ran."""
    # a comparison cannot overflow, so the (default) bigint rule has nothing to fail on
    (proj / "src/shop/pricing.py").write_text(
        "def add(a: int, b: int) -> bool:\n    return a < b\n", encoding="utf-8"
    )
    ready(proj, output_tier="verified", run_python="yes")
    brief = p2r(proj, "next").json
    assert brief["unit"]["id"] == "shop"  # the empty package module comes first
    for uid in ("shop.pricing",):
        no_flag = p2r(proj, "done", uid, "--target-dir", target_dir, "--offline")
        assert no_flag.code == 0, (no_flag.out, no_flag.err)
        assert no_flag.json["tier"] == "compiled" and no_flag.json["rungs"] == {"check": "pass"}
        assert "--run-python" in no_flag.json["not_verified"][0]["command"]
        flagged = p2r(proj, "done", uid, "--run-python", "--target-dir", target_dir, "--offline")
        schema_check("done", flagged.json)
        assert flagged.code == 0, (flagged.out, flagged.err)
        assert flagged.json["tier"] == "verified" and flagged.json["rungs"]["equiv"] == "pass"
        assert flagged.json["not_verified"] == []
        assert read_json(proj, "state.json")["done"][uid]["tier"] == "verified"


# --- status -------------------------------------------------------------------------------------


def test_status_transitions(proj, monkeypatch, schema_check):
    root = str(proj)
    doc = workflow.status_project(root)[0]
    schema_check("status", doc)
    assert (
        doc["phase"] == "init needed"
        and doc["next_command"] == "python2rust init --questions --json"
    )
    init(proj)
    doc = workflow.status_project(root)[0]
    assert doc["phase"] == "plan needed" and doc["next_command"] == "python2rust plan --json"
    plan = p2r(proj, "plan").json
    doc = workflow.status_project(root)[0]
    assert doc["phase"] == "porting" and doc["current_unit"] == plan["order"][0]
    assert doc["next_command"] == "python2rust next --json"
    assert doc["progress"]["units_total"] == 6 and doc["progress"]["units_done"] == 0
    first = plan["order"][0]
    miss = [{"rung": "check", "file": "f", "reason": "r"}]
    monkeypatch.setattr(finish, "verify_unit", _fake(missing=miss))
    workflow.done_unit(root, first)
    doc = workflow.status_project(root)[0]
    assert doc["phase"] == "verifying" and first in doc["next_command"]
    assert any("was refused" in b for b in doc["blockers"])
    pend = [
        {
            "id": "T1",
            "file": "src/shop/secure.py",
            "line": 5,
            "reason": "uses hashlib",
            "state": "patched",
        }
    ]
    monkeypatch.setattr(finish, "verify_unit", _fake(review_pending=pend))
    for uid in plan["order"]:
        workflow.done_unit(root, uid)
    doc = workflow.status_project(root)[0]
    schema_check("status", doc)
    assert (
        doc["phase"] == "complete" and doc["next_command"] is None and doc["current_unit"] is None
    )
    assert doc["review_queue"]["units"] == sorted(plan["order"])
    assert doc["review_queue"]["todos"][0]["state"] == "awaiting-human"
    assert workflow.next_unit(root)[0]["complete"] is True


def test_status_reports_defaulted_human_questions_and_stale_plan(proj):
    run_cli("init", "--defaults", "--project", str(proj), "--json")
    p2r(proj, "plan")
    doc = p2r(proj, "status").json
    assert {q["id"] for q in doc["open_questions"]} >= {"goal", "run_python", "output_tier"}
    assert not doc["warnings"] or all("changed" not in w for w in doc["warnings"])
    (proj / "src/shop/pricing.py").write_text("X: int = 2\n", encoding="utf-8")
    assert any("changed since the plan" in w for w in p2r(proj, "status").json["warnings"])


def test_corrupt_state_is_an_error_not_a_reset(proj):
    init(proj)
    (proj / ".python2rust" / "state.json").write_text("{nope", encoding="utf-8")
    r = p2r(proj, "status")
    assert r.code == 2 and "state.json" in r.json["error"]["message"]


def test_unit_commands_need_the_earlier_phase(proj):
    for cmd in (["next"], ["done", "x"]):
        r = p2r(proj, *cmd)
        assert r.code == 2 and "init" in r.json["error"]["message"]
    init(proj)
    assert p2r(proj, "next").code == 2


def test_init_without_arguments_is_a_usage_error(proj):
    assert run_cli("init", "--project", str(proj), "--json").code == 2
    r = run_cli("init", "--questions", "--defaults", "--json")
    assert r.code == 2


# --- MCP ----------------------------------------------------------------------------------------


def _mcp(proj: Path, allow_compile: bool = False):
    pytest.importorskip("mcp")
    from python2rust.server.mcp_server import build_server
    from tests import test_mcp

    server = build_server(str(proj), allow_compile=allow_compile)
    return lambda name, args=None: test_mcp.call(server, name, args or {}), server


def test_mcp_tools_are_listed_with_descriptions(proj):
    _call, server = _mcp(proj)
    import anyio

    from tests import test_mcp

    async def go():
        async with test_mcp.session(server) as client:
            return (await client.list_tools()).tools

    tools = {t.name: t for t in anyio.run(go)}
    assert {"init_questions", "init_apply", "plan", "next_unit", "mark_done", "status"} <= set(
        tools
    )
    for name in ("init_questions", "init_apply", "plan", "next_unit", "mark_done", "status"):
        assert len(tools[name].description or "") > 150
    assert "ONE message" in tools["init_questions"].description


def test_mcp_flow_is_the_cli_json_and_stays_in_the_root(proj, schema_check, monkeypatch):
    call, _ = _mcp(proj, allow_compile=True)
    q = call("init_questions")
    schema_check("init-questions", q)
    bad = call("init_apply", {"answers": {"goal": "nope"}})
    assert bad["ok"] is False and "'goal'" in bad["error"]["message"]
    doc = call("init_apply", {"answers": MCP_ANSWERS})
    schema_check("init", doc)
    again = call("init_apply", {"answers": MCP_ANSWERS})
    assert again["ok"] is False and "already initialised" in again["error"]["message"]
    outside = call("plan", {"paths": ["../elsewhere"]})
    assert outside["ok"] is False and "outside the allowed root" in outside["error"]["message"]
    plan = call("plan")
    schema_check("plan", plan)
    assert plan == p2r(proj, "plan").json
    nxt = call("next_unit")
    schema_check("next", nxt)
    assert (proj / "PORTING.md").is_file() and nxt["unit"]["id"] == plan["order"][0]
    monkeypatch.setattr(finish, "verify_unit", _fake())
    done = call("mark_done", {"unit": nxt["unit"]["id"]})
    schema_check("done", done)
    assert done["recorded"] is True
    assert call("status")["progress"]["units_done"] == 1


def test_mcp_mark_done_needs_allow_compile_and_never_runs_python(proj):
    call, _ = _mcp(proj, allow_compile=False)
    call("init_apply", {"answers": MCP_ANSWERS})
    call("plan")
    r = call("mark_done", {"unit": "shop.pricing"})
    assert r["ok"] is False and "--allow-compile" in r["error"]["message"]


# --- docs ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "doc", ["README.md", "AGENTS.md", "llms.txt", "src/python2rust/skill/SKILL.md"]
)
def test_every_front_door_document_carries_the_whole_flow(doc):
    text = (Path(__file__).parent.parent / doc).read_text(encoding="utf-8")
    for needle in (
        "init --questions",
        "init --answers",
        "plan",
        "next",
        "done",
        "status",
        "ONE message",
    ):
        assert needle in text, f"{doc} lacks {needle!r}"
    assert "Planned for 0.1" not in text


@pytest.mark.parametrize("doc", ["README.md", "AGENTS.md", "src/python2rust/skill/SKILL.md"])
def test_docs_say_done_needs_run_python_and_that_tiers_reflect_what_ran(doc):
    text = (Path(__file__).parent.parent / doc).read_text(encoding="utf-8")
    assert "done UNIT --run-python" in text, doc
    assert "compiled" in text and "tested" in text, doc


def test_readme_todo_examples_use_real_core_ids():
    import re

    text = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")
    assert not re.search(r'"id": "T\d+"', text) and "for T1" not in text
    assert re.search(r'"id": "t[0-9a-f]{8}"', text)
