"""Tests for real-world porting bottlenecks fixed in v0.5.0:
- nested subpackage import resolution (`translate pkg/sub/` resolving `from pkg.sub import mod`)
- clippy-clean emitter output (`LazyLock` method auto-deref, `.unwrap_or_default()`)
- `go --cleanup` separating signature-only review findings from body-only cleanup tasks
- homogeneous tuple iteration (`for x in ("a", "b", "c"):`)
- `hmac.compare_digest` / `secrets.compare_digest` and `SecretStr.get_secret_value()`
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from python2rust.cli.main import main
from python2rust.core.emit.translate import translate_source
from python2rust.core.frontend.project import translate_project
from python2rust.verify import sandbox


@pytest.fixture(autouse=True)
def _reset_cli_sandbox() -> Any:
    sandbox.reset_cli()
    yield
    sandbox.reset_cli()


def _run_cli(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, dict[str, Any]]:
    code = main([*argv, "--json", "--quiet"])
    return code, json.loads(capsys.readouterr().out)


def test_nested_subpackage_imports_resolve_both_in_core_and_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pkg = tmp_path / "myapp"
    sub = pkg / "jobs"
    sub.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (sub / "__init__.py").write_text("", encoding="utf-8")
    (sub / "core.py").write_text(
        "def compute(n: int) -> int:\n    return n * 2\n",
        encoding="utf-8",
    )
    (sub / "api.py").write_text(
        "from myapp.jobs import core\n\ndef handle(n: int) -> int:\n    return core.compute(n)\n",
        encoding="utf-8",
    )

    # Direct core call on the nested subpackage directory
    res = translate_project(sub)
    assert res.files["api.py"].stats["todo_count"] == 0
    assert "use crate::myapp::jobs::core;" in res.files["api.py"].rust

    # CLI translate on the nested subpackage directory
    code, doc = _run_cli(["translate", str(sub)], capsys)
    assert code == 0
    assert doc["summary"]["todo_count"] == 0


def test_emitter_is_clippy_clean_for_static_regex_and_option_or_empty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "text_ops.py"
    src.write_text(
        "import re\n\n"
        'SPLIT_RE = re.compile(r"\\s+")\n\n'
        "def parts(text: str) -> list[str]:\n"
        "    return SPLIT_RE.split(text)\n\n"
        "def clean(text: str | None) -> list[str]:\n"
        '    return parts(text or "")\n',
        encoding="utf-8",
    )
    tr = translate_source(src.read_text(encoding="utf-8"), str(src))
    assert "(&*SPLIT_RE)" not in tr.rust
    assert "SPLIT_RE.split(" in tr.rust
    assert ".unwrap_or_default()" in tr.rust
    assert '.unwrap_or_else(|| "".to_string())' not in tr.rust

    code, doc = _run_cli(["verify", str(src), "--level", "clippy"], capsys)
    assert code == 0
    assert doc["ok"] is True
    assert doc["files"][0]["rungs"]["clippy"]["status"] == "pass"


def test_go_cleanup_separates_signature_only_findings_from_body_tasks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "list_ops.py"
    src.write_text(
        "def make_items(x: str) -> list[str]:\n    return [x, x]\n",
        encoding="utf-8",
    )
    crate = tmp_path / "crate_out"
    code, doc = _run_cli(
        [
            "go",
            str(src),
            "-o",
            str(crate),
            "--cleanup",
            "--project",
            str(tmp_path),
            "--allow-unsandboxed-compile",
        ],
        capsys,
    )
    assert code == 0
    cleanup = doc["stages"]["cleanup"]
    # BR-SHARED-LEAK is signature-only: must NOT produce an impossible body-only task
    assert all(
        f["rule"] != "BR-SHARED-LEAK" for t in cleanup["tasks"] for f in t.get("findings", [])
    )
    assert any(f["rule"] == "BR-SHARED-LEAK" for f in cleanup["signature_findings"])


def test_homogeneous_tuple_iteration_compiles(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "tuples.py"
    src.write_text(
        "def count_matching(s: str) -> int:\n"
        "    total: int = 0\n"
        '    for needle in ("a", "b", "c"):\n'
        "        if needle in s:\n"
        "            total += 1\n"
        "    return total\n",
        encoding="utf-8",
    )
    code, doc = _run_cli(["check", str(src)], capsys)
    assert code == 0
    assert doc["cargo"]["status"] == "ok"


def test_hmac_and_secrets_compare_digest_and_secret_str(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "auth_check.py"
    src.write_text(
        "import hmac\n"
        "import secrets\n"
        "from pydantic import SecretStr\n\n"
        "def verify_token(provided: str, expected: SecretStr) -> bool:\n"
        "    a = hmac.compare_digest(provided, expected.get_secret_value())\n"
        "    b = secrets.compare_digest(provided.encode(), expected.get_secret_value().encode())\n"
        "    return a and b\n",
        encoding="utf-8",
    )
    code, doc = _run_cli(["check", str(src)], capsys)
    assert code == 0
    assert doc["cargo"]["status"] == "ok"
    assert doc["translation"]["summary"]["todo_count"] == 0
