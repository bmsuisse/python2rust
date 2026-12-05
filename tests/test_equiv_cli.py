"""`verify --level equiv` and `apply --run-python` through the CLI, on the bundled stub core."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from tests.conftest import run_cli

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")

# One TODO each (a called lambda, which the core cannot translate): pure, runnable, needs_review ("token").
BUMP = "def bump(x: int) -> int:\n    return (lambda token: abs(token) + 1)(x)\n"
# No doctest here: the core would translate it into a Rust #[test], and apply would reject the patch
# at the test rung before the equivalence rung runs. The outputs differ only by trailing whitespace.
TAG = "def tag(s: str) -> str:\n    return (lambda token: token + ' ')(s)\n"  # Python pads with a space
JUDGE = (
    "import json, sys\n"
    "json.load(sys.stdin)\n"
    "print(json.dumps({'verdict': 'same', 'reason': 'only whitespace differs', 'confidence': 0.9}))\n"
)


@pytest.fixture(scope="module")
def target_dir(tmp_path_factory):
    return str(tmp_path_factory.mktemp("equiv-cli-target"))


def test_equiv_without_run_python_is_a_usage_error(cli, schema_check, clean_py):
    r = cli("verify", str(clean_py), "--level", "equiv", "--json")
    assert r.code == 2
    doc = r.json
    schema_check("error", doc)
    assert doc["error"]["kind"] == "usage" and "--run-python" in doc["error"]["message"]
    assert "EXECUTES" in doc["error"]["message"] or "executes" in doc["error"]["message"].lower()
    plain = cli("verify", str(clean_py), "--level", "equiv")
    assert plain.code == 2 and "--run-python" in plain.err and plain.out == ""


def test_no_execution_flag_means_nothing_runs(cli, tmp_path, clean_py):
    marker = tmp_path / "ran.txt"
    py = tmp_path / "side.py"
    py.write_text(
        f"open({str(marker)!r}, 'w').write('x')\n\ndef f(a: int) -> int:\n    return a\n",
        encoding="utf-8",
    )
    assert cli("verify", str(py), "--level", "equiv").code == 2
    assert not marker.exists()
    cli("verify", str(py), "--level", "check", "--json")  # lower levels never execute either
    assert not marker.exists()


def report_cfg(tmp_path: Path) -> str:
    """These tests are about other things than ints beyond i64: list that drift, do not fail on it."""
    cfg = tmp_path / "report.toml"
    cfg.write_text('[equivalence]\nbigint = "report"\n', encoding="utf-8")
    return str(cfg)


@needs_cargo
def test_run_python_warns_even_when_quiet_and_passes_the_stub_function(
    cli, schema_check, clean_py, target_dir, tmp_path
):
    r = cli("verify", str(clean_py), "--level", "equiv", "--run-python", "--quiet", "--json",
        "--project", str(tmp_path), "--target-dir", target_dir, "--equiv-inputs", "20",
        "--config", report_cfg(tmp_path))  # fmt: skip
    assert "WARNING" in r.err and "EXECUTES" in r.err  # a safety notice, not commentary
    doc = r.json
    schema_check("verify", doc)
    (fn,) = doc["files"][0]["functions"]
    assert (
        fn["equiv"] == "passed"
        and fn["equiv_inputs"] >= 20
        and fn["highest_rung"] in ("equiv", "clippy")
    )
    s = doc["summary"]
    assert s["equivalent_by_rules"] == 1 and s["functionally_equivalent"] == 1
    assert doc["equiv"]["judge"]["mode"] == "dry-run" and doc["judged"] == []
    assert r.code in (0, 1)  # 1 only if the stub's Rust is not rustfmt-stable


@needs_cargo
def test_compare_modes_and_profile_flags(cli, schema_check, clean_py, target_dir, tmp_path):
    cfg = tmp_path / "p.toml"
    cfg.write_text(
        "[equivalence]\nfloat_tolerance = 1e-9\nignore_keys = ['id']\nbigint = 'report'\n",
        encoding="utf-8",
    )
    common = ["--level", "equiv", "--run-python", "--json", "--project", str(tmp_path),
        "--target-dir", target_dir, "--equiv-inputs", "10", "--quiet"]  # fmt: skip
    strict = cli("verify", str(clean_py), *common, "--compare", "strict", "--config", str(cfg))
    assert strict.json["equiv"]["compare"] == "strict"
    assert strict.json["files"][0]["functions"][0]["equiv"] == "passed"
    canon = cli("verify", str(clean_py), *common, "--compare", "canonical", "--config", str(cfg))
    prof = canon.json["equiv"]["profile"]
    assert prof["ignore_keys"] == ["id"] and prof["float_tolerance"]["rel"] == 1e-9
    bad = tmp_path / "bad.toml"
    bad.write_text("[equivalence]\nnope = 1\n", encoding="utf-8")
    assert cli("verify", str(clean_py), *common, "--config", str(bad)).code == 2


@needs_cargo
def test_lower_levels_have_no_equiv_fields(cli, clean_py, target_dir):
    doc = cli(
        "verify", str(clean_py), "--level", "check", "--json", "--target-dir", target_dir
    ).json
    assert "equiv" not in doc and "judged" not in doc
    assert (
        "equiv" not in doc["files"][0]["functions"][0]
        and "equivalent_by_rules" not in doc["summary"]
    )


# --- apply ---------------------------------------------------------------------------------------


def _apply(project: Path, py: Path, tid: str, patch: str, *extra: str, target_dir: str):
    return run_cli(
        "apply", tid, "--patch", "-", "--source", str(py), "--project", str(project), "--json",
        "--target-dir", target_dir, *extra, input=patch,
    )  # fmt: skip


def _setup(tmp_path: Path, text: str) -> tuple[Path, Path, str]:
    (tmp_path / "src").mkdir()
    py = tmp_path / "src" / "m.py"
    py.write_text(text, encoding="utf-8")
    todos = run_cli("todos", str(py), "--json", "--project", str(tmp_path)).json["todos"]
    assert len(todos) == 1 and todos[0]["needs_review"] is True
    return tmp_path, py, todos[0]["id"]


@needs_cargo
def test_apply_without_run_python_is_unverified_for_a_function_that_can_be_compared(
    schema_check, tmp_path, target_dir
):
    project, py, tid = _setup(tmp_path, BUMP)
    r = _apply(project, py, tid, "x.abs() + 2", target_dir=target_dir)  # wrong, and nobody compared
    doc = r.json
    schema_check("apply", doc)
    assert r.code == 1 and doc["status"] == "unverified" and doc["verified_level"] is None
    assert doc["equiv"]["status"] == "not-run" and doc["equiv"]["decision"] == "unverified"
    assert "--run-python" in doc["reason"] and "--no-equiv" in doc["reason"]
    meta = json.loads((project / ".python2rust" / "patches" / f"{tid}.json").read_text())
    assert meta["status"] == "unverified"  # stored, never accepted
    again = _apply(project, py, tid, "x.abs() + 2", "--require-equiv", target_dir=target_dir)
    assert again.code == 1 and again.json["status"] == "unverified"  # the alias of the default


@needs_cargo
def test_apply_no_equiv_is_an_explicit_recorded_opt_out(schema_check, tmp_path, target_dir):
    project, py, tid = _setup(tmp_path, BUMP)
    r = _apply(project, py, tid, "x.abs() + 1", "--no-equiv", target_dir=target_dir)
    doc = r.json
    schema_check("apply", doc)
    assert r.code == 0 and doc["status"] == "accepted"
    assert doc["equiv"]["status"] == "opted-out" and doc["equiv"]["decision"] == "accepted"
    assert doc["verified_level"] == "check, not equivalence"  # lowered: nobody compared the output
    meta = json.loads((project / ".python2rust" / "patches" / f"{tid}.json").read_text())
    assert meta["status"] == "accepted" and meta["equiv"] == "opted-out"
    assert meta["verified_level"] == "check, not equivalence"


def test_apply_no_equiv_cannot_be_combined_with_run_python(tmp_path, target_dir):
    project, py, tid = _setup(tmp_path, BUMP)
    r = _apply(project, py, tid, "x.abs() + 1", "--no-equiv", "--run-python", target_dir=target_dir)
    assert r.code == 2 and "--no-equiv" in r.err
    assert not (project / ".python2rust" / "patches").exists()


@needs_cargo
def test_apply_run_python_requires_the_output_to_match(schema_check, tmp_path, target_dir):
    project, py, tid = _setup(tmp_path, BUMP)
    args = ("--run-python", "--equiv-inputs", "15", "--config", report_cfg(tmp_path))
    bad = _apply(project, py, tid, "x.abs() + 2", *args, target_dir=target_dir)
    schema_check("apply", bad.json)
    assert (
        bad.code == 4 and bad.json["status"] == "failed" and bad.json["equiv"]["status"] == "failed"
    )
    cx = bad.json["equiv"]["counterexample"]
    assert (
        cx["python"]["ok"] + 1 == cx["rust"]["ok"]
        and "differs from the Python" in bad.json["reason"]
    )
    assert not list((project / ".python2rust" / "patches").glob(f"{tid}.*"))  # nothing stored
    good = _apply(project, py, tid, "x.abs() + 1", *args, target_dir=target_dir)
    schema_check("apply", good.json)
    assert good.code == 0 and good.json["status"] == "accepted"
    assert good.json["equiv"]["status"] == "passed" and good.json["equiv"]["inputs"] >= 15
    meta = json.loads((project / ".python2rust" / "patches" / f"{tid}.json").read_text())
    assert meta["status"] == "accepted" and meta["equiv"] == "passed"


@needs_cargo
def test_judged_pass_on_a_needs_review_todo_needs_a_rules_pass_or_an_ack(
    schema_check, tmp_path, target_dir
):
    project, py, tid = _setup(tmp_path, TAG)
    judge = tmp_path / "judge.py"
    judge.write_text(JUDGE, encoding="utf-8")
    base = ("--run-python", "--equiv-inputs", "10", "--agent", "cmd", "--agent-cmd",
        f"{sys.executable} {judge}")  # fmt: skip
    patch = "s.to_string()"  # no trailing space: differs only in text
    r = _apply(project, py, tid, patch, *base, target_dir=target_dir)
    schema_check("apply", r.json)
    eq = r.json["equiv"]
    assert eq["status"] == "passed-judged" and eq["decision"] == "unverified" and eq["judged"]
    assert r.code == 1 and r.json["status"] == "unverified" and "needs_review" in r.json["reason"]
    assert "SENT" in r.err  # the notice of what leaves the machine
    meta = json.loads((project / ".python2rust" / "patches" / f"{tid}.json").read_text())
    assert meta["status"] == "unverified"
    ack = _apply(project, py, tid, patch, *base, "--ack-review", tid, target_dir=target_dir)
    assert ack.code == 0 and ack.json["status"] == "accepted"
    assert (
        ack.json["equiv"]["status"] == "passed-judged"
        and ack.json["equiv"]["decision"] == "accepted"
    )
