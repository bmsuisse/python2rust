"""Tests for real-world porting bottlenecks fixed in v0.6.0:
- attribute & truthiness Optional narrowing (`if obj.field is not None:`, `if opt:`, ternary `x if opt else y`)
- `if let Some(x) = x` lowering + struct field shorthand + `Option<Copy>` without `.clone()`
- chained string `+` and nested f-string flattening (no `clippy::format_in_format_args`)
- `review` `AXUM-BLOCKING-IN-ASYNC` balanced `spawn_blocking(...)` span suppression
- `uuid.UUID` attributes (`.hex`, `.urn`, `.bytes`), `iter()` / `next()`, and PEP 604 `isinstance(x, a | b)`
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from python2rust.agent.idiom_review import review_paths
from python2rust.cli.main import main
from python2rust.core.emit.translate import translate_source
from python2rust.verify import sandbox


@pytest.fixture(autouse=True)
def _reset_cli_sandbox() -> Any:
    sandbox.reset_cli()
    yield
    sandbox.reset_cli()


def _run_cli(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, dict[str, Any]]:
    code = main([*argv, "--json", "--quiet"])
    return code, json.loads(capsys.readouterr().out)


def test_optional_attribute_and_truthiness_narrowing_passes_clippy_and_equiv(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "pricing.py"
    src.write_text(
        """from __future__ import annotations
from typing import Literal
from pydantic import BaseModel


class Step(BaseModel):
    label: str
    kind: Literal["discount", "surcharge"]
    pct: float | None = None
    amount: float | None = None


class Summary(BaseModel):
    gross: float
    net: float
    margin: float | None = None


def apply_steps(base: float, steps: list[Step]) -> float:
    total = base
    for step in steps:
        if step.pct is not None:
            delta = total * step.pct
        elif step.amount is not None:
            delta = step.amount
        else:
            continue
        total = total - delta if step.kind == "discount" else total + delta
    return total


def compute(price: float, qty: float, bonus_pct: float | None, cost: float | None) -> Summary:
    gross = price * qty
    net = gross
    if bonus_pct:
        net = gross * (1 - bonus_pct)
    margin: float | None = None
    if cost is not None:
        margin = net - cost * qty
    return Summary(gross=gross, net=net, margin=margin)
""",
        encoding="utf-8",
    )

    code, doc = _run_cli(
        ["verify", str(src), "--level", "equiv", "--run-python", "--parity", "technical"],
        capsys,
    )
    assert code == 0, doc
    assert doc["ok"] is True
    rungs = doc["files"][0]["rungs"]
    assert rungs["check"]["status"] == "pass"
    assert rungs["clippy"]["status"] == "pass"
    assert rungs["equiv"]["status"] == "pass"


def test_ternary_truthiness_narrowing_passes_clippy_and_equiv(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "profiles.py"
    src.write_text(
        """_NOTES: dict[str, tuple[str, str]] = {"compact": ("short", "brief")}


def chat_note(name: str | None) -> str | None:
    return _NOTES[name][0] if name and name in _NOTES else None


def voice_note(name: str | None) -> str:
    return f"note:{_NOTES[name][1]}" if name and name in _NOTES else ""


def fallback_len(s: str | None) -> int:
    return 0 if s is None else len(s)
""",
        encoding="utf-8",
    )

    code, doc = _run_cli(
        ["verify", str(src), "--level", "equiv", "--run-python", "--parity", "technical"],
        capsys,
    )
    assert code == 0, doc
    assert doc["ok"] is True
    assert doc["summary"]["equivalent_by_rules"] == 3


def test_chained_string_concat_and_nested_fstring_flatten_without_clippy_lint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "quoting.py"
    src.write_text(
        """def quote(value: str) -> str:
    return "'" + value.replace("'", "\\\\'") + "'"


def wrap(a: str, b: str) -> str:
    return f"[{'<' + a + ':' + b + '>'}]"
""",
        encoding="utf-8",
    )

    translated = translate_source(src.read_text(encoding="utf-8"), str(src))
    assert translated.rust.count("format!(") == 2

    code, doc = _run_cli(
        ["verify", str(src), "--level", "equiv", "--run-python", "--parity", "technical"],
        capsys,
    )
    assert code == 0, doc
    assert doc["files"][0]["rungs"]["clippy"]["status"] == "pass"
    assert doc["summary"]["equivalent_by_rules"] == 2


def test_review_ignores_blocking_calls_inside_long_spawn_blocking_closure(tmp_path: Path) -> None:
    rs = tmp_path / "handler.rs"
    padding = "\n".join(f"        let _step_{i} = {i}usize;" for i in range(25))
    rs.write_text(
        f"""pub async fn safe_offload(path: std::path::PathBuf, data: Vec<u8>) {{
    let _ = tokio::task::spawn_blocking(move || {{
{padding}
        let _ = std::fs::write(&path, &data);
        let _ = std::fs::metadata(&path);
    }})
    .await;
}}

pub async fn unsafe_after_offload(path: std::path::PathBuf) {{
    let _ = tokio::task::spawn_blocking(|| 1usize).await;
    let _ = std::fs::read(&path);
}}
""",
        encoding="utf-8",
    )

    report = review_paths([rs], profile="application")
    blocking = [f for f in report["findings"] if f["rule"] == "AXUM-BLOCKING-IN-ASYNC"]
    assert len(blocking) == 1
    assert "unsafe_after_offload" in blocking[0]["message"]


def test_uuid_attrs_next_iter_and_pep604_isinstance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "helpers.py"
    src.write_text(
        """from uuid import UUID
from pydantic import BaseModel


class Item(BaseModel):
    key: str
    tag: str


def uuid_hex(u: UUID) -> str:
    return u.hex


def uuid_urn(u: UUID) -> str:
    return u.urn


def uuid_byte_len(u: UUID) -> int:
    return len(u.bytes)


def first_big(nums: list[int], threshold: int) -> int | None:
    return next((n for n in nums if n > threshold), None)


def first_or_zero(nums: list[int]) -> int:
    return next(iter(nums), 0)


def first_or_neg(nums: list[int]) -> int:
    try:
        return next(iter(nums))
    except StopIteration:
        return -1


def is_num_or_str(v: int) -> bool:
    return isinstance(v, int | float)


def is_item(x: Item) -> bool:
    return isinstance(x, Item)
""",
        encoding="utf-8",
    )

    translated = translate_source(src.read_text(encoding="utf-8"), str(src))
    assert translated.stats["todo_count"] == 0, translated.diagnostics
    assert ".simple().to_string()" in translated.rust
    assert ".urn().to_string()" in translated.rust
    assert ".as_bytes().to_vec()" in translated.rust
    assert ".unwrap_or_default()" in translated.rust

    code, doc = _run_cli(
        ["verify", str(src), "--level", "equiv", "--run-python", "--parity", "technical"],
        capsys,
    )
    assert code == 0, doc
    assert doc["ok"] is True
    rungs = doc["files"][0]["rungs"]
    assert rungs["check"]["status"] == "pass"
    assert rungs["clippy"]["status"] == "pass"
    assert rungs["equiv"]["status"] == "pass"
