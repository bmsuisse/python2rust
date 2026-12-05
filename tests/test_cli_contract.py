"""Contract tests: run `python -m python2rust ...` as an agent would and assert the promises."""

from __future__ import annotations

import json
import sys

import pytest

from python2rust import __version__
from python2rust._core import get_core
from tests.conftest import CLEAN, DYNAMIC, run_cli

CODES = sorted(get_core().DIAGNOSTIC_CODES)


def test_version():
    r = run_cli("--version")
    assert r.code == 0
    assert r.out.strip() == f"python2rust {__version__}"


def test_no_command_is_usage_error():
    assert run_cli().code == 2


def test_translate_json_is_one_document_and_matches_schema(cli, schema_check, clean_py):
    r = cli("translate", str(clean_py), "--json")
    doc = r.json
    schema_check("translate", doc)
    assert r.code == 0 and doc["ok"] is True
    assert doc["files"][0]["status"] == "clean"
    assert doc["files"][0]["rust"], "without -o the Rust is inline"
    assert doc["files"][0]["rust_path"] is None


def test_translate_with_todos_exits_1(cli, schema_check, dynamic_py):
    r = cli("translate", str(dynamic_py), "--json")
    doc = r.json
    schema_check("translate", doc)
    assert r.code == 1 and doc["ok"] is False
    assert doc["summary"]["todo_count"] >= 1
    assert doc["files"][0]["status"] == "todo"


def test_human_mode_puts_rust_on_stdout_and_commentary_on_stderr(cli, clean_py):
    r = cli("translate", str(clean_py))
    assert r.code == 0
    assert "fn add" in r.out
    assert "file(s)" in r.err
    assert "file(s)" not in r.out


def test_quiet_silences_stderr(cli, clean_py):
    r = cli("translate", str(clean_py), "--json", "--quiet")
    assert r.err == ""
    assert r.json["ok"] is True


def test_json_flag_accepted_before_the_command(cli, clean_py):
    r = cli("--json", "translate", str(clean_py))
    assert r.json["command"] == "translate"


def test_stdin(cli, schema_check):
    r = cli("translate", "-", "--json", input=CLEAN)
    doc = r.json
    schema_check("translate", doc)
    assert doc["files"][0]["file"] == "<stdin>.py"
    named = cli("translate", "-", "--json", "--stdin-filename", "pkg/mod.py", input=DYNAMIC).json
    assert named["files"][0]["file"] == "pkg/mod.py"
    assert all(t["file"] == "pkg/mod.py" for t in named["files"][0]["todos"])


def test_stdin_only_once(cli):
    r = cli("translate", "-", "-", "--json", input=CLEAN)
    assert r.code == 2 and r.json["error"]["kind"] == "usage"


def test_missing_path_is_usage_error_with_json_error_doc(cli, schema_check):
    r = cli("translate", "does-not-exist.py", "--json")
    assert r.code == 2
    schema_check("error", r.json)
    assert "does-not-exist.py" in r.json["error"]["message"]


def test_bad_arguments_give_json_error_doc_when_json_requested(cli, schema_check):
    r = cli("translate", "--json", "--no-such-flag", "x.py")
    assert r.code == 2
    schema_check("error", r.json)


def test_missing_config_is_usage_error(cli, clean_py, tmp_path):
    r = cli("translate", str(clean_py), "--config", str(tmp_path / "nope.toml"), "--json")
    assert r.code == 2 and r.json["ok"] is False


def test_out_dir_writes_rust_todo_and_diagnostics_files(cli, schema_check, tmp_path, dynamic_py):
    out = tmp_path / "out"
    r = cli("translate", str(dynamic_py), "-o", str(out), "--json")
    doc = r.json
    schema_check("translate", doc)
    entry = doc["files"][0]
    assert entry["rust"] is None
    assert (out / "dynamic.rs").is_file() and entry["rust_path"].endswith("dynamic.rs")
    todos = json.loads((out / "dynamic.todo.json").read_text())
    assert todos and all(t["rust_file"] == entry["rust_path"] for t in todos)
    assert json.loads((out / "dynamic.diagnostics.json").read_text()) is not None


def test_directory_input_is_sorted_and_deterministic(cli, tmp_path):
    src = tmp_path / "pkg"
    (src / "sub").mkdir(parents=True)
    (src / ".hidden").mkdir()
    for name in ("b.py", "a.py", "sub/c.py", ".hidden/skip.py"):
        (src / name).write_text(CLEAN, encoding="utf-8")
    first = cli("translate", str(src), "--json")
    second = cli("translate", str(src), "--json")
    assert first.out == second.out
    files = [f["file"] for f in first.json["files"]]
    assert files == sorted(files) and len(files) == 3
    assert not any("hidden" in f for f in files)


def test_several_inputs_without_out_or_json_is_usage_error(cli, clean_py, dynamic_py):
    assert cli("translate", str(clean_py), str(dynamic_py)).code == 2


def test_stdout_and_json_conflict(cli, clean_py):
    assert cli("translate", str(clean_py), "--stdout", "--json").code == 2


def test_no_fmt_flag_is_accepted(cli, clean_py):
    assert cli("translate", str(clean_py), "--no-fmt", "--json").code == 0


def test_syntax_error_is_reported_not_crashed(cli, schema_check):
    r = cli("translate", "-", "--json", input="def broken(:\n")
    doc = r.json
    schema_check("translate", doc)
    assert r.code == 1 and doc["files"][0]["status"] == "error"


@pytest.mark.parametrize("code", CODES)
def test_explain_every_known_code(cli, schema_check, code):
    r = cli("explain", code, "--json")
    assert r.code == 0
    doc = r.json
    schema_check("explain", doc)
    assert doc["code"] == code and doc["summary"] and doc["why"] and doc["fix"]
    human = cli("explain", code)
    assert human.code == 0 and code in human.out


def test_explain_accepts_loose_spellings_and_rejects_unknown(cli):
    first = CODES[0]
    number = first.removeprefix("PY2RS")
    assert cli("explain", first.lower(), "--json").json["code"] == first
    assert cli("explain", number, "--json").json["code"] == first
    r = cli("explain", "PY2RS999", "--json")
    assert r.code == 2 and "PY2RS999" in r.json["error"]["message"]


def test_todos_contract_fields(cli, schema_check, dynamic_py):
    r = cli("todos", str(dynamic_py), "--json")
    doc = r.json
    schema_check("todos", doc)
    assert r.code == 1 and doc["count"] == len(doc["todos"]) >= 1
    required = {
        "id", "code", "file", "line", "python_snippet", "rust_context", "rust_line",
        "kind", "needs_review", "review_reason", "rust_file", "hint", "instruction",
    }  # fmt: skip
    for t in doc["todos"]:
        assert required <= t.keys()
        assert t["id"] in t["instruction"] and "check" in t["instruction"]
        assert t["python_snippet"].strip()


def test_todos_jsonl_is_one_object_per_line(cli, dynamic_py):
    r = cli("todos", str(dynamic_py), "--jsonl")
    lines = [ln for ln in r.out.splitlines() if ln]
    assert lines and all(isinstance(json.loads(ln), dict) for ln in lines)


def test_todos_clean_source_exits_0(cli, schema_check, clean_py):
    r = cli("todos", str(clean_py), "--json")
    schema_check("todos", r.json)
    assert r.code == 0 and r.json["todos"] == []


def test_coverage_json_and_markdown(cli, schema_check, tmp_path, clean_py, dynamic_py):
    r = cli("coverage", str(clean_py), str(dynamic_py), "--json")
    doc = r.json
    schema_check("coverage", doc)
    assert doc["totals"]["files"] == 2
    t = doc["totals"]
    assert t["functions_total"] >= t["functions_no_todo"]
    if t["functions_check_clean"] is not None:  # verified (cargo present)
        assert t["functions_check_clean"] <= t["functions_translated"] <= t["functions_total"]
    assert doc["markdown"].startswith("| metric |")
    md = cli("coverage", str(clean_py), str(dynamic_py))
    assert md.out == doc["markdown"]


def test_constructs_makes_no_support_claims_of_its_own(cli, schema_check):
    r = cli("constructs", "--json")
    doc = r.json
    schema_check("constructs", doc)
    assert r.code == 0 and doc["constructs"]
    if doc["source"] == "fallback":  # the core exports no CONSTRUCTS: nothing may claim "supported"
        assert {c["status"] for c in doc["constructs"]} == {"unknown"} and doc["note"]
    assert "unknown" in cli("constructs").out or doc["source"] == "core"


def test_schema_lists_and_every_schema_is_valid(cli, schema_check):
    import jsonschema

    listing = cli("schema", "--json").json
    schema_check("schema", listing)
    assert {"translate", "todos", "coverage"} <= set(listing["schemas"])
    for name in listing["schemas"]:
        jsonschema.Draft202012Validator.check_schema(cli("schema", name).json)
    assert cli("schema", "nope").code == 2


def test_skill_prints_frontmatter_and_contracts(cli, schema_check):
    r = cli("skill")
    assert r.code == 0 and r.out.startswith("---\nname: python2rust\n")
    doc = cli("skill", "--json").json
    schema_check("skill", doc)
    assert doc["text"] == r.out


def test_doctor_shape(cli, schema_check):
    r = cli("doctor", "--json")
    doc = r.json
    schema_check("doctor", doc)
    names = {c["name"] for c in doc["checks"]}
    assert {"python", "core", "rustfmt", "cargo"} <= names
    assert r.code == (0 if doc["ok"] else 1)


def test_doctor_validates_config(cli, tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text("not = [valid", encoding="utf-8")
    r = cli("doctor", "--json", "--config", str(bad))
    assert r.code == 1 and r.json["ok"] is False


def test_mcp_without_sdk_prints_json_error_and_exits_3():
    code = (
        "import sys; sys.modules['mcp'] = None\n"
        "from python2rust.cli import main\n"
        "sys.exit(main(['mcp', '--json']))"
    )
    import subprocess

    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert p.returncode == 3
    doc = json.loads(p.stdout)
    assert doc["ok"] is False and doc["error"]["kind"] == "missing_dependency"
    assert "python2rust[mcp]" in doc["error"]["message"]


def test_directory_walk_does_not_follow_symlinks_out_of_the_tree(cli, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.py").write_text("SECRET: int = 1\n", encoding="utf-8")
    tree = tmp_path / "tree"
    (tree / "sub").mkdir(parents=True)
    (tree / "real.py").write_text(CLEAN, encoding="utf-8")
    (tree / "link.py").symlink_to(outside / "secret.py")  # a file link out of the tree
    (tree / "sub" / "dirlink").symlink_to(outside, target_is_directory=True)  # a directory link
    doc = cli("translate", str(tree), "--json").json
    assert [f["file"].rsplit("/", 1)[-1] for f in doc["files"]] == ["real.py"]
    assert "SECRET" not in json.dumps(doc)
    # an explicit file argument is the caller's own choice and is still honoured
    explicit = cli("translate", str(tree / "link.py"), "--json").json
    assert explicit["files"][0]["file"].endswith("link.py")


def test_a_broken_pipe_is_a_failure_not_success(monkeypatch, clean_py):
    from python2rust import cli

    def gone(*a, **k):
        raise BrokenPipeError

    monkeypatch.setattr(cli, "_emit", gone)
    monkeypatch.setattr(cli.os, "dup2", lambda *a: None)
    assert cli.main(["translate", str(clean_py), "--json"]) == 1
