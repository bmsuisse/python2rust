"""Same output: translated Rust must agree with the Python original on hand-picked inputs.

The reference is the synthetic module in tests/data/equiv_semantics.py, executed here (in the test,
never by the translator). Rust panics stand for Python exceptions and for detected int overflow.
"""

from __future__ import annotations

import asyncio
import importlib.util
import inspect
import json
import re
import types
import typing
from pathlib import Path
from typing import Any

import pytest
from rustcheck import run_binary

from conftest import DATA
from python2rust.core import Config, translate_source
from python2rust.core.diagnostics import rust_escape

pytestmark = pytest.mark.rustc
PANIC = "PANIC"  # Python raises, Rust panics
ERR = "ERR:"  # Python raised / Rust returned Err of this exception class
OVERFLOW = "OVERFLOW"  # Python returns a bigint, Rust (checked ints) panics: divergence is detected
BIG = 2**62
WORDS = ["pear", "fig", "apple", "kiwi", "plum", "date", "lime"]
CASES: list[tuple[str, list[Any], Any]] = [  # (function, python args, expected override or None)
    ("decode_base64", ["Y!Q=="], "a"), ("decode_base64", ["!!"], ""), ("decode_base64", ["YQ"], "bad"),
    ("regex_year", ["on 2024-05"], "2024"), ("regex_year", ["nothing"], ""),
    ("delimiter_lengths", [None, []], []),
    ("delimiter_lengths", ["", ["", "é", "x", "é"]], [0, 1, 1]),
    ("delimiter_lengths", [None, ["🦀", "x", "🦀", "漢"]], [1, 1]),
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


EXC_CASES: list[tuple[str, list[Any], Any]] = [
    ("first", [[1, 2]], 1), ("first", [[]], -1),
    ("by_key", [{"a": 1}, "a"], 1), ("by_key", [{"a": 1}, "z"], -2),
    ("divide", [7, 2], 3), ("divide", [7, 0], 0), ("divide", [-7, 2], -4),
    ("ratio", [1.0, 2.0], 0.5), ("ratio", [1.0, 0.0], -1.0),
    ("number", ["1.5"], 1.5), ("number", ["x"], -1.0),
    ("with_else", ["5"], "int 5"), ("with_else", ["x"], "bad"),
    ("boom", [0], "ERR:AppError"), ("boom", [1], "ERR:Timeout"), ("boom", [2], "ERR:KeyError"), ("boom", [3], 3),
    ("classify", [0], "app:zero"), ("classify", [1], "timeout"), ("classify", [2], "lookup-or-value"),
    ("classify", [3], "fine"),
    ("chained", [0], "ERR:ValueError"), ("chained", [3], 3), ("chained", [2], "ERR:KeyError"),
    ("wrapped_cause", [2], "ERR:RuntimeError"), ("wrapped_cause", [0], "ERR:AppError"), ("wrapped_cause", [5], 5),
    ("reraise", [1], "ERR:Timeout"), ("reraise", [0], -1), ("reraise", [2], "ERR:KeyError"), ("reraise", [4], 4),
    ("nested", [6, 3], "2!"), ("nested", [1, 0], "zcaught"),
    ("cleanup", [0], "handler finally"), ("cleanup", [3], "body else finally"), ("cleanup", [2], "ERR:KeyError"),
    ("finally_propagates", [3], 1), ("finally_propagates", [0], "ERR:AppError"),
    ("suppressed", [{"a": 1, "b": 2}], 3), ("suppressed", [{"a": 1}], 1), ("suppressed", [{}], 0),
    ("is_instance", [0], True), ("is_instance", [2], False), ("is_instance", [3], False),
    ("no_return", [5], 5), ("no_return", [-1], None),
]  # fmt: skip


def _load_reference(stem: str = "equiv_semantics") -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(f"{stem}_ref", DATA / f"{stem}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def rust_string(text: str) -> str:
    return f'"{rust_escape(text)}"'


def rust_value(value: Any, ann: Any) -> str:
    """Rust source for `value`, typed by the Python annotation `ann`."""
    if ann is object:
        return (
            f"serde_json::from_str::<serde_json::Value>({rust_string(json.dumps(value))}).unwrap()"
        )
    origin, args = typing.get_origin(ann), typing.get_args(ann)
    if origin in (types.UnionType, typing.Union):
        inner = next(a for a in args if a is not type(None))
        return "None" if value is None else f"Some({rust_value(value, inner)})"
    if origin is tuple:
        return "(" + ", ".join(rust_value(v, a) for v, a in zip(value, args, strict=True)) + ",)"
    if origin is list:
        return f"rt::Shared::new(vec![{', '.join(rust_value(v, args[0]) for v in value)}])"
    if origin is dict:
        pairs = ", ".join(
            f"({rust_value(k, args[0])}, {rust_value(v, args[1])})" for k, v in value.items()
        )
        built = f"IndexMap::from([{pairs}])" if pairs else "IndexMap::new()"
        return f"rt::Shared::new({built})"
    if ann is bool:
        return "true" if value else "false"
    if ann is int:
        return f"{value}_i64"
    if ann is float:
        if value != value:
            return "f64::NAN"
        if value in (float("inf"), float("-inf")):
            return "f64::INFINITY" if value > 0 else "f64::NEG_INFINITY"
        return f"{value!r}_f64"
    if ann is str:
        return f'"{rust_escape(value)}".to_string()'
    raise TypeError(ann)


def expected(ref: types.ModuleType, name: str, args: list[Any]) -> str:
    try:
        func = getattr(ref, name)
        value = asyncio.run(func(*args)) if inspect.iscoroutinefunction(func) else func(*args)
        return json.dumps(value, ensure_ascii=False)
    except Exception as exc:
        return f"{ERR}{type(exc).__name__}"


def canonical(text: str) -> str:
    return (
        text
        if text == PANIC or text.startswith(ERR)
        else json.dumps(json.loads(text), ensure_ascii=False)
    )


def agrees(got: str, want: str) -> bool:
    """A Rust Err must name Python's exception class; a panic stands for builtin-operation errors."""
    if want.startswith(ERR) and got == PANIC:
        return True
    return canonical(got) == canonical(want)


def _harness(
    stem: str, cases: list[tuple[str, list[Any], Any]], fallible: set[str], coroutines: set[str]
) -> str:
    ref = _load_reference(stem)
    lines = ["use indexmap::IndexMap;", "use python2rust_rt as rt;", f"mod {stem};", "fn main() {"]
    lines.append(
        "    let rt = tokio::runtime::Builder::new_current_thread().enable_time().build().unwrap();"
    )
    for name, args, _ in cases:
        hints = typing.get_type_hints(getattr(ref, name))
        params = [p for p in hints if p != "return"]
        call = ", ".join(rust_value(a, hints[p]) for a, p in zip(args, params, strict=False))
        invoke = f"{stem}::{name}({call})"
        if name in coroutines:
            invoke = f"rt.block_on({invoke})"
        if name in fallible:
            body = f'match {invoke} {{ Ok(v) => serde_json::to_string(&v).unwrap(), Err(e) => format!("{ERR}{{}}", e.kind.name) }}'
        else:
            body = f"serde_json::to_string(&{invoke}).unwrap()"
        lines.append(
            f'    println!("{{}}", std::panic::catch_unwind(|| {body}).unwrap_or_else(|_| "{PANIC}".to_string()));'
        )
    return "\n".join(lines) + "\n}\n"


ASYNC_CASES: list[tuple[str, list[Any], Any]] = [
    ("double", [4], 8), ("total", [[1, 2, 3]], 12), ("total", [[]], 0),
    ("checked", [5], 5), ("checked", [-1], "ERR:ValueError"),
    ("safe", [5], 5), ("safe", [-1], -1), ("chain", [3], 6), ("chain", [-3], "ERR:ValueError"),
    ("plain", [1], 2),
]  # fmt: skip
LIB_CASES: list[tuple[str, list[Any], Any]] = [
    ("parse", ['{"a": 1, "b": 2}'], 2), ("parse", ["[1, 2, 3]"], -3), ("parse", ["5"], 0),
    ("parse", ["{oops"], PANIC),
    ("safe_parse", ['{"b": 1, "a": [1.5, "x", null, true]}'], '{"b": 1, "a": [1.5, "x", null, true]}'),
    ("safe_parse", ["{"], "invalid"), ("safe_parse", ["[]"], "[]"),
    ("roundtrip", ['{"k": "é😀", "n": 2.0, "i": 10}'], None), ("roundtrip", ['"a\\nb\\t"'], None),
    ("dump_dict", [{"z": 1, "a": 2}], '{"z": 1, "a": 2}'), ("dump_dict", [{}], "{}"),
    ("dump_list", [["a", "é"]], '["a", "\\u00e9"]'),
    ("field", ['{"a": 5}', "a"], "5"), ("field", ['{"a": 5}', "z"], '"none"'),
    ("kinds", [1, "s", [1]], [True, False, True, False, True, True]),
    ("maybe_kind", [3], True), ("maybe_kind", [None], False),
    ("last_dot", ["a.b.c"], ["a.b", "c"]), ("last_dot", ["abc"], ["abc"]),
    ("lines", ["a\nb\r\nc"], ["a", "b", "c"]), ("lines", [""], []),
]  # fmt: skip
STDLIB_CASES: list[tuple[str, list[Any], Any]] = [
    ("slugify", ["Hello, World! 2024"], "hello-world-2024"), ("slugify", ["--a--"], "a"),
    ("year_of", ["on 2024-05-17"], "2024/05"), ("year_of", ["nothing"], "none"),
    ("parts", ["a1 b_2, c"], ["a1", "b_2", "c"]), ("split_commas", ["a , b,c"], ["a", "b", "c"]),
    ("swap", ["joe@example and ann@site"], "example at joe and site at ann"),
    ("is_number", ["-12"], True), ("is_number", ["12x"], False),
    ("starts_ab", ["abc"], True), ("starts_ab", ["xab"], False),
    ("digest", ["abc"], "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"),
    ("md5", ["abc"], "900150983cd24fb0d6963f7d28e17f72"), ("digest", ["héllo"], None),
    ("b64", ["hello?>"], "aGVsbG8/Pg=="), ("unb64", ["aGVsbG8/Pg=="], "hello?>"),
    ("safe_unb64", ["aGVsbG8/Pg=="], "hello?>"), ("safe_unb64", ["!!"], ""), ("safe_unb64", ["YQ"], "bad"),
    ("uid_len", [], 36), ("clock_moves", [], True), ("noisy", [7], 7),
]  # fmt: skip
VALUE_CASES: list[tuple[str, list[Any], Any]] = [
    ("year", ["on 2024-05-17"], "2024"), ("year", ["none"], ""),
    ("words", ["The a cat, the Dog"], ["The", "cat", "Dog"]),
    ("lookup", ["a"], 1), ("lookup", ["zz"], 10), ("direct", ["b"], 2), ("direct", ["z"], PANIC),
    ("joined", [], "xykva,the"), ("prefixed", ["ref-1"], True), ("prefixed", ["x"], False),
    ("copied", [], ["k", "v"]),
]  # fmt: skip
MODEL_CASES: list[tuple[str, list[Any], Any]] = [
    ("dumps", [3], '{"x":3,"y":0,"label":null,"tags":["a"]}'), ("dumps_clean", [3], '{"x":3,"y":0,"tags":[]}'),
    ("dump_key", [1], 4), ("dump_text", [2], '{"x": 2, "y": 0, "label": null, "tags": []}'),
    ("parse", ['{"x": 1}'], "1,0,0"), ("parse", ['{"x": 1, "y": 2, "tags": ["q"], "extra": 1}'], "1,2,1"),
    ("parse", ['{"y": 2}'], "invalid"), ("parse", ["nope"], "invalid"),
    ("moved", [7], "1,5,7"), ("strings", ["a=b=c"], None), ("strings", ["Straße"], None), ("strings", ["-42"], None),
    ("position", ["ab=c"], 2), ("position", ["abc"], PANIC), ("safe_position", ["abc"], -1),
    ("escape", ["<a href=\"x\">'&'</a>"], None), ("encode", ["a b/c?é&=+%"], None),
    ("finite", [1.5], [True, False, False]),
]  # fmt: skip
TRIAL_CASES: list[tuple[str, list[Any], Any]] = [
    ("cell", [None], "NULL"), ("cell", [0], "other"), ("cell", [""], "other"),
    ("present", [None], False), ("present", [[1]], True), ("eq_none", [None], True), ("eq_none", [False], False),
    ("last_seen", [[1, 2, 3]], 3), ("last_seen", [[]], 0),
    ("last_pair", [[(1, "a"), (7, "b"), (2, "c")]], "7b"), ("last_pair", [[]], "-1none"),
    ("param_loop", [9, [1, 2]], 2), ("param_loop", [9, []], 9),
    ("branch_prebound", [True], 2), ("branch_prebound", [False], 100),
    ("optional_object", [None], [True, False]),
    ("narrow", [None], -1), ("narrow", ["héé"], 3), ("narrow_assert", [1], 2), ("narrow_assert", [None], PANIC),
    ("narrow_loop", [[1, None, 5]], 6), ("titles", ["hELLO wORLD-x o'neil"], None), ("titles", [""], None),
    ("rounding", [2.675], None), ("rounding", [0.125], None), ("rounding", [-2.5], None), ("rounding", [1e22], None),
    ("grouped", [1234567, -9876543.215], None), ("grouped", [-5, 0.5], None),
    ("prefixes", ["abc yz"], [True, True]), ("prefixes", ["cab"], [False, False]),
    ("use_apply", [4], 12),
    ("mixed", [2], '[true, 2, "s", null]{"n": 2, "name": "x", "ok": true}'),
    ("quo", [123456.789, 0.0001], None), ("quo", [-7.5, 2.0], -4.0), ("quo", [1.0, 0.0], PANIC),
    ("rem", [-0.0, 0.3], None), ("rem", [7.5, -2.0], -0.5), ("rem", [1.0, 0.0], PANIC),
    ("ratio", [1.0, 4.0], 0.25), ("ratio", [1.0, 0.0], PANIC),
    ("strip_all", ["\x1c x \x1f"], None), ("words", ["a\x1cb\x1d  c\x1f"], ["a", "b", "c"]),
    ("spaces", ["\x1c\x1f "], True), ("spaces", [""], False),
    ("money", [2.5], None), ("money", [-1.0], None), ("money", [float("nan")], None), ("money", [float("inf")], None),
    ("show", [0.30000000000000004, 1e15], "1000000000000000.2"), ("show", [0.1, 0.2], None), ("show", [1e16, 0.0], None),
    ("show", [123456789.0, 0.000001], None), ("show", [5e-05, 0.0], None),
    ("parse_int", ["1_000"], 1000), ("parse_int", ["\u0664\u0662"], 42), ("parse_int", [" -7 "], -7),
    ("parse_int", ["1__0"], PANIC), ("parse_int", ["x"], PANIC), ("parse_float", ["1_0.5"], 10.5),
    ("parse_float", ["inf"], None), ("lazy", [[1, 2, 3]], 12),
    ("pick", [{"a": None, "b": 1}, "a"], None), ("pick", [{"b": 1}, "b"], 1), ("pick", [{}, "z"], None), ("optional_object", [{"a": None}], [False, True]),
]  # fmt: skip
VALIDATION_CASES: list[tuple[str, list[Any], Any]] = [
    ("row", ['{"name": "  n  "}'], None),
    ("row", ['{"name": "n", "title": " t ", "code": " ab "}'], None),
    ("row", ['{"name": "n", "code": "a1"}'], None),
    ("row", ['{"name": "n", "extra": 1}'], None),
    ("row", ["{}"], None),
    ("req", ['{"content": "c", "maybe": 1}'], None),
    ("req", ['{"content": "", "maybe": null}'], None),
    ("req", ['{"content": "  ", "maybe": null}'], None),
    ("req", ['{"content": "c", "maybe": 1, "timeout": 999}'], None),
    ("req", ['{"content": "c", "maybe": 1, "timeout": "45"}'], None),
    ("req", ['{"content": "c", "maybe": 1, "timeout": 45.0}'], None),
    ("req", ['{"content": "c", "maybe": 1, "timeout": 45.5}'], None),
    ("req", ['{"content": "c", "maybe": 1, "timeout": null}'], None),
    ("req", ['{"content": "c", "maybe": 1, "timeout": true}'], None),
    ("req", ['{"content": "c", "maybe": 1, "ratio": "0.25"}'], None),
    ("req", ['{"content": "c", "maybe": 1, "ratio": 1}'], None),
    ("req", ['{"content": "c", "maybe": 1, "step": 7}'], None),
    ("req", ['{"content": "c", "maybe": 1, "step": "1_0"}'], None),
    ("req", ['{"content": "c", "maybe": 1, "tags": ["a", "b", "c"]}'], None),
    ("req", ['{"content": "c", "maybe": 1, "tags": ["a"]}'], None),
    ("req", ['{"content": "c", "maybe": 1, "flag": "yes"}'], None),
    ("req", ['{"content": "c", "maybe": 1, "flag": 0}'], None),
    ("req", ['{"content": "c", "maybe": 1, "flag": "maybe"}'], None),
    ("req", ['{"content": "c"}'], None),
    ("req", ['{"content": "c", "maybe": 10}'], None),
    ("req", ['{"content": "c", "maybe": "3"}'], None),
    ("req", ['{"content": "c", "maybe": 1, "label": "   "}'], None),
    ("req", ['{"content": "c", "maybe": 1, "label": "  hi "}'], None),
    ("req", ['{"content": 5, "maybe": 1}'], None),
    ("shown", ["{}"], None),
    ("shown", ['{"Shown": "y", "camelIn": 3}'], None),
    ("shown", ['{"shown": "z"}'], None),
    ("shown", ['{"camelIn": 9}'], None),
]
MODULES = {
    "equiv_semantics": CASES,
    "exc_flow": EXC_CASES,
    "equiv_async": ASYNC_CASES,
    "equiv_library": LIB_CASES,
}


@pytest.mark.parametrize("release", [False, True], ids=["debug", "release"])
@pytest.mark.parametrize("stem", list(MODULES))
def test_rust_agrees_with_python(
    stem: str, release: bool, tmp_path: Path, target_dir: Path
) -> None:
    """Checked integers must behave identically in debug and release (no silent wrapping)."""
    if stem in ("equiv_models", "equiv_validation"):
        pytest.importorskip("pydantic")  # the reference module needs it
    cases = MODULES[stem]
    ref = _load_reference(stem)
    source = (DATA / f"{stem}.py").read_text(encoding="utf-8")
    result = translate_source(source, f"{stem}.py", Config())
    assert not result.todos, [(t.code, t.line, t.python_snippet) for t in result.todos]
    fallible = set(re.findall(r"pub (?:async )?fn (\w+)\([^)]*\) -> Result<", result.rust))
    coroutines = set(re.findall(r"pub async fn (\w+)", result.rust))
    harness = _harness(stem, cases, fallible, coroutines)
    out = run_binary({stem: result.rust}, harness, tmp_path, target_dir, release)
    assert len(out) == len(cases), out
    mismatches = []
    for (name, args, hand), got in zip(cases, out, strict=True):
        want = expected(ref, name, args)
        if hand == OVERFLOW:  # Python succeeds; the Rust side must refuse instead of wrapping
            assert not want.startswith(ERR), (name, args)
            want = PANIC
        elif hand == PANIC:
            assert want.startswith(ERR), (name, args, want)
        elif isinstance(hand, str) and hand.startswith(ERR):
            assert want == hand, (name, args, hand, want)
        elif hand is not None:  # hand-computed value must equal what Python itself says
            assert canonical(json.dumps(hand, ensure_ascii=False)) == canonical(want), (
                name,
                args,
                hand,
                want,
            )
        if not agrees(got, want):
            mismatches.append((name, args, got, want))
    assert not mismatches, "\n".join(map(str, mismatches[:15]))


@pytest.mark.parametrize("stem", list(MODULES))
def test_every_reference_function_has_cases(stem: str) -> None:
    if stem in ("equiv_models", "equiv_validation"):
        pytest.importorskip("pydantic")
    ref = _load_reference(stem)
    funcs = {
        n
        for n, f in vars(ref).items()
        if isinstance(f, types.FunctionType) and f.__module__ == ref.__name__
    }
    covered = {c[0] for c in MODULES[stem]}
    assert funcs - {"apply"} <= covered, funcs - covered
