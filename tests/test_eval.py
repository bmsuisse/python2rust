"""`eval` over small synthetic corpora, including the py2many baseline (with a fake py2many)."""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys

import pytest

from python2rust.cli import inputs
from python2rust.report import corpus
from tests.conftest import CLEAN, DYNAMIC, run_cli

HAS_CARGO = shutil.which("cargo") is not None
needs_rustfmt = pytest.mark.skipif(shutil.which("rustfmt") is None, reason="rustfmt not installed")


@pytest.fixture
def corp(tmp_path):
    d = tmp_path / "corpus"
    d.mkdir()
    (d / "clean.py").write_text(CLEAN, encoding="utf-8")  # 3 code lines, 1 function
    (d / "dyn.py").write_text(DYNAMIC, encoding="utf-8")  # 2 code lines, 1 function, 1 TODO
    return d


def test_eval_metrics_and_schema(cli, schema_check, corp, tmp_path):
    r = cli("eval", str(corp), "--json", "--target-dir", str(tmp_path / "t"))
    doc = r.json
    schema_check("eval", doc)
    m = doc["metrics"]
    assert (m["files"], m["python_lines"], m["functions_total"], m["todos_open"]) == (2, 5, 2, 1)
    assert m["todos_per_100_lines"] == 20.0
    assert (
        sum(m["todos_per_100_lines_by_code"].values()) == 20.0 and m["todos_per_100_lines_by_kind"]
    )
    assert m["functions_translated"] == 1
    if HAS_CARGO:
        assert m["functions_check_clean"] == 1 and m["functions_check_clean_pct"] == 50.0
        assert m["files_fully_clean"] == 1
    else:  # never invent a headline when nothing was compiled
        assert m["functions_check_clean"] is None and m["files_fully_clean"] is None
    assert "| metric | value |" in doc["markdown"] and "check-clean" in doc["markdown"]
    assert r.code == 0  # eval measures; it only fails on expectations and regressions
    assert cli("eval", str(corp)).out == doc["markdown"]


def test_expected_json_bounds_fail_the_run(cli, corp, tmp_path):
    (corp / "expected.json").write_text(
        json.dumps({"max": {"todos_per_100_lines": 5}}), encoding="utf-8"
    )
    r = cli("eval", str(corp), "--json", "--level", "parse", "--target-dir", str(tmp_path / "t"))
    assert r.code == 1 and "todos_per_100_lines" in r.json["expectations_failed"][0]
    (corp / "expected.json").write_text(
        json.dumps({"max": {"todos_per_100_lines": 50}}), encoding="utf-8"
    )
    assert cli("eval", str(corp), "--json", "--level", "parse").code == 0


def test_expected_json_is_not_treated_as_corpus_input(corp):
    (corp / "expected.json").write_text("{}", encoding="utf-8")
    assert [s.display for s in inputs.collect([str(corp)])] == sorted(
        [(corp / "clean.py").as_posix(), (corp / "dyn.py").as_posix()]
    )


def test_baseline_file_reports_deltas_and_regressions(cli, corp, tmp_path):
    first = cli("eval", str(corp), "--json", "--level", "parse")
    base = tmp_path / "base.json"
    base.write_text(first.out, encoding="utf-8")
    same = cli("eval", str(corp), "--json", "--level", "parse", "--baseline", str(base))
    assert same.code == 0 and same.json["baseline"]["regressions"] == []
    # a corpus that got worse: an extra TODO-only file
    (corp / "more.py").write_text(DYNAMIC, encoding="utf-8")
    worse = cli("eval", str(corp), "--json", "--level", "parse", "--baseline", str(base))
    assert worse.code == 1 and "todos_per_100_lines" in worse.json["baseline"]["regressions"]
    assert worse.json["baseline"]["deltas"]["todos_per_100_lines"]["delta"] > 0


def test_bad_baseline_and_corpus_are_usage_errors(cli, corp, tmp_path):
    assert cli("eval", str(tmp_path / "nope")).code == 2
    junk = tmp_path / "junk.json"
    junk.write_text("[]", encoding="utf-8")
    assert cli("eval", str(corp), "--level", "parse", "--baseline", str(junk)).code == 2


def test_py2many_baseline_when_not_installed(corp, monkeypatch):
    monkeypatch.setattr(corpus, "py2many_command", lambda explicit=None: None)
    res = corpus.run_py2many(inputs.collect([str(corp)]))
    assert res["available"] is False and "not installed" in res["reason"]
    assert "n/a" in corpus.markdown(
        {
            "files": 2, "python_lines": 5, "functions_total": 2, "functions_translated": 1,
            "functions_check_clean": None, "files_fully_clean": None, "todos_per_100_lines": 1,
            "todos_per_100_lines_by_code": {}, "files_with_parsing_rust": 0,
            "drift_count": 0,
        },
        res,
    )  # fmt: skip


@needs_rustfmt
@pytest.mark.skipif(sys.platform == "win32", reason="uses a shell script as the fake py2many")
def test_py2many_baseline_counts_usable_files(cli, schema_check, corp, tmp_path):
    fake = tmp_path / "bin"
    fake.mkdir()
    script = fake / "py2many"
    script.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--help" ]; then exit 0; fi\n'
        'while [ $# -gt 0 ]; do case "$1" in --outdir) out="$2"; shift;; --rust) ;; *) src="$1";; esac; shift; done\n'
        'mkdir -p "$out"\n'
        'if grep -q getattr "$src"; then echo FAILED > "$out/case.rs"; exit 1; fi\n'
        'echo "pub fn f() {}" > "$out/case.rs"\n'
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    env = {**os.environ, "PATH": f"{fake}{os.pathsep}{os.environ['PATH']}"}
    r = run_cli(
        "eval",
        str(corp),
        "--json",
        "--level",
        "parse",
        "--baseline",
        "py2many",
        "--run-py2many",
        env=env,
    )
    doc = r.json
    schema_check("eval", doc)
    b = doc["baseline"]
    assert b["kind"] == "py2many" and b["available"] is True
    assert (b["files_total"], b["files_usable"], b["files_usable_pct"]) == (2, 1, 50.0)
    assert {f["file"].rsplit("/", 1)[-1]: f["usable"] for f in b["files"]} == {
        "clean.py": True,
        "dyn.py": False,
    }
    assert "py2many" in doc["markdown"]


def _fake_py2many(tmp_path, marker):
    fake = tmp_path / "bin2"
    fake.mkdir()
    script = fake / "py2many"
    script.write_text(f'#!/bin/sh\necho ran >> "{marker}"\nexit 1\n')
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return {**os.environ, "PATH": f"{fake}{os.pathsep}{os.environ['PATH']}"}


@pytest.mark.skipif(sys.platform == "win32", reason="shell script")
def test_py2many_baseline_needs_the_explicit_opt_in(cli, corp, tmp_path):
    marker = tmp_path / "py2many-ran"
    env = _fake_py2many(tmp_path, marker)
    r = run_cli("eval", str(corp), "--json", "--level", "parse", "--baseline", "py2many", env=env)
    assert r.code == 2 and "--run-py2many" in r.json["error"]["message"]
    assert not marker.exists()  # py2many was never started


@pytest.mark.skipif(sys.platform == "win32", reason="shell script")
def test_no_other_command_ever_starts_py2many(tmp_path, corp):
    marker = tmp_path / "py2many-ran"
    env = _fake_py2many(tmp_path, marker)
    py = corp / "clean.py"
    for argv in (
        ["translate", str(py), "--json"],
        ["todos", str(py), "--json"],
        ["coverage", str(py), "--level", "none", "--json"],
        ["verify", str(py), "--level", "parse", "--json"],
        ["eval", str(corp), "--level", "parse", "--json"],
        ["plan", str(corp), "--json"],
    ):
        run_cli(*argv, env=env)
    assert not marker.exists()


def test_py2many_is_never_fetched_implicitly(monkeypatch):
    monkeypatch.setattr(
        corpus.shutil, "which", lambda name: "/usr/bin/uvx" if name == "uvx" else None
    )
    assert corpus.py2many_command() is None  # uvx is on PATH, but there is no implicit download
    assert corpus.py2many_command("uvx --from py2many==0.9 py2many") == [
        "uvx",
        "--from",
        "py2many==0.9",
        "py2many",
    ]
