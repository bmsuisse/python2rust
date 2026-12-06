"""Tests for v0.10.0: Protocol/ABC -> Rust traits, trait impls, class inheritance, class constants, @classmethod."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from python2rust.cli.main import main
from python2rust.core import translate_source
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
    data = json.loads(out[: out.rfind("}") + 1])
    assert rc == 0, f"verify failed (rc={rc}): {json.dumps(data, indent=2)}"
    return data


def test_protocol_trait_and_heterogeneous_dispatch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
    from typing import Protocol

    class Measurable(Protocol):
        def score(self) -> int:
            ...

    class Box(Measurable):
        def __init__(self, w: int, h: int) -> None:
            self.w, self.h = w, h

        def score(self) -> int:
            return self.w * self.h

    class Line(Measurable):
        def __init__(self, length: int) -> None:
            self.length = length

        def score(self) -> int:
            return self.length

    def total_score(items: list[Measurable]) -> int:
        return sum(x.score() for x in items)

    def run_demo(a: int, b: int, c: int) -> int:
        ba = a % 100
        bb = b % 100
        bc = c % 100
        return total_score([Box(ba, bb), Line(bc)])
    """
    r = translate_source(textwrap.dedent(code).lstrip(), "proto.py")
    assert not r.todos, r.todos
    assert "pub trait Measurable" in r.rust
    assert "impl Measurable for Box" in r.rust
    assert "impl Measurable for Line" in r.rust
    _verify_equiv(tmp_path, capsys, code)


def test_stateful_abc_default_method_and_super_init(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
    from abc import ABC, abstractmethod

    class Shape(ABC):
        def __init__(self, label: str) -> None:
            self.label = label

        @abstractmethod
        def area(self) -> int:
            ...

        def describe(self) -> str:
            return f"{self.label}:{self.area()}"

    class Square(Shape):
        SCALE = 2

        def __init__(self, side: int) -> None:
            super().__init__("sq")
            self.side = side

        def area(self) -> int:
            return self.side * self.side * self.SCALE

        @classmethod
        def unit_area(cls) -> int:
            return cls(1).area()

    def describe_square(n: int) -> tuple[str, int]:
        s = Square(n % 100)
        return (s.describe(), Square.unit_area())
    """
    r = translate_source(textwrap.dedent(code).lstrip(), "abc_shape.py")
    assert not r.todos, r.todos
    assert "pub trait Shape" in r.rust
    assert "pub const SCALE: i64 = 2;" in r.rust
    assert "impl Shape for Square" in r.rust
    _verify_equiv(tmp_path, capsys, code)


def test_covariant_trait_return_and_pipeline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
    from abc import ABC, abstractmethod

    class Shiftable(ABC):
        @abstractmethod
        def shift(self, dx: int) -> "Shiftable":
            ...

        @abstractmethod
        def pos(self) -> int:
            ...

        def shift_twice(self, dx: int) -> "Shiftable":
            step = self.shift(dx)
            return step.shift(dx)

    class Cursor(Shiftable):
        def __init__(self, x: int) -> None:
            self.x = x

        def shift(self, dx: int) -> "Cursor":
            return Cursor(self.x + dx)

        def pos(self) -> int:
            return self.x

    def run_pipeline(start: int, dx: int) -> int:
        c: Shiftable = Cursor(start % 1000)
        moved = c.shift_twice(dx % 1000)
        return moved.pos()
    """
    _verify_equiv(tmp_path, capsys, code)


def test_plain_class_single_inheritance_and_method_reuse(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = """
    class Animal:
        def __init__(self, name: str) -> None:
            self.name = name

        def tag(self) -> str:
            return f"animal:{self.name}"

    class Dog(Animal):
        def __init__(self, name: str, age: int) -> None:
            super().__init__(name)
            self.age = age

        def summary(self) -> str:
            return f"{self.tag()}:{self.age}"

    def describe_dog(name: str, age: int) -> str:
        d = Dog(name, age % 30)
        return d.summary()
    """
    _verify_equiv(tmp_path, capsys, code)
