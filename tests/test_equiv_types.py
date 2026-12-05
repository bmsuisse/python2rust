"""Type model of the equiv rung: annotations, Rust types, generation, shrinking (no cargo, no exec)."""

from __future__ import annotations

import ast
import random

import pytest

from python2rust.verify.equiv import harness as h
from python2rust.verify.equiv import types as t


def ann(text: str, models: set[str] | None = None) -> t.Ty:
    return t.parse_ann(ast.parse(text, mode="eval").body, models or set())


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("int", ("int",)),
        ("list[str]", ("list", ("str",))),
        ("dict[str, float]", ("dict", ("float",))),
        ("tuple[int, str]", ("tuple", (("int",), ("str",)))),
        ("tuple[int, ...]", ("tuplev", ("int",))),
        ("Optional[int]", ("opt", ("int",))),
        ("int | None", ("opt", ("int",))),
        ("None | list[int]", ("opt", ("list", ("int",)))),
        ("typing.List[bool]", ("list", ("bool",))),
        ("'list[int]'", ("list", ("int",))),
        ("None", ("none",)),
    ],
)
def test_parse_python_annotations(text, expected):
    assert ann(text) == expected


@pytest.mark.parametrize(
    "text",
    ["Any", "set[int]", "int | str", "dict[int, str]", "list", "Callable[[int], int]", "Foo"],
)
def test_unsupported_annotations_have_a_reason(text):
    with pytest.raises(t.Unsupported):
        ann(text)


def test_missing_annotation_is_unsupported():
    with pytest.raises(t.Unsupported, match="missing"):
        t.parse_ann(None)


@pytest.mark.parametrize(
    ("text", "kind", "owned", "ref"),
    [
        ("i64", "int", "i64", False),
        ("usize", "int", "usize", False),
        ("f64", "float", "f64", False),
        ("bool", "bool", "bool", False),
        ("String", "str", "String", False),
        ("&str", "str", "String", True),
        ("&String", "str", "String", True),
        ("()", "unit", "()", False),
        ("Vec<i64>", "vec", "Vec<i64>", False),
        ("&[String]", "vec", "Vec<String>", True),
        ("&Vec<f64>", "vec", "Vec<f64>", True),
        ("Option<String>", "opt", "Option<String>", False),
        ("(i64, String)", "tuple", "(i64, String)", False),
        ("std::collections::HashMap<String, i64>", "map", "HashMap<String, i64>", False),
        ("IndexMap<String, Vec<i64>>", "map", "IndexMap<String, Vec<i64>>", False),
        ("Result<i64, MathError>", "result", "", False),
    ],
)
def test_parse_rust_types(text, kind, owned, ref):
    rt = t.parse_rust_type(text)
    assert (rt.kind, rt.owned, rt.ref) == (kind, owned, ref)


@pytest.mark.parametrize(
    "text",
    ["&mut Vec<i64>", "Foo", "Box<i64>", "HashMap<i64, i64>", "Vec<&str>", "[i64; 3]", "impl Fn()"],
)
def test_unsupported_rust_types(text):
    with pytest.raises(t.Unsupported):
        t.parse_rust_type(text)


def test_result_keeps_the_error_type():
    rt = t.parse_rust_type("Result<Vec<i64>, MathError>")
    assert rt.name == "MathError" and rt.args[0].kind == "vec"


def test_compat_matches_python_and_rust_shapes():
    assert t.compat(("int",), t.parse_rust_type("i64")) is None
    assert t.compat(("list", ("str",)), t.parse_rust_type("&[String]")) is None
    assert t.compat(("opt", ("float",)), t.parse_rust_type("Option<f64>")) is None
    assert t.compat(("dict", ("int",)), t.parse_rust_type("IndexMap<String, i64>")) is None
    assert t.compat(("tuple", (("int",), ("str",))), t.parse_rust_type("(i64, String)")) is None
    assert t.compat(("int",), t.parse_rust_type("f64"))
    assert t.compat(("tuple", (("int",),)), t.parse_rust_type("(i64, i64)"))
    assert t.compat(("str",), t.parse_rust_type("Vec<String>"))


def test_fits_distinguishes_bool_from_int():
    assert t.fits(("int",), 3) and not t.fits(("int",), True) and not t.fits(("int",), 1.0)
    assert t.fits(("float",), 3) and t.fits(("float",), 2.5) and not t.fits(("float",), "x")
    assert t.fits(("opt", ("str",)), None) and t.fits(("tuple", (("int",), ("str",))), (1, "a"))
    assert not t.fits(("tuple", (("int",),)), (1, 2))


def test_wire_format_tags_non_finite_floats():
    assert t.to_wire([float("nan"), float("inf"), -float("inf"), 1.5, (1, 2)]) == [
        {"$f": "nan"},
        {"$f": "inf"},
        {"$f": "-inf"},
        1.5,
        [1, 2],
    ]


def test_has_bigint_looks_inside_containers():
    assert t.has_bigint([1, [2**63], {"a": 3}]) and not t.has_bigint([2**63 - 1, -(2**63)])


def test_edges_include_unicode_empty_and_big_values():
    assert "" in t.gen_edges(("str",)) and any(
        ord(c) > 0x1F000 for s in t.gen_edges(("str",)) for c in s
    )
    assert {0, -1, 2**40} <= set(t.gen_edges(("int",)))
    assert t.I64_MAX + 1 in t.gen_edges(("int",), probe=True)
    floats = t.gen_edges(("float",))
    assert any(f != f for f in floats) and float("inf") in floats
    assert [] in t.gen_edges(("list", ("int",))) and None in t.gen_edges(("opt", ("int",)))


def test_random_generation_is_deterministic_and_typed():
    ty: t.Ty = ("dict", ("list", ("opt", ("int",))))
    a = [t.gen_random(ty, random.Random(7)) for _ in range(3)]
    b = [t.gen_random(ty, random.Random(7)) for _ in range(3)]
    assert a == b and all(t.fits(ty, v) for v in a)


def test_greedy_shrinker_reaches_a_minimal_counterexample():
    # "fails" when some element is >= 10 and the string is non-empty
    def fails(args):
        xs, s = args
        return any(x >= 10 for x in xs) and bool(s)

    small = t.shrink([("list", ("int",)), ("str",)], [[3, 99, -4, 1000], "héllo wörld"], fails)
    assert small == [[10], "h"] or (
        len(small[0]) == 1 and 10 <= small[0][0] < 20 and len(small[1]) == 1
    )


def test_shrinker_drops_dict_keys_and_nulls_options():
    def fails(args):
        d, _ = args
        return "k" in d

    small = t.shrink(
        [("dict", ("int",)), ("opt", ("str",))], [{"a": 5, "k": 9, "z": 1}, "x"], fails
    )
    assert small == [{"k": 0}, None]


def test_shrink_candidates_are_strictly_simpler_for_ints():
    assert 0 in list(t.shrink_candidates(("int",), 5)) and 0 in list(
        t.shrink_candidates(("int",), -5)
    )
    assert list(t.shrink_candidates(("int",), 0)) == []


# --- Rust signature extraction -------------------------------------------------------------------

RUST = """
// pub fn commented(a: i64) -> i64 { a }
pub fn add(a: i64, b: i64) -> i64 {
    a + b
}

pub fn greet(name: &str) -> String {
    format!("hi {}", name)
}

pub fn safe(a: i64) -> Result<i64, MathError> {
    Ok(a)
}

pub fn r#type(x: i64) -> i64 { x }

pub fn generic<T: Clone>(x: T) -> T { x }

pub async fn later(x: i64) -> i64 { x }

fn hidden(x: i64) -> i64 { x }

impl Thing {
    pub fn method(&self, x: i64) -> i64 { x }
}

#[derive(Serialize, Deserialize, Debug)]
pub struct Good { pub a: i64 }

pub struct Plain { pub a: i64 }
"""


def test_find_rust_fn_reads_signature_and_source():
    sig = h.find_rust_fn(RUST, "add")
    assert [(n, p.kind) for n, p in sig.params] == [("a", "int"), ("b", "int")]
    assert sig.ret.kind == "int" and sig.is_pub and "a + b" in sig.text
    g = h.find_rust_fn(RUST, "greet")
    assert g.params[0][1].ref and g.params[0][1].owned == "String"
    assert h.find_rust_fn(RUST, "safe").ret.kind == "result"
    assert h.find_rust_fn(RUST, "type").ident == "r#type"


@pytest.mark.parametrize(
    ("name", "why"),
    [
        ("commented", "no top-level"),
        ("generic", "generic"),
        ("later", "async"),
        ("method", "no top-level"),
        ("missing", "no top-level"),
    ],
)
def test_find_rust_fn_refuses_with_a_reason(name, why):
    with pytest.raises(t.Unsupported, match=why):
        h.find_rust_fn(RUST, name)


def test_non_pub_function_is_found_but_flagged():
    assert h.find_rust_fn(RUST, "hidden").is_pub is False


def test_camel_case_python_names_find_snake_case_rust():
    assert (
        h.find_rust_fn("pub fn parse_line(s: &str) -> i64 { 1 }", "parseLine").name == "parse_line"
    )


def test_rust_models_need_both_derives():
    assert h.rust_models(RUST) == {"Good": True, "Plain": False}


def test_harness_source_has_one_arm_per_function_and_catches_panics():
    plan = h.HarnessPlan(modules=["m000"])
    for name in ("add", "safe"):
        sig = h.find_rust_fn(RUST, name)
        plan.fns.append(
            h.PlanFn(f"m000::{name}", "m000", sig.ident, [p for _, p in sig.params], sig.ret)
        )
    src = h.harness_source(plan)
    assert '"m000::add" =>' in src and '"m000::safe" =>' in src
    assert "catch_unwind" in src and "indexmap::IndexMap" not in src
    assert "kind_of" in src and "preserve_order" in str(h._MIN_DEPS)


def test_scratch_env_carries_no_secrets(monkeypatch):
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "hunter2")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    env = h.scratch_env()
    assert set(env) <= {"PATH", "RUST_BACKTRACE", "PYTHONIOENCODING", "SYSTEMROOT"}
