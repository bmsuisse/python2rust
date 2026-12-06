"""Tests for v0.8.0 plain classes and class methods (structs + impl blocks)."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from python2rust.cli.main import main
from python2rust.core import translate_source
from python2rust.core.config import Config
from python2rust.verify import sandbox


@pytest.fixture(autouse=True)
def _reset_cli_sandbox():
    sandbox.reset_cli()
    yield
    sandbox.reset_cli()


def _verify_equiv(tmp_path: Path, capsys: pytest.CaptureFixture[str], code: str) -> dict:
    src = tmp_path / "sample.py"
    src.write_text(textwrap.dedent(code).lstrip(), encoding="utf-8")
    rc = main(
        [
            "verify",
            str(src),
            "--level",
            "equiv",
            "--run-python",
            "--parity",
            "technical",
            "--json",
        ]
    )
    out = capsys.readouterr().out
    raw = out[: out.rfind("}") + 1]
    data = json.loads(raw)
    assert rc == 0, f"verify failed (rc={rc}): {json.dumps(data, indent=2)}"
    return data


def test_plain_class_counter_aliasing_and_reentrancy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
    class Counter:
        def __init__(self, start: int = 0) -> None:
            self.count = start

        def inc(self, delta: int = 1) -> int:
            self.count += delta
            return self.count

        def value(self) -> int:
            return self.count

    def run_counter(start: int, step: int) -> tuple[int, int, int]:
        s = start % 1000
        d = step % 1000
        c = Counter(s)
        alias = c
        first = alias.inc(d)
        reentrant = c.inc(c.value())
        return (first, reentrant, alias.value())
    """
    _verify_equiv(tmp_path, capsys, code)


def test_plain_class_zero_arg_init_derives_default_and_clippy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
    class Accumulator:
        def __init__(self) -> None:
            self.items: list[int] = []
            self.total = 0

        def push(self, x: int) -> None:
            self.items.append(x)
            self.total += x

        def __len__(self) -> int:
            return len(self.items)

        def __str__(self) -> str:
            return f"Acc({self.total})"

    def summarize(xs: list[int]) -> tuple[int, int, str]:
        acc = Accumulator()
        for x in xs:
            acc.push(x % 1000)
        return (len(acc), acc.total, f"{acc}")
    """
    r = translate_source(textwrap.dedent(code).lstrip(), "acc.py")
    assert not r.todos
    assert "impl Default for Accumulator" in r.rust
    assert "pub fn is_empty(&self) -> bool" in r.rust
    _verify_equiv(tmp_path, capsys, code)


def test_staticmethod_property_and_dataclass_methods(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
    from dataclasses import dataclass

    @dataclass
    class Rectangle:
        width: int
        height: int

        @property
        def area(self) -> int:
            return self.width * self.height

        @staticmethod
        def square(side: int) -> int:
            return side * side

        def scale(self, factor: int) -> None:
            self.width *= factor
            self.height *= factor

    def measure(w: int, h: int, f: int) -> tuple[int, int, int]:
        bw = w % 100
        bh = h % 100
        bf = f % 20
        r = Rectangle(width=bw, height=bh)
        before = r.area
        r.scale(bf)
        return (before, r.area, Rectangle.square(bw))
    """
    _verify_equiv(tmp_path, capsys, code)


def test_complex_init_validation_and_fallible_method(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
    class Account:
        def __init__(self, owner: str, balance: int = 0) -> None:
            if balance < 0:
                raise ValueError("negative balance")
            self.owner = owner.strip()
            self.balance = balance

        def withdraw(self, amount: int) -> int:
            if amount > self.balance:
                raise ValueError("insufficient funds")
            self.balance -= amount
            return self.balance

    def safe_withdraw(owner: str, initial: int, amount: int) -> int:
        try:
            acct = Account(owner, initial % 10000 - 2000)
            return acct.withdraw(amount % 10000)
        except ValueError:
            return -1
    """
    _verify_equiv(tmp_path, capsys, code)


def test_complex_init_loop_and_self_reads(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
    class Grid:
        def __init__(self, size: int) -> None:
            self.size: int = size
            self.cells: list[int] = []
            i = 0
            while i < self.size:
                self.cells.append(i * 2)
                i += 1

        def total(self) -> int:
            return sum(self.cells)

    def grid_sum(n: int) -> int:
        g = Grid(n % 50)
        return g.total()
    """
    _verify_equiv(tmp_path, capsys, code)


def test_optional_model_narrowing_and_filter_comprehension(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
    class Item:
        def __init__(self, score: int) -> None:
            self.score = score

        def is_high(self) -> bool:
            return self.score >= 10

    def maybe_item(n: int) -> Item | None:
        if n < 0:
            return None
        return Item(n)

    def count_high(nums: list[int]) -> int:
        items: list[Item] = []
        for n in nums:
            it = maybe_item(n)
            if it:
                items.append(it)
        return len([x for x in items if x.is_high()])
    """
    _verify_equiv(tmp_path, capsys, code)


def test_shared_off_mode_passes_mut_ref(tmp_path: Path) -> None:
    code = textwrap.dedent(
        """
        class Box:
            def __init__(self, val: int) -> None:
                self.val = val

            def bump(self, d: int) -> int:
                self.val += d
                return self.val

        def bump_twice(b: Box, d: int) -> int:
            b.bump(d)
            return b.bump(d)
        """
    ).lstrip()
    r = translate_source(code, "box.py", Config(shared="off"))
    assert not r.todos
    assert "pub fn bump(&mut self, d: i64) -> i64" in r.rust
    assert "pub fn bump_twice(b: &mut Box, d: i64) -> i64" in r.rust


def test_unsupported_plain_class_falls_back_to_py2rs013() -> None:
    for src in (
        "class Unannotated:\n    def __init__(self, x) -> None:\n        self.x = x\n",
        "class Empty:\n    pass\n",
        "class Sub(UnknownBase):\n    x: int = 1\n",
    ):
        r = translate_source(src, "neg.py")
        assert any(t.code == "PY2RS013" for t in r.todos), src


def test_failed_annassign_preserves_declared_type_and_value_ordering_is_todo() -> None:
    ann_src = "def f() -> float:\n    x: float = unknown_call()\n    return x * x\n"
    r1 = translate_source(ann_src, "a.py")
    assert "let x: f64 =" in r1.rust
    assert "todo!(" in r1.rust
    assert "x * x" in r1.rust

    val_src = "def find_max(xs: list) -> int:\n    m = xs[0]\n    for v in xs:\n        if v > m:\n            m = v\n    return m\n"
    r2 = translate_source(val_src, "v.py")
    codes = {t.code for t in r2.todos}
    assert "PY2RS038" in codes and "PY2RS009" in codes
