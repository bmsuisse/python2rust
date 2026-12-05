"""`port` vets every candidate on its own: real workspace, real cargo, scripted fixers."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from python2rust.agent import loop, port
from python2rust.agent.patches import strip_noise

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")

SHOP = (
    "def get(o: object, name: str) -> str:\n    return getattr(o, name)\n\n"
    "def pick(xs: list[int]) -> int:\n    return eval('xs[0]')\n"
)


@dataclass
class Scripted:
    """A fixer that answers per function name (a list = one answer per attempt)."""

    answers: dict[str, list[str]]
    name: str = "agent"
    paid: bool = False
    max_attempts: int | None = 2
    est_tokens: int = 0
    histories: dict[str, list[loop.Attempt]] = field(default_factory=dict)

    def applicable(self, f: loop.Failure) -> bool:
        return f.function in self.answers

    def propose(self, f: loop.Failure, history: Any) -> loop.Candidate | None:
        self.histories[f.function] = list(history)
        queue = self.answers[f.function]
        return loop.Candidate(queue[min(len(history), len(queue) - 1)], 0, "scripted")

    def task(self, f: loop.Failure, history: Any) -> dict[str, Any]:
        return {"fixer": self.name, "function": f.key}


def run_port(tmp_path: Path, fixer: Scripted, rounds: int = 3) -> tuple[dict[str, Any], int, Path]:
    (tmp_path / "shop.py").write_text(SHOP, encoding="utf-8")
    crate = tmp_path / "crate"
    doc, code = port.port_project(
        [str(tmp_path / "shop.py")], str(crate), config_path=None, project=str(tmp_path),
        backend=None, budget=loop.Budget(rounds), offline=True, extra_fixers=[fixer], workers=1,
    )  # fmt: skip
    return doc, code, crate


def cargo_check(crate: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["cargo", "check", "--offline", "--quiet"], cwd=crate, capture_output=True, text=True
    )


def outcomes(fixer: Scripted, name: str) -> list[tuple[str, str]]:
    return [(a.outcome, a.detail) for a in fixer.histories[name]]


@needs_cargo
def test_an_unbalanced_brace_is_rejected_and_the_valid_candidate_is_committed(
    tmp_path, schema_check
):
    fixer = Scripted({"get": ["if true {\n    String::new()"], "pick": ["xs.borrow()[0]"]})
    doc, code, crate = run_port(tmp_path, fixer)
    schema_check("port", doc)
    first = doc["rounds"][0]
    assert first["invalid"] == 1 and first["fixed"] == {"agent": 1} and first["rejected"] == 0
    assert [a.outcome for a in fixer.histories["get"]] == ["invalid"]
    assert "unbalanced braces" in outcomes(fixer, "get")[0][1]
    text = (crate / "src/shop.rs").read_text()
    assert "String::new()" not in text  # the broken body never reached the crate
    # pick is fixed for real; get still has its todo!() (the only thing left), and it all compiles
    assert doc["totals"]["todos_left"] == 1 and doc["totals"]["compile_errors"] == 0 and code == 1
    assert [q["function"] for q in doc["review_queue"]] == ["get"]
    assert "eval" not in strip_noise(text.split("pub fn pick", 1)[1])
    assert cargo_check(crate).returncode == 0


@needs_cargo
def test_a_body_that_does_not_parse_is_rejected_with_the_parser_message(tmp_path):
    # the braces balance, so only the parse of the spliced function can tell
    fixer = Scripted({"get": ["let n = ;\nString::new()"], "pick": ["xs.borrow()[0]"]})
    doc, _, crate = run_port(tmp_path, fixer)
    assert doc["rounds"][0]["invalid"] == 1 and doc["rounds"][0]["fixed"] == {"agent": 1}
    outcome, detail = outcomes(fixer, "get")[0]
    assert outcome == "invalid" and detail.startswith("does not parse as a function body")
    assert "line 1 of the body" in detail and "expected expression" in detail
    assert "let n = ;" not in (crate / "src/shop.rs").read_text()
    assert cargo_check(crate).returncode == 0


@needs_cargo
def test_a_candidate_that_aborts_the_crate_cannot_free_ride_the_others(tmp_path):
    # parses and balances, but names a macro that does not exist: rustc reports an error without a
    # code. Whatever it hides in the other functions must not be mistaken for a clean check.
    fixer = Scripted({"get": ["nosuchmacro!();\nString::new()"], "pick": ["xs.borrow()[0]"]})
    doc, _, crate = run_port(tmp_path, fixer)
    first = doc["rounds"][0]
    assert first["invalid"] == 1 and first["fixed"] == {"agent": 1}
    assert outcomes(fixer, "get")[0][0] == "invalid"
    assert "nosuchmacro" not in (crate / "src/shop.rs").read_text()
    assert doc["totals"]["compile_errors"] == 0 and doc["totals"]["todos_left"] == 1
    assert first["errors_before"] == 2 and first["errors_after"] == 1
    assert cargo_check(crate).returncode == 0


@needs_cargo
def test_a_fix_that_compiles_is_committed_and_the_crate_checks(tmp_path):
    fixer = Scripted({"get": ["name.to_string()"], "pick": ["xs.borrow()[0]"]})
    doc, code, crate = run_port(tmp_path, fixer)
    assert code == 0 and doc["status"] == "converged"
    assert doc["rounds"][0]["invalid"] == 0 and doc["rounds"][0]["fixed"] == {"agent": 2}
    assert "todo!(" not in strip_noise((crate / "src/shop.rs").read_text())
    assert cargo_check(crate).returncode == 0


@needs_cargo
def test_a_candidate_with_compile_errors_is_not_committed_even_if_it_has_fewer_problems(tmp_path):
    # get has one todo!(); the candidate removes it but leaves a type error: not fixed
    fixer = Scripted({"get": ['let n: i64 = "x";\nString::new()'], "pick": ["xs.borrow()[0]"]})
    doc, _, crate = run_port(tmp_path, fixer)
    assert doc["rounds"][0]["fixed"] == {"agent": 1}
    assert fixer.histories["get"][0].outcome in ("not-better", "still-failing")
    assert 'let n: i64 = "x"' not in (crate / "src/shop.rs").read_text()
    assert cargo_check(crate).returncode == 0
