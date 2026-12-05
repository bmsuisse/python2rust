"""`apply` and `done` judge a fix against the project: every test that imports the unit runs, however
the unit was named on the command line, and `done` re-runs the rungs instead of trusting the store.

Synthetic projects in tmp_path; real cargo (the tests are skipped without it).
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from python2rust.agent.patches import PatchStore, sha
from tests.conftest import run_cli
from tests.test_workflow_gates import make

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")

PRICING = 'def net(price: int, qty: int) -> int:\n    return eval("price * qty")\n'
TEST = "from shop.pricing import net\n\n\ndef test_net():\n    assert net(3, 4) == 12\n"
RIGHT = "return price * qty"
WRONG = "return price * qty + 1"  # compiles, and the test of the project catches it
FLAT = {"shop/__init__.py": "", "shop/pricing.py": PRICING, "tests/test_pricing.py": TEST}
SRC = {"src/shop/__init__.py": "", "src/shop/pricing.py": PRICING, "tests/test_pricing.py": TEST}


@pytest.fixture(scope="module")
def target(tmp_path_factory) -> str:
    return str(tmp_path_factory.mktemp("apply-target"))


def todo_id(proj: Path, *args: str) -> str:
    todos = run_cli("todos", *args, "--project", str(proj), "--json").json["todos"]
    return todos[0]["id"]


def apply(proj: Path, tid: str, body: str, target: str, *args: str):
    patch = proj / "patch.rs"
    patch.write_text(body, encoding="utf-8")
    return run_cli(
        "apply", tid, "--patch", str(patch), "--project", str(proj), "--no-equiv", "--offline",
        "--target-dir", target, "--json", *args,
    )  # fmt: skip


def stored(proj: Path, tid: str) -> bool:
    return (proj / ".python2rust" / "patches" / f"{tid}.rs").exists()


@needs_cargo
@pytest.mark.parametrize(
    ("files", "scope", "source"),
    [(FLAT, ".", "shop/pricing.py"), (SRC, "src", "src/shop/pricing.py")],
)
@pytest.mark.parametrize("how", ["unit", "single-source", "no-source"])
def test_a_wrong_fix_is_rejected_by_the_projects_tests_however_apply_is_called(
    tmp_path, target, files, scope, source, how
):
    """The review's repro: `--source <one file>` used to test the module alone and accept `+ 1`."""
    proj = make(tmp_path, files, scope=[scope])
    tid = todo_id(proj, "--unit", "shop.pricing")
    how_args = {
        "unit": ["--unit", "shop.pricing"],
        "single-source": ["--source", str(proj / source)],
        "no-source": [],
    }[how]
    bad = apply(proj, tid, WRONG, target, *how_args)
    assert bad.code == 4 and bad.json["status"] == "failed", bad.out
    failed = bad.json["verification"]["tests"]["failed"]
    assert [t["file"] for t in failed] == ["tests/test_pricing.py"]
    assert "project's tests fail" in bad.json["reason"] and not stored(proj, tid)
    good = apply(proj, tid, RIGHT, target, *how_args)
    assert good.code == 0 and good.json["status"] == "accepted", good.out
    ran = good.json["verification"]["tests"]
    assert [t["file"] for t in ran["passed"]] == [
        "tests/test_pricing.py"
    ]  # the test of the project
    assert stored(proj, tid)


@needs_cargo
def test_a_single_file_below_a_translated_directory_is_still_judged_with_the_directory(
    tmp_path, target
):
    """No workflow at all: `translate -o DIR` remembers DIR, so one --source file means DIR."""
    proj = tmp_path
    for rel, text in FLAT.items():
        f = proj / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    out = proj / "out"
    r = run_cli("translate", str(proj), "-o", str(out), "--project", str(proj), "--json")
    todos = r.json["files"]
    tid = next(t["id"] for e in todos if e["file"].endswith("pricing.py") for t in e["todos"])
    bad = apply(proj, tid, WRONG, target, "--source", str(proj / "shop" / "pricing.py"))
    assert bad.code == 4 and "project's tests fail" in bad.json["reason"], bad.out
    assert not stored(proj, tid)


def plant(proj: Path, tid: str, body: str) -> None:
    """A wrong fix written into the store by hand, with a correct hash: a hostile or stale store."""
    PatchStore(proj).save(
        tid, body, {"kind": "function-body", "status": "accepted", "file": "shop/pricing.py",
                    "python_snippet_sha256": sha(PRICING.strip()), "author": "hand",
                    "verified_level": "check"},
    )  # fmt: skip


@needs_cargo
def test_done_reruns_the_rungs_and_does_not_trust_an_accepted_patch_in_the_store(tmp_path, target):
    proj = make(tmp_path, FLAT, scope=["."], output_tier="production")
    tid = todo_id(proj, "--unit", "shop.pricing")
    first = apply(proj, tid, RIGHT, target, "--unit", "shop.pricing")
    assert first.code == 0, first.out
    ok = run_cli("done", "shop.pricing", "--project", str(proj), "--offline", "--target-dir", target,
                 "--json")  # fmt: skip
    assert ok.json["rungs"].get("test") == "pass", ok.json["missing"]  # the project's test ran
    # now the store says "accepted" for a body that breaks the test: done runs the test itself
    plant(proj, tid, WRONG)
    bad = run_cli("done", "shop.pricing", "--project", str(proj), "--offline", "--target-dir", target,
                  "--json")  # fmt: skip
    assert bad.code == 1 and bad.json["recorded"] is False
    assert any(m["rung"] == "test" for m in bad.json["missing"]), bad.json["missing"]
    assert bad.json["rungs"].get("test") == "fail" and bad.json["tier"] is None


def _brief_apply(proj: Path) -> list[str]:
    from python2rust.workflow import state

    brief = state.next_unit(str(proj))[0]
    return next(c["command"] for c in brief["commands"] if c["step"] == "apply").split()


def test_the_briefs_apply_command_names_the_unit_not_a_file(tmp_path):
    proj = make(tmp_path, SRC, scope=["src"])
    words: list[Any] = _brief_apply(proj)
    assert "--unit" in words and "--source" not in words
    assert words[words.index("--unit") + 1] == "shop"
