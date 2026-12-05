"""Same output: translated Rust must agree with the Python original on hand-picked inputs.

The reference is the synthetic module in tests/data/equiv_semantics.py, executed here (in the test,
never by the translator). Rust panics stand for Python exceptions and for detected int overflow.
"""

from __future__ import annotations

import importlib.util
import json
import types
import typing
from pathlib import Path
from typing import Any

import pytest
from conftest import DATA
from rustcheck import run_binary

from python2rust.core import Config, translate_source
from python2rust.core.diagnostics import rust_escape

pytestmark = pytest.mark.rustc
PANIC = "PANIC"  # Python raises, Rust panics
OVERFLOW = "OVERFLOW"  # Python returns a bigint, Rust (checked ints) panics: divergence is detected
BIG = 2**62
WORDS = ["pear", "fig", "apple", "kiwi", "plum", "date", "lime"]
CASES: list[tuple[str, list[Any], Any]] = [  # (function, python args, expected override or None)
    ("fib", [10], 55), ("fib", [0], 0), ("fib", [1], 1), ("fib", [50], 12586269025), ("fib", [91], None), ("fib", [92], OVERFLOW), ("fib", [93], OVERFLOW),
    ("swap_sum", [3, 4], None), ("swap_sum", [-3, 7], None),
    ("floor_ops", [7, 2], [3, 1]), ("floor_ops", [-7, 2], [-4, 1]), ("floor_ops", [7, -2], [-4, -1]),
    ("floor_ops", [-7, -2], [3, -1]), ("floor_ops", [0, 5], [0, 0]), ("floor_ops", [5, 0], PANIC),
    ("float_floor_ops", [7.5, 2.0], [3.0, 1.5]), ("float_floor_ops", [-7.5, 2.0], [-4.0, 0.5]),
    ("round_half", [0.5], 0), ("round_half", [1.5], 2), ("round_half", [2.5], 2), ("round_half", [-0.5], 0),
    ("round_half", [-1.5], -2), ("round_half", [2.4999], 2), ("round_half", [1e10 + 0.5], None),
    ("slice_text", ["héllo wörld", 1, 4], "éll"), ("slice_text", ["日本語テキスト", -3, 100], "キスト"),
    ("slice_text", ["abc", 5, 9], ""), ("slice_text", ["abc", -10, 2], "ab"), ("slice_text", ["abc", 2, 1], ""),
    ("edges", ["héllo"], ["h", "o", "éllo", "héll", "olléh"]), ("edges", ["😀ab"], None), ("edges", [""], PANIC),
    ("split_ws", ["  a  b\t\nc  "], ["a", "b", "c"]), ("split_ws", [""], []), ("split_ws", ["one"], ["one"]),
    ("split_sep", ["a,b,,c"], ["a", "b", "", "c"]), ("split_sep", [""], [""]),
    ("by_length", [WORDS], ["fig", "pear", "kiwi", "plum", "date", "lime", "apple"]), ("by_length", [[]], []),
    ("by_length_desc", [WORDS], ["apple", "pear", "kiwi", "plum", "date", "lime", "fig"]),
    ("order", [["b", "a", "b"]], {"b": 1, "a": 1, "first": 0}), ("order", [["first", "z"]], None),
    ("pop_order", [["a", "b", "c"]], ["a", "c", "b"]),
    ("truth", ["", 0, [], {}, None], ["neither"]), ("truth", ["x", 1, [0], {"a": 1}, 5], ["s", "n", "xs", "d", "o"]),
    ("truth", ["", 0, [], {}, 0], ["neither"]), ("truth", [" ", 0, [], {}, None], ["s"]),
    ("is_none", [None], [True, False, False]), ("is_none", [0], [False, True, True]),
    ("chain", [1, 2, 3], [True, True, False, False]), ("chain", [1, 1, 1], [False, True, True, False]),
    ("chain", [1, 3, 2], [False, False, False, True]),
    ("divide", [7, 2], 3.5), ("divide", [-7, 2], -3.5), ("divide", [6, 3], 2.0), ("divide", [1, 3], None),
    ("mixed", [5, 1.5], None), ("repeat", ["ab", 3], "ababab|abab"), ("repeat", ["ab", 0], "|abab"), ("repeat", ["ab", -2], "|abab"),
    ("membership", ["hello", [1, 2], {"a": 1}, "ell", 2], [True, True, False, False, False, True]),
    ("membership", ["hello", [1, 2], {"a": 1}, "a", 7], [False, False, True, True, True, False]),
    ("neg_index", [[1, 2, 3]], [3, 2, 1, 3]), ("neg_index", [[9]], PANIC), ("neg_index", [[]], PANIC),
    ("ranges", [0, 10, 3], [0, 3, 6, 9]), ("ranges", [10, 0, -3], [10, 7, 4, 1]), ("ranges", [5, 0, -1], [5, 4, 3, 2, 1]),
    ("ranges", [0, 5, 7], [0]), ("ranges", [3, 3, 1], []), ("ranges", [0, 6, 2], [0, 2, 4]), ("ranges", [-5, 5, 4], [-5, -1, 3]),
    ("ranges", [10, -1, -5], [10, 5, 0]),
    ("range_forms", [5], None), ("range_forms", [0], None),
    ("pairing", [["a", "b", "c"], [1, 2]], ["0a1", "1b2"]), ("pairing", [[], [1]], []),
    ("enumerate_from", [["x", "y"]], [5, 6]),
    ("tally", [["a", "b", "a", "c", "b", "a"]], {"a": 3, "b": 2, "c": 1}),
    ("text_ops", ["  Banana  "], None), ("text_ops", ["ÄÖü ß"], None),
    ("starts_ends", ["banana", "an"], None), ("starts_ends", ["banana", "na"], None),
    ("fmt", [3.14159, 42], None), ("fmt", [2.5, -7], None), ("fmt", [1e16, 0], None), ("fmt", [0.1 + 0.2, 123456], None),
    ("fmt", [-0.0, 5], None), ("fmt", [100.0, 5], None),
    ("minmax", [[3, 1, 2]], [1, 3, 6, 3, 1]), ("minmax", [[]], PANIC),
    ("sums", [[1.5, 2.5]], 12.5), ("sums", [[0.5]], 0.75),
    ("collatz", [27], 111), ("collatz", [1], 0), ("accumulate", [[1, 2, 3, 4]], [1, 3, 6, 10]),
    ("comprehension", [[1, 2, 3, 4, 5, -3]], [1, 9, 25]), ("inverse", [{"a": 1, "b": 2}], {1: "a", 2: "b"}),
    ("grid", [3], [[0, 1], [0, 2], [1, 2]]), ("flags", [True, False], [False, True, False, True]),
    ("clamp", [5, 1, 3], 3), ("clamp", [-5, 1, 3], 1), ("clamp", [2, 1, 3], 2),
    ("walrus_len", [[1, 2, 3]], 6), ("walrus_len", [[1]], 1),
    ("name_or", [None, "d"], "d"), ("name_or", ["", "d"], "d"), ("name_or", ["n", "d"], "n"),
    ("pick", [None, 3], 3), ("pick", [2, 3], 2), ("pick", [None, None], None),
    ("match_cmd", ["run"], 1), ("match_cmd", ["stop"], 2), ("match_cmd", ["x"], 0),
    ("first_word_len", ["  hello world"], 5), ("first_word_len", ["   "], PANIC),
    ("power", [2, 10], 112), ("power", [-3, 3], -9), ("power", [0, 0], 0),
    ("huge_pow", [2], 2**40), ("huge_pow", [10], OVERFLOW), ("huge_pow", [-2], 2**40), ("huge_pow", [0], 0),
    ("big_mul", [3, 4], 12), ("big_mul", [-3, 4], -12), ("big_mul", [BIG, 2], OVERFLOW), ("big_mul", [BIG, -2], None), ("big_mul", [BIG, -3], OVERFLOW),
    ("big_sum", [[1, 2, 3]], 6), ("big_sum", [[2**62, 2**62]], OVERFLOW), ("negate", [5], -5), ("negate", [-(2**63)], OVERFLOW),
    ("int_from", ["42", -3.9], [42, -3, 3]), ("int_from", ["x", 1.0], PANIC),
    ("char_codes", ["aé😀"], [97, 233, 128512]), ("unicode_len", ["straße"], None),
    ("true_div", [10, 2], [5.0, 5]), ("true_div", [7, 2], [3.5, 3]), ("true_div", [-7, 2], [-3.5, -4]),
    ("operands", ["", "b", [], [1], 0, 5], ["b", "", [1], [], 5, 0]),
    ("operands", ["a", "b", [2], [1], 3, 4], ["a", "b", [2], [1], 3, 4]),
    ("or_chain", [0, 0, 7], 7), ("or_chain", [0, 3, 7], 3), ("or_chain", [0, 0, 0], 0),
    ("helper_len", ["abc"], 3), ("eager_default", [{"a": 1}, "a"], 1), ("eager_default", [{"a": 1}, "zz"], 2),
    ("truncations", [-3.7], [-3, -4, -4, -3, -3]), ("truncations", [2.5], [2, 2, 2, 3, 2]),
    ("truncations", [-2.5], [-2, -2, -3, -2, -2]), ("truncations", [1e30], OVERFLOW),
    ("float_sum", [[0.1, 0.2, 0.3]], 0.6), ("float_sum", [[1e100, 1.0, -1e100]], 1.0),
    ("int_big", [-3.9], -3), ("int_big", [1e30], OVERFLOW), ("int_big", [-0.5], 0),
    ("del_key", [{"a": 1, "b": 2}, "a"], {"b": 2}), ("del_key", [{"a": 1}, "z"], PANIC),
    ("shadow_types", [3], "3!"), ("loop_else_free", [[1, 5, 2]], 1), ("loop_else_free", [[1]], -1),
]  # fmt: skip


def _load_reference() -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(
        "equiv_semantics_ref", DATA / "equiv_semantics.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def rust_value(value: Any, ann: Any) -> str:
    """Rust source for `value`, typed by the Python annotation `ann`."""
    origin, args = typing.get_origin(ann), typing.get_args(ann)
    if origin in (types.UnionType, typing.Union):
        inner = next(a for a in args if a is not type(None))
        return "None" if value is None else f"Some({rust_value(value, inner)})"
    if origin is list:
        return f"vec![{', '.join(rust_value(v, args[0]) for v in value)}]"
    if origin is dict:
        pairs = ", ".join(
            f"({rust_value(k, args[0])}, {rust_value(v, args[1])})" for k, v in value.items()
        )
        return f"IndexMap::from([{pairs}])" if pairs else "IndexMap::new()"
    if ann is bool:
        return "true" if value else "false"
    if ann is int:
        return f"{value}_i64"
    if ann is float:
        return f"{value!r}_f64"
    if ann is str:
        return f'"{rust_escape(value)}".to_string()'
    raise TypeError(ann)


def expected(ref: types.ModuleType, name: str, args: list[Any]) -> str:
    try:
        return json.dumps(getattr(ref, name)(*args), ensure_ascii=False)
    except Exception:
        return PANIC


def canonical(text: str) -> str:
    return text if text == PANIC else json.dumps(json.loads(text), ensure_ascii=False)


def _harness() -> str:
    ref = _load_reference()
    lines = ["use indexmap::IndexMap;", "mod equiv_semantics;", "fn main() {"]
    for name, args, _ in CASES:
        hints = typing.get_type_hints(getattr(ref, name))
        params = [p for p in hints if p != "return"]
        call = ", ".join(rust_value(a, hints[p]) for a, p in zip(args, params, strict=False))
        lines.append(
            f'    println!("{{}}", std::panic::catch_unwind(|| serde_json::to_string(&equiv_semantics::{name}({call})).unwrap())'
            f'.unwrap_or_else(|_| "{PANIC}".to_string()));'
        )
    return "\n".join(lines) + "\n}\n"


@pytest.mark.parametrize("release", [False, True], ids=["debug", "release"])
def test_rust_agrees_with_python(release: bool, tmp_path: Path, target_dir: Path) -> None:
    """Checked integers must behave identically in debug and release (no silent wrapping)."""
    ref = _load_reference()
    source = (DATA / "equiv_semantics.py").read_text(encoding="utf-8")
    result = translate_source(source, "equiv_semantics.py", Config())
    assert not result.todos, [(t.code, t.line, t.python_snippet) for t in result.todos]
    out = run_binary({"equiv_semantics": result.rust}, _harness(), tmp_path, target_dir, release)
    assert len(out) == len(CASES), out
    mismatches = []
    for (name, args, hand), got in zip(CASES, out, strict=True):
        want = expected(ref, name, args)
        if hand == OVERFLOW:  # Python succeeds; the Rust side must refuse instead of wrapping
            assert want != PANIC, (name, args)
            want = PANIC
        elif hand is not None:  # hand-computed value must equal what Python itself says
            hand_json = json.dumps(hand, ensure_ascii=False) if hand != PANIC else PANIC
            assert canonical(hand_json) == canonical(want), (name, args, hand, want)
        if canonical(got) != canonical(want):
            mismatches.append((name, args, got, want))
    assert not mismatches, "\n".join(map(str, mismatches[:15]))


def test_every_reference_function_has_cases() -> None:
    ref = _load_reference()
    funcs = {
        n
        for n, f in vars(ref).items()
        if isinstance(f, types.FunctionType) and f.__module__ == ref.__name__
    }
    assert funcs <= {c[0] for c in CASES}, funcs - {c[0] for c in CASES}
