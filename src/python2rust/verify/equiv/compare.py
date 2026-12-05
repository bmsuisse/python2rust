"""Comparing what the Python function returned with what the Rust function returned.

`strict`: byte equality of the serialised outputs. `functional` (default): canonical JSON compare
(ints exact, floats exact unless a tolerance is set, NaN/inf explicit, strings exact, dict key order
checked, exceptions compared by kind), then the rule normalisers of the project's `[equivalence]`
profile. A difference is either *hard* (a value, shape, null, result-vs-exception difference: the
functions differ, no judge is asked) or *soft* (only text layout or dict key order differ: a
judge may rule on it, otherwise `needs-judgement`). Soft is narrow: a string differing only in
whitespace, Unicode form or JSON layout, a dict's key order. A different letter, digit, sign or
point, or a reordered list, is hard. Ints outside i64 turn a difference into an
overflow *drift* finding instead of a plain failure.
"""

from __future__ import annotations

import json
import math
import re
import tomllib
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from python2rust.errors import UsageError
from python2rust.verify.equiv.types import Ty, has_bigint

# Python exception class -> normalised Rust error kinds that mean the same (extend in the profile).
DEFAULT_ERROR_KINDS: dict[str, list[str]] = {
    "ZeroDivisionError": ["zerodivision", "divisionbyzero", "divbyzero", "dividebyzero", "division"],
    "ValueError": ["value", "invalidvalue", "invalidinput", "badvalue", "parse", "parseint", "parsefloat"],
    "KeyError": ["key", "keynotfound", "missingkey", "notfound", "nosuchkey"],
    "IndexError": ["index", "indexoutofrange", "indexoutofbounds", "outofbounds", "outofrange"],
    "TypeError": ["type", "typemismatch", "wrongtype"],
    "OverflowError": ["overflow"],
    "AttributeError": ["attribute", "missingattribute"],
    "AssertionError": ["assertion", "assertionfailed"],
    "RuntimeError": ["runtime"],
    "NotImplementedError": ["notimplemented"],
}  # fmt: skip

_KNOWN_KEYS = {
    "ignore_keys", "regex", "set_order", "float_tolerance", "error_text_ignore", "whitespace",
    "dict_order", "bigint", "error_kinds", "accept_judged",
}  # fmt: skip


@dataclass
class Profile:
    """The `[equivalence]` table of the project TOML."""

    ignore_keys: frozenset[str] = frozenset()
    regex: list[tuple[str, str]] = field(default_factory=list)  # (pattern, replacement)
    set_order: bool | frozenset[str] = False  # compare lists as multisets (all / listed functions)
    rel: float = 0.0
    abs: float = 0.0
    error_text_ignore: bool = True
    whitespace: bool = False
    dict_order: bool = True
    # "fail" (default): outputs that differ because of an int outside i64 fail the function, inputs
    # Rust cannot even represent are listed as drift; "report": all of it is only listed; "strict":
    # unrepresentable inputs fail too.
    bigint: str = "fail"
    error_kinds: dict[str, list[str]] = field(default_factory=dict)
    # A human's standing decision (the user edits python2rust.toml; no tool writes it) that judged
    # passes count. Not part of the comparison, so not part of `to_dict` or the judge cache key.
    accept_judged: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Canonical JSON form (also the judge cache key's profile part)."""
        return {
            "ignore_keys": sorted(self.ignore_keys),
            "regex": [list(r) for r in self.regex],
            "set_order": self.set_order
            if isinstance(self.set_order, bool)
            else sorted(self.set_order),
            "float_tolerance": {"rel": self.rel, "abs": self.abs},
            "error_text_ignore": self.error_text_ignore,
            "whitespace": self.whitespace,
            "dict_order": self.dict_order,
            "bigint": self.bigint,
            "error_kinds": {k: sorted(v) for k, v in sorted(self.error_kinds.items())},
        }

    def unordered(self, fn: str) -> bool:
        return self.set_order if isinstance(self.set_order, bool) else fn in self.set_order


def load_profile(config_path: str | None) -> Profile:
    """`[equivalence]` from the config (a table owned by the CLI, like `[patch_gate]`)."""
    if not config_path:
        return Profile()
    try:
        data = tomllib.loads(Path(config_path).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise UsageError(f"cannot read config {config_path}: {exc}") from exc
    t = data.get("equivalence", {})
    if not isinstance(t, dict):
        raise UsageError("[equivalence] must be a table")
    if unknown := sorted(set(t) - _KNOWN_KEYS):
        raise UsageError(f"unknown [equivalence] key(s): {', '.join(unknown)}")
    p = Profile()
    try:
        p.ignore_keys = frozenset(_strs(t.get("ignore_keys", []), "ignore_keys"))
        for item in t.get("regex", []):
            re.compile(item["pattern"])
            p.regex.append((item["pattern"], item.get("replace", "")))
        so = t.get("set_order", False)
        p.set_order = so if isinstance(so, bool) else frozenset(_strs(so, "set_order"))
        tol = t.get("float_tolerance", 0.0)
        if isinstance(tol, dict):
            p.rel, p.abs = float(tol.get("rel", 0.0)), float(tol.get("abs", 0.0))
        else:
            p.rel = float(tol)
        p.error_text_ignore = bool(t.get("error_text_ignore", True))
        p.whitespace = bool(t.get("whitespace", False))
        p.dict_order = bool(t.get("dict_order", True))
        p.bigint = str(t.get("bigint", "fail"))
        p.accept_judged = t.get("accept_judged", False)
        if not isinstance(p.accept_judged, bool):
            raise ValueError("accept_judged must be true or false")
        p.error_kinds = {k: _strs(v, "error_kinds") for k, v in t.get("error_kinds", {}).items()}
    except (KeyError, TypeError, ValueError, re.error) as exc:
        raise UsageError(f"invalid [equivalence] profile: {exc}") from exc
    if p.bigint not in ("report", "fail", "strict"):
        raise UsageError("[equivalence] bigint must be 'report', 'fail' or 'strict'")
    return p


def _strs(v: Any, name: str) -> list[str]:
    if not isinstance(v, list) or not all(isinstance(s, str) for s in v):
        raise ValueError(f"{name} must be a list of strings")
    return v


# --- errors -------------------------------------------------------------------------------------


def _norm_kind(s: str) -> str:
    s = re.sub(r"(Error|Exception)$", "", s) or s
    return re.sub(r"[^a-z0-9]", "", s.lower())


def kinds_match(py_names: list[str], rust_kind: str, profile: Profile) -> bool:
    """Does Rust error kind `rust_kind` stand for the Python exception (or one of its bases)?"""
    r = _norm_kind(rust_kind)
    table = {**DEFAULT_ERROR_KINDS, **profile.error_kinds}
    # `Exception` / `BaseException` are in the MRO of every Python exception: a Rust kind called
    # "Exception" (or "Error") would otherwise stand for all of them. It may only stand for a Python
    # exception that IS one of those classes.
    generic = {"Exception", "BaseException"}
    own = py_names[0] if py_names else ""
    names = [n for n in py_names if n not in generic or n == own]
    for name in names:
        if r == _norm_kind(name) or r in {_norm_kind(k) for k in table.get(name, [])}:
            return True
    return False


# --- values -------------------------------------------------------------------------------------


def _is_num(v: Any) -> bool:
    return type(v) in (int, float)


def _float_eq(a: float, b: float, p: Profile) -> bool:
    if math.isnan(a) or math.isnan(b):
        return math.isnan(a) and math.isnan(b)
    if math.isinf(a) or math.isinf(b):
        return a == b
    if a == b:  # 0.0 == -0.0 in IEEE, but the sign is observable (1/x, repr, copysign)
        return a != 0 or math.copysign(1.0, a) == math.copysign(1.0, b)
    d = abs(a - b)
    return (p.rel > 0 and d <= p.rel * max(abs(a), abs(b))) or (p.abs > 0 and d <= p.abs)


def presentation_only(a: str, b: str) -> bool:
    """Do two different strings differ only in layout? (NFKC form, whitespace, or JSON layout.)

    Anything else (a letter, digit, sign, point or punctuation mark) is a different value and must
    never reach a judge as "presentation": a judge can be talked into `same`.
    """

    def squashed(x: str) -> str:
        return "".join(unicodedata.normalize("NFKC", x).split())

    if squashed(a) == squashed(b):
        return True
    if not all(x.lstrip()[:1] in ("{", "[") for x in (a, b)):
        return False  # a bare number such as 1.50 vs 1.5 is a numeric difference, not layout
    try:
        return _json_canon(a) == _json_canon(b)
    except ValueError:
        return False


def _json_canon(text: str) -> str:
    return json.dumps(json.loads(text), sort_keys=True, ensure_ascii=False)


def _text(s: str, p: Profile) -> str:
    for pattern, repl in p.regex:
        s = re.sub(pattern, repl, s)
    return " ".join(s.split()) if p.whitespace else s


def _canon(v: Any, p: Profile) -> str:
    def walk(x: Any) -> Any:
        if isinstance(x, str):
            return _text(x, p)
        if isinstance(x, list | tuple):
            return [walk(i) for i in x]
        if isinstance(x, dict):
            return {k: walk(i) for k, i in x.items() if k not in p.ignore_keys}
        if isinstance(x, float) and not math.isfinite(x):
            return str(x)
        return x

    return json.dumps(walk(v), sort_keys=True, ensure_ascii=False)


def drift_fails(res: CaseResult, profile: Profile) -> bool:
    """Does an overflow-drift case count as a failure under the profile's `bigint` mode?"""
    if res.kind != "drift":
        return False
    if profile.bigint == "strict":
        return True
    if profile.bigint == "report":
        return False
    return any(d["kind"] != "input-unrepresentable" for d in res.diffs)


def drift_reason(res: CaseResult, profile: Profile) -> str:
    """Why an overflow-drift case failed, with the exact way a human changes the policy."""
    return (
        f"{res.reason} (bigint = {profile.bigint!r}). Rust ints are 64-bit and Python ints are not; "
        'to list such inputs instead of failing, a human sets [equivalence] bigint = "report" in '
        "python2rust.toml. Do not use --no-equiv for this."
    )


def _d(path: str, kind: str, py: Any, rs: Any, soft: bool = False) -> dict[str, Any]:
    return {"path": path, "kind": kind, "python": _safe(py), "rust": _safe(rs), "soft": soft}


def _safe(v: Any) -> Any:
    if isinstance(v, float) and not math.isfinite(v):
        return {"$f": str(v)}
    return v


def diff_values(py: Any, rs: Any, ty: Any, path: str, fn: str, p: Profile) -> list[dict[str, Any]]:
    """Differences between two decoded JSON values under `ty` (empty list = equal)."""
    k = ty[0]
    if k == "opt":
        if py is None or rs is None:
            return [] if py is None and rs is None else [_d(path, "null", py, rs)]
        return diff_values(py, rs, ty[1], path, fn, p)
    if k == "any":
        k = _infer(py)
        ty = _any_ty(k)
    if k == "float":
        if not (_is_num(py) and _is_num(rs)):
            return [_d(path, "type", py, rs)]
        return [] if _float_eq(float(py), float(rs), p) else [_d(path, "value", py, rs)]
    if k in ("int", "bool", "none"):
        same = py == rs and type(py) is type(rs)
        return [] if same else [_d(path, "type" if type(py) is not type(rs) else "value", py, rs)]
    if k == "str":
        if not (isinstance(py, str) and isinstance(rs, str)):
            return [_d(path, "type", py, rs)]
        a, b = _text(py, p), _text(rs, p)
        return [] if a == b else [_d(path, "text", py, rs, soft=presentation_only(a, b))]
    if k in ("list", "tuple", "tuplev"):
        if not (isinstance(py, list) and isinstance(rs, list)):
            return [_d(path, "type", py, rs)]
        if len(py) != len(rs):
            return [_d(path, "length", len(py), len(rs))]

        def child(i: int) -> Any:
            return ty[1][i] if k == "tuple" else ty[1]

        if p.unordered(fn):
            py, rs = sorted(py, key=lambda x: _canon(x, p)), sorted(rs, key=lambda x: _canon(x, p))
        out: list[dict[str, Any]] = []
        for i, (a, b) in enumerate(zip(py, rs, strict=True)):
            out += diff_values(a, b, child(i), f"{path}[{i}]", fn, p)
        if out and k != "tuple":
            sa = sorted(py, key=lambda x: _canon(x, p))
            sb = sorted(rs, key=lambda x: _canon(x, p))
            if [_canon(x, p) for x in sa] == [_canon(x, p) for x in sb]:
                return [_d(path, "order", py, rs)]  # a list's order is observable: hard
        return out
    if k == "dict":
        if not (isinstance(py, dict) and isinstance(rs, dict)):
            return [_d(path, "type", py, rs)]
        pk = [x for x in py if x not in p.ignore_keys]
        rk = [x for x in rs if x not in p.ignore_keys]
        if set(pk) != set(rk):
            return [_d(path, "keys", sorted(set(pk) - set(rk)), sorted(set(rk) - set(pk)))]
        sub = ty[1] if ty[1:] else ("any",)
        out = []
        for key in pk:
            out += diff_values(py[key], rs[key], sub, f"{path}.{key}", fn, p)
        if not out and p.dict_order and pk != rk:
            return [_d(path, "order", pk, rk, soft=True)]
        return out
    return [_d(path, "type", py, rs)]


def _any_ty(kind: str) -> Any:
    return (kind, ("any",)) if kind in ("list", "dict") else (kind,)


def _infer(v: Any) -> str:
    if v is None:
        return "none"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "str"
    if isinstance(v, list):
        return "list"
    return "dict"


# --- one case -----------------------------------------------------------------------------------


@dataclass
class CaseResult:
    kind: str  # same | hard | soft | drift | skip
    diffs: list[dict[str, Any]] = field(default_factory=list)
    reason: str = ""


def _ser(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def _status(reply: dict[str, Any]) -> str:
    for key in (
        "__timeout__",
        "__memory__",
        "__output__",
        "__dead__",
        "unencodable",
        "skip",
        "err",
        "ok",
    ):
        if key in reply:
            return key
    return "__dead__"


def _unquote(msg: str) -> str:
    return msg[1:-1] if len(msg) >= 2 and msg[0] == msg[-1] == '"' else msg


def compare_case(
    args: list[Any],
    py: dict[str, Any],
    rs: dict[str, Any],
    ret: Ty,
    fn: str,
    profile: Profile,
    *,
    strict: bool = False,
    observations: Sequence[tuple[int, Ty]] = (),
) -> CaseResult:
    """Classify one input: same, skip (cannot compare), hard / soft difference, or drift."""
    ps, rst = _status(py), _status(rs)
    if ps in ("__timeout__", "__memory__", "__output__", "__dead__", "unencodable"):
        why = {"__timeout__": "python timed out", "__memory__": "python hit the memory limit",
            "__output__": "python output limit exceeded",
            "__dead__": "python runner died", "unencodable": f"python returned {py.get('unencodable')}"}[ps]  # fmt: skip
        return CaseResult("skip", reason=why)
    bigint = has_bigint(args) or (ps == "ok" and has_bigint(py["ok"]))
    if rst == "skip":
        if ps == "ok":
            return CaseResult(
                "drift",
                [_d("", "input-unrepresentable", args, rs["skip"])],
                "input not representable in the Rust types",
            )
        return CaseResult("skip", reason=f"rust cannot take the input ({rs['skip']})")
    if rst in ("__timeout__", "__memory__", "__output__", "__dead__"):
        what = {
            "__timeout__": "timed out",
            "__memory__": "hit the memory limit",
            "__output__": "output limit exceeded",
        }.get(rst, "crashed (abort)")
        return CaseResult("hard", [_d("", "rust", _brief(py), f"rust {what}")], f"rust {what}")

    def settle(diffs: list[dict[str, Any]]) -> CaseResult:
        if not diffs:
            return CaseResult("same")
        if bigint:
            return CaseResult("drift", diffs, "overflow: a Python int outside i64")
        soft = all(d["soft"] for d in diffs) and not strict
        return CaseResult("soft" if soft else "hard", diffs)

    if observations:
        pafter, rafter = py.get("args_after", []), rs.get("args_after", [])
        if len(pafter) != len(observations) or len(rafter) != len(observations):
            return CaseResult("hard", [_d("/args_after", "missing-observation", pafter, rafter)])
        diffs = []
        for (index, ty), pvalue, rvalue in zip(observations, pafter, rafter, strict=True):
            pointer = f"/args_after/{index}"
            if strict:
                if _ser(pvalue) != _ser(rvalue):
                    diffs.append(_d(pointer, "bytes", pvalue, rvalue))
            else:
                diffs.extend(diff_values(pvalue, rvalue, ty, pointer, fn, profile))
        if diffs:
            return CaseResult("hard", diffs, "mutable argument state differs")
    if ps == "err" or rst == "err":
        if ps != rst:
            return settle([_d("", "result-vs-exception", _brief(py), _brief(rs))])
        if not kinds_match(py.get("mro", [py["err"]]), str(rs["err"]), profile):
            return settle([_d("", "error-kind", py["err"], rs["err"])])
        compare_text = strict or not profile.error_text_ignore
        if compare_text and _unquote(str(rs.get("msg", ""))) != str(py.get("msg", "")):
            a, b = _unquote(str(rs.get("msg", ""))), str(py.get("msg", ""))
            return settle(
                [
                    _d(
                        "",
                        "error-text",
                        py.get("msg"),
                        rs.get("msg"),
                        soft=presentation_only(a, b) and not strict,
                    )
                ]
            )
        return CaseResult("same")
    if strict:
        a, b = _ser(py["ok"]), _ser(rs["ok"])
        return settle([] if a == b else [_d("", "bytes", a, b)])
    return settle(diff_values(py["ok"], rs["ok"], ret, "", fn, profile))


def _brief(reply: dict[str, Any]) -> Any:
    if "ok" in reply:
        return {"ok": _safe(reply["ok"])}
    if "err" in reply:
        return {"err": reply["err"]}
    return {k: v for k, v in reply.items() if k.startswith("__") or k in ("skip", "unencodable")}
