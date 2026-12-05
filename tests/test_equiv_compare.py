"""Comparison rules of the equiv rung: functional vs strict, drift, tolerance, profile normalisers."""

from __future__ import annotations

import pytest

from python2rust.errors import UsageError
from python2rust.verify.equiv.compare import Profile, compare_case, load_profile
from python2rust.verify.equiv.procs import parse_reply

INT, FLOAT, STR = ("int",), ("float",), ("str",)


def ok(v):
    return {"ok": v}


def cmp(py, rs, ret=INT, args=(1,), profile=None, strict=False, fn="f"):
    return compare_case(list(args), py, rs, ret, fn, profile or Profile(), strict=strict)


def test_equal_ints_and_floats_are_same():
    assert cmp(ok(3), ok(3)).kind == "same"
    assert cmp(ok(0.1 + 0.2), ok(0.30000000000000004), FLOAT).kind == "same"


def test_wrong_int_is_a_hard_difference():
    r = cmp(ok(3), ok(4))
    assert r.kind == "hard" and r.diffs[0]["kind"] == "value"


def test_int_vs_bool_and_python_int_for_float_annotation():
    assert cmp(ok(1), ok(True)).kind == "hard"
    assert cmp(ok(1), ok(1.0), FLOAT).kind == "same"  # `-> float` returning an int is still 1.0


def test_python_int_outside_i64_is_overflow_drift_never_silently_equal():
    r = cmp(ok(2**63), {"err": "panic"}, args=(2**63 - 1, 1))
    assert r.kind == "drift" and "overflow" in r.reason
    r = cmp(ok(2**70), {"skip": "int out of range for i64"}, args=(2**70,))
    assert r.kind == "drift" and r.diffs[0]["kind"] == "input-unrepresentable"
    assert cmp(ok(5), ok(5), args=(2**70,)).kind == "same"  # only differences are drift


def test_rust_rejecting_an_input_python_also_rejects_is_skipped():
    r = cmp({"err": "ValueError", "mro": ["ValueError"]}, {"skip": "range"}, args=(2**70,))
    assert r.kind == "skip"


def test_float_exact_by_default_and_tolerance_from_profile():
    assert cmp(ok(1.0), ok(1.0000001), FLOAT).kind == "hard"
    assert cmp(ok(1.0), ok(1.0000001), FLOAT, profile=Profile(rel=1e-6)).kind == "same"
    assert cmp(ok(1e-12), ok(0.0), FLOAT, profile=Profile(rel=1e-6)).kind == "hard"
    assert cmp(ok(1e-12), ok(0.0), FLOAT, profile=Profile(abs=1e-9)).kind == "same"


def test_nan_and_infinity_are_explicit():
    nan, inf = float("nan"), float("inf")
    assert cmp(ok(nan), ok(nan), FLOAT).kind == "same"
    assert cmp(ok(nan), ok(1.0), FLOAT).kind == "hard"
    assert cmp(ok(inf), ok(inf), FLOAT).kind == "same"
    assert cmp(ok(inf), ok(-inf), FLOAT).kind == "hard"
    assert cmp(ok(inf), ok(1e308), FLOAT, profile=Profile(rel=0.5)).kind == "hard"


def test_wire_replies_restore_non_finite_floats():
    reply = parse_reply('{"ok": [{"$f": "nan"}, {"$f": "-inf"}, 2.5]}')
    assert reply["ok"][0] != reply["ok"][0] and reply["ok"][1] == float("-inf")


def test_strings_exact_unicode_and_soft():
    assert cmp(ok("日本語😀"), ok("日本語😀"), STR).kind == "same"
    r = cmp(ok("café"), ok("café"), STR)  # NFC vs NFD: not silently equal
    assert r.kind == "soft" and r.diffs[0]["kind"] == "text"


def test_none_vs_value_is_hard():
    ty = ("opt", INT)
    assert cmp(ok(None), ok(None), ty).kind == "same"
    r = cmp(ok(None), ok(0), ty)
    assert r.kind == "hard" and r.diffs[0]["kind"] == "null"


def test_length_and_keys_and_list_order_are_hard_dict_key_order_is_soft():
    ty = ("list", INT)
    assert cmp(ok([1, 2]), ok([1, 2, 3]), ty).diffs[0]["kind"] == "length"
    r = cmp(ok([1, 2]), ok([2, 1]), ty)  # same elements, other order: observable, so hard
    assert r.kind == "hard" and r.diffs[0]["kind"] == "order"
    d = ("dict", INT)
    assert cmp(ok({"a": 1}), ok({"b": 1}), d).kind == "hard"
    r = cmp(ok({"b": 1, "a": 2}), ok({"a": 2, "b": 1}), d)
    assert r.kind == "soft" and r.diffs[0]["kind"] == "order"
    assert (
        cmp(ok({"b": 1, "a": 2}), ok({"a": 2, "b": 1}), d, profile=Profile(dict_order=False)).kind
        == "same"
    )
    assert cmp(ok({"b": 1, "a": 2}), ok({"b": 1, "a": 3}), d).kind == "hard"


def test_tuples_compare_positionally():
    ty = ("tuple", (INT, STR))
    assert cmp(ok([1, "a"]), ok([1, "a"]), ty).kind == "same"
    assert cmp(ok([1, "a"]), ok([2, "a"]), ty).kind == "hard"


def test_result_vs_exception_is_always_different():
    exc = {"err": "ValueError", "mro": ["ValueError", "Exception"], "msg": "x"}
    assert cmp(ok(1), exc).kind == "hard"
    assert cmp(exc, ok(1)).kind == "hard"
    assert cmp(ok(1), {"err": "panic"}).kind == "hard"


def test_exception_kinds_map_through_the_table():
    zde = {"err": "ZeroDivisionError", "mro": ["ZeroDivisionError", "ArithmeticError", "Exception"]}
    assert cmp(zde, {"err": "DivisionByZero"}).kind == "same"
    assert cmp(zde, {"err": "DivByZero"}).kind == "same"
    assert cmp(zde, {"err": "ParseError"}).kind == "hard"
    ve = {"err": "ValueError", "mro": ["ValueError", "Exception"]}
    assert cmp(ve, {"err": "InvalidInput"}).kind == "same"
    assert (
        cmp(ve, {"err": "Error"}).kind == "hard"
    )  # a bare String error maps to nothing by default
    custom = Profile(error_kinds={"ValueError": ["Error"]})
    assert cmp(ve, {"err": "Error"}, profile=custom).kind == "same"
    # a base class of the Python exception counts (KeyError is a LookupError)
    ke = {"err": "KeyError", "mro": ["KeyError", "LookupError", "Exception"]}
    assert cmp(ke, {"err": "Lookup"}).kind == "same"


def test_error_text_ignored_by_default_compared_on_request_and_in_strict():
    py = {"err": "ValueError", "mro": ["ValueError"], "msg": "bad value"}
    rs = {"err": "InvalidInput", "msg": '"something else"'}
    assert cmp(py, rs).kind == "same"
    assert cmp(py, rs, profile=Profile(error_text_ignore=False)).kind == "hard"  # another text
    spaced = {"err": "InvalidInput", "msg": '" bad   value "'}
    assert cmp(py, spaced, profile=Profile(error_text_ignore=False)).kind == "soft"  # layout only
    assert cmp(py, rs, strict=True).kind == "hard"
    same_text = {"err": "InvalidInput", "msg": '"bad value"'}
    assert cmp(py, same_text, profile=Profile(error_text_ignore=False)).kind == "same"


def test_strict_is_byte_equality_of_the_serialised_output():
    assert (
        cmp(ok({"a": 1, "b": 2}), ok({"a": 1, "b": 2}), ("dict", INT), strict=True).kind == "same"
    )
    assert cmp(ok(1), ok(1.0), FLOAT, strict=True).kind == "hard"  # 1 vs 1.0 differ in bytes
    assert cmp(ok("a b"), ok("a  b"), STR, strict=True).kind == "hard"
    r = cmp(ok({"b": 1, "a": 2}), ok({"a": 2, "b": 1}), ("dict", INT), strict=True)
    assert r.kind == "hard" and r.diffs[0]["kind"] == "bytes"


def test_python_timeout_and_unencodable_results_are_skipped():
    assert cmp({"__timeout__": True}, ok(1)).kind == "skip"
    assert cmp({"unencodable": "set"}, ok(1)).kind == "skip"
    assert cmp(ok(1), {"__timeout__": True}).kind == "hard"  # Rust hanging is a difference
    assert cmp(ok(1), {"__dead__": -6}).kind == "hard"


# --- profile normalisers -------------------------------------------------------------------------


def test_ignore_keys_drops_them_at_any_depth():
    ty = ("dict", ("any",))
    py = ok({"id": 1, "items": [{"id": 2, "v": 1}]})
    rs = ok({"id": 99, "items": [{"id": 3, "v": 1}]})
    assert cmp(py, rs, ty).kind == "hard"
    assert cmp(py, rs, ty, profile=Profile(ignore_keys=frozenset({"id"}))).kind == "same"


def test_regex_normalisers_blank_out_time_and_uuid_noise():
    prof = Profile(
        regex=[
            (r"\d{4}-\d\d-\d\dT[\d:.]+Z", "<ts>"),
            (r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", "<uuid>"),
        ]
    )
    py = ok("at 2024-01-02T03:04:05Z id 123e4567-e89b-12d3-a456-426614174000")
    rs = ok("at 2030-09-09T10:11:12.5Z id 00000000-0000-0000-0000-000000000000")
    assert cmp(py, rs, STR).kind == "hard"  # other digits are a value, not presentation
    assert cmp(py, rs, STR, profile=prof).kind == "same"


def test_whitespace_normaliser_collapses_runs():
    assert cmp(ok("a  b\n c"), ok("a b c"), STR, profile=Profile(whitespace=True)).kind == "same"


def test_set_order_compares_lists_as_multisets_for_listed_functions():
    ty = ("list", STR)
    py, rs = ok(["b", "a", "c"]), ok(["a", "b", "c"])
    assert cmp(py, rs, ty).kind == "hard"
    assert cmp(py, rs, ty, profile=Profile(set_order=True)).kind == "same"
    assert cmp(py, rs, ty, profile=Profile(set_order=frozenset({"f"}))).kind == "same"
    assert cmp(py, rs, ty, profile=Profile(set_order=frozenset({"other"}))).kind == "hard"
    assert cmp(ok(["a", "a"]), ok(["a", "b"]), ty, profile=Profile(set_order=True)).kind == "hard"
    assert (
        cmp(ok([1, 1]), ok([1, 2]), ("list", INT), profile=Profile(set_order=True)).kind == "hard"
    )


# --- profile loading -----------------------------------------------------------------------------


def test_load_profile_from_toml(tmp_path):
    cfg = tmp_path / "p.toml"
    cfg.write_text(
        """
[patch_gate]
allow = []

[equivalence]
ignore_keys = ["id", "created_at"]
set_order = ["tags"]
float_tolerance = { rel = 1e-9, abs = 1e-12 }
error_text_ignore = false
whitespace = true
dict_order = false
bigint = "fail"
regex = [{ pattern = "\\\\d+", replace = "N" }]

[equivalence.error_kinds]
ValueError = ["Invalid"]
""",
        encoding="utf-8",
    )
    p = load_profile(str(cfg))
    assert p.ignore_keys == {"id", "created_at"} and p.set_order == {"tags"}
    assert (p.rel, p.abs) == (1e-9, 1e-12) and not p.error_text_ignore and p.whitespace
    assert not p.dict_order and p.bigint == "fail" and p.regex == [("\\d+", "N")]
    assert p.error_kinds == {"ValueError": ["Invalid"]}
    assert p.to_dict()["float_tolerance"] == {"rel": 1e-9, "abs": 1e-12}


def test_load_profile_defaults_without_a_table(tmp_path):
    cfg = tmp_path / "p.toml"
    cfg.write_text('[patch_gate]\nallow = ["x"]\n', encoding="utf-8")
    assert load_profile(str(cfg)) == Profile() and load_profile(None) == Profile()


@pytest.mark.parametrize(
    "body",
    ['[equivalence]\nbogus = 1\n', '[equivalence]\nbigint = "maybe"\n',
     '[equivalence]\nregex = [{ pattern = "(" }]\n', "[equivalence]\nignore_keys = [1]\n"],
)  # fmt: skip
def test_invalid_profile_is_a_usage_error(tmp_path, body):
    cfg = tmp_path / "p.toml"
    cfg.write_text(body, encoding="utf-8")
    with pytest.raises(UsageError):
        load_profile(str(cfg))


def test_signed_zero_is_a_difference():
    from python2rust.verify.equiv.compare import Profile, _float_eq

    assert not _float_eq(0.0, -0.0, Profile()) and not _float_eq(-0.0, 0.0, Profile(rel=1e-9))
    assert _float_eq(0.0, 0.0, Profile()) and _float_eq(-0.0, -0.0, Profile())
    assert _float_eq(1.0, 1.0 + 1e-12, Profile(rel=1e-9))


def test_a_generic_rust_error_kind_does_not_stand_for_every_python_exception():
    from python2rust.verify.equiv.compare import Profile, kinds_match

    mro = ["ZeroDivisionError", "ArithmeticError", "Exception", "BaseException"]
    assert not kinds_match(mro, "Exception", Profile())
    assert not kinds_match(mro, "BaseException", Profile())
    assert kinds_match(mro, "DivisionByZero", Profile())  # the specific kind still matches
    assert kinds_match(["Exception", "BaseException"], "Exception", Profile())  # the class itself


def test_bigint_modes_are_validated_and_default_to_fail(tmp_path):
    from python2rust.errors import UsageError
    from python2rust.verify.equiv.compare import Profile, load_profile

    assert Profile().bigint == "fail"
    cfg = tmp_path / "p.toml"
    cfg.write_text('[equivalence]\nbigint = "strict"\n', encoding="utf-8")
    assert load_profile(str(cfg)).bigint == "strict"
    cfg.write_text('[equivalence]\nbigint = "maybe"\n', encoding="utf-8")
    import pytest

    with pytest.raises(UsageError):
        load_profile(str(cfg))


# --- accept_judged is a human's standing decision in the TOML -----------------------------------


def test_accept_judged_is_read_from_the_toml_and_is_not_part_of_the_judge_key(tmp_path):
    cfg = tmp_path / "python2rust.toml"
    assert load_profile(None).accept_judged is False
    cfg.write_text("[equivalence]\naccept_judged = true\n", encoding="utf-8")
    on = load_profile(str(cfg))
    assert on.accept_judged is True
    assert on.to_dict() == Profile().to_dict()  # the cache key does not depend on it


def test_accept_judged_must_be_a_boolean(tmp_path):
    cfg = tmp_path / "python2rust.toml"
    cfg.write_text('[equivalence]\naccept_judged = "yes"\n', encoding="utf-8")
    with pytest.raises(UsageError, match="accept_judged"):
        load_profile(str(cfg))


def test_init_does_not_write_a_bigint_report_policy_for_any_answer(tmp_path):
    from python2rust.workflow.interview import render_toml, resolve

    for answers in ({}, {"equivalence": "strict"}):
        values, _ = resolve(answers, defaults=True)
        cfg = tmp_path / "python2rust.toml"
        cfg.write_text(render_toml(values), encoding="utf-8")
        assert load_profile(str(cfg)).bigint == "fail"
        active = [ln for ln in cfg.read_text().splitlines() if not ln.startswith("#")]
        assert 'bigint = "fail"' in active and 'bigint = "report"' not in active


def test_an_output_flood_is_a_hard_rust_failure_and_a_python_skip():
    flood = {"__output__": "output limit exceeded"}
    rust = cmp(ok(1), flood)
    assert rust.kind == "hard" and "output limit exceeded" in rust.reason
    py = cmp(flood, ok(1))
    assert py.kind == "skip" and "output limit exceeded" in py.reason


# --- only layout is soft: a value difference never reaches a judge ------------------------------


@pytest.mark.parametrize(
    ("py", "rs"),
    [
        ("a  b\n", "a b"),  # whitespace
        ("  ok ", "ok"),
        ("caf\u00e9", "cafe\u0301"),  # NFC vs NFD
        ("\uff46\uff55\uff4c\uff4c", "full"),  # full-width forms (NFKC)
        ('{"a": 1, "b": [1, 2]}', '{"b":[1,2],"a":1}'),  # JSON layout and key order
    ],
)
def test_layout_only_string_differences_are_soft(py, rs):
    r = cmp(ok(py), ok(rs), STR)
    assert r.kind == "soft" and r.diffs[0]["kind"] == "text"


@pytest.mark.parametrize(
    ("py", "rs"),
    [
        ("abc", "abd"),  # a letter
        ("total: 10", "total: 11"),  # a digit
        ("-5", "5"),  # a sign
        ("1.50", "1.5"),  # a point and a digit
        ("1,000", "1000"),
        ("Hello", "hello"),  # case
        ("a, b", "b, a"),  # order inside the text
        ('{"a": 1}', '{"a": 2}'),  # JSON with another value
        ('{"a": 1}', '{"a": 1.0}'),
        ("yes", "no"),
    ],
)
def test_a_value_difference_in_a_string_is_hard_and_never_a_judge_candidate(py, rs):
    r = cmp(ok(py), ok(rs), STR)
    assert r.kind == "hard" and r.diffs[0]["kind"] == "text" and not r.diffs[0]["soft"]


def test_presentation_only_is_symmetric_and_total():
    from python2rust.verify.equiv.compare import presentation_only

    assert presentation_only("a b", "ab") and presentation_only("ab", "a b")
    assert not presentation_only("", "x") and not presentation_only("[1]", "[ 2 ]")
    assert not presentation_only("not json {", "{ not json")
