"""The Rust side of `verify --level equiv`: read signatures, generate a harness binary, build it.

The harness lives in the scratch crate next to the generated modules (`m000`, `m001`, ...). It reads
JSON lines `{"fn": "m000::add", "args": [...]}` and answers `@@P2R {"ok": v}`, `{"err": kind}`
(an `Err(e)` returned by the function, kind = the variant name), `{"err": "panic"}` (caught with
`catch_unwind`), or `{"skip": why}` (an argument the Rust types cannot represent). Plain `println!`
output of the code under test is ignored by the parent because only prefixed lines count.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from python2rust.agent.patches import strip_noise
from python2rust.verify import check as chk
from python2rust.verify.check import CheckModule
from python2rust.verify.equiv.types import RTy, Unsupported, parse_rust_type

_FN = re.compile(
    r"^(?P<vis>pub(?:\([^)]*\))?\s+)?(?P<mods>(?:(?:async|unsafe|const|extern\s+\"[^\"]*\")\s+)*)"
    r"fn\s+(?:r#)?(?P<name>\w+)\s*(?P<gen><)?",
    re.M,
)
_SIGNATURE_ALIAS = re.compile(r"^pub type (Py2rsSignature\d+)\s*=\s*([^;]+);", re.M)


@dataclass
class RustSig:
    name: str  # as written in the Rust source (without r#)
    params: list[tuple[str, RTy]]
    ret: RTy
    text: str  # the function's source, for the judge
    is_pub: bool
    ident: str = ""  # the identifier to call (r# prefix when needed)


def _match(text: str, start: int, open_ch: str, close_ch: str) -> int:
    depth = 0
    for i in range(start, len(text)):
        if text[i] == open_ch:
            depth += 1
        elif text[i] == close_ch:
            depth -= 1
            if depth == 0:
                return i
    return -1


def _split_top(text: str) -> list[str]:
    out, depth, cur = [], 0, []
    for ch in text:
        if ch in "([<":
            depth += 1
        elif ch in ")]>":
            depth -= 1
        if ch == "," and depth == 0:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    if "".join(cur).strip():
        out.append("".join(cur))
    return [p.strip() for p in out]


def snake(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()


def find_rust_fn(rust: str, py_name: str) -> RustSig:
    """The top-level Rust function made from Python function `py_name`; raises `Unsupported`."""
    clean = strip_noise(rust)
    aliases = dict(_SIGNATURE_ALIAS.findall(clean))
    wanted = {py_name, snake(py_name)}
    for m in _FN.finditer(clean):
        if m.group("name") not in wanted:
            continue
        name = m.group("name")
        if m.group("gen"):
            raise Unsupported("generic Rust function")
        if "async" in m.group("mods"):
            raise Unsupported("async Rust function")
        open_at = clean.find("(", m.end())
        close_at = _match(clean, open_at, "(", ")")
        if open_at < 0 or close_at < 0:
            raise Unsupported("cannot read the Rust signature")
        brace = clean.find("{", close_at)
        header = clean[close_at + 1 : brace if brace >= 0 else len(clean)]
        header = header.split(" where ")[0]
        ret_text = header.split("->", 1)[1].strip() if "->" in header else "()"
        params: list[tuple[str, RTy]] = []
        for part in _split_top(clean[open_at + 1 : close_at]):
            if re.fullmatch(r"(?:&\s*(?:mut\s+)?)?(?:mut\s+)?self(?:\s*:.*)?", part):
                raise Unsupported("method (takes self)")
            pname, _, ptype = part.partition(":")
            ptype = ptype.strip()
            params.append(
                (pname.replace("mut ", "").strip(), parse_rust_type(aliases.get(ptype, ptype)))
            )
        end = _match(clean, brace, "{", "}") if brace >= 0 else -1
        text = rust[m.start() : end + 1] if end > 0 else rust[m.start() : close_at + 1]
        ident = f"r#{name}" if name in _KEYWORDS else name
        ret = parse_rust_type(aliases.get(ret_text, ret_text))
        return RustSig(name, params, ret, text, bool(m.group("vis")), ident)
    raise Unsupported(f"no top-level Rust function named {py_name}")


_KEYWORDS = {"as", "async", "await", "dyn", "fn", "impl", "let", "loop", "match", "mod", "move",
    "mut", "ref", "self", "static", "struct", "trait", "type", "use", "where", "box", "do", "final",
    "try", "yield", "in", "for", "if", "else", "while", "return", "break", "continue", "pub", "enum",
    "const", "crate", "extern", "false", "true", "super", "unsafe"}  # fmt: skip


def rust_models(rust: str) -> dict[str, bool]:
    """`{struct name: derives both Serialize and Deserialize}` for the module's structs."""
    clean = strip_noise(rust)
    out: dict[str, bool] = {}
    for m in re.finditer(r"^pub\s+struct\s+(\w+)", clean, re.M):
        above = clean[: m.start()].splitlines()
        attrs: list[str] = []
        while above and above[-1].strip().startswith("#["):  # the attribute lines right above it
            attrs.append(above.pop())
        derives = " ".join(attrs)
        out[m.group(1)] = "Serialize" in derives and "Deserialize" in derives
    return out


# --- harness source -----------------------------------------------------------------------------

PRELUDE = r"""use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap};
use std::io::BufRead;
use std::panic::{catch_unwind, AssertUnwindSafe};

trait FromJ: Sized { fn from_j(v: &Value) -> Result<Self, String>; }
trait ToJ { fn to_j(&self) -> Value; }

macro_rules! int_impl { ($($t:ty),*) => {$(
    impl FromJ for $t {
        fn from_j(v: &Value) -> Result<Self, String> {
            if let Some(i) = v.as_i64() {
                return <$t>::try_from(i).map_err(|_| format!("int {} out of range for {}", i, stringify!($t)));
            }
            if let Some(u) = v.as_u64() {
                return <$t>::try_from(u).map_err(|_| format!("int {} out of range for {}", u, stringify!($t)));
            }
            Err(format!("expected an integer for {}, got {}", stringify!($t), v))
        }
    }
    impl ToJ for $t { fn to_j(&self) -> Value { json!(*self) } }
)*} }
int_impl!(i8, i16, i32, i64, isize, u8, u16, u32, u64, usize);

fn tag(f: f64) -> Value {
    if f.is_nan() { json!({"$f": "nan"}) }
    else if f.is_infinite() { json!({"$f": if f > 0.0 { "inf" } else { "-inf" }}) }
    else { json!(f) }
}
impl FromJ for f64 {
    fn from_j(v: &Value) -> Result<Self, String> {
        if let Some(f) = v.as_f64() { return Ok(f); }
        match v.get("$f").and_then(|x| x.as_str()) {
            Some("nan") => Ok(f64::NAN),
            Some("inf") => Ok(f64::INFINITY),
            Some("-inf") => Ok(f64::NEG_INFINITY),
            _ => Err(format!("expected a float, got {}", v)),
        }
    }
}
impl ToJ for f64 { fn to_j(&self) -> Value { tag(*self) } }
impl FromJ for f32 { fn from_j(v: &Value) -> Result<Self, String> { Ok(f64::from_j(v)? as f32) } }
impl ToJ for f32 { fn to_j(&self) -> Value { tag(*self as f64) } }
impl FromJ for bool {
    fn from_j(v: &Value) -> Result<Self, String> { v.as_bool().ok_or_else(|| format!("expected a bool, got {}", v)) }
}
impl ToJ for bool { fn to_j(&self) -> Value { json!(*self) } }
impl FromJ for String {
    fn from_j(v: &Value) -> Result<Self, String> { v.as_str().map(String::from).ok_or_else(|| format!("expected a string, got {}", v)) }
}
impl ToJ for String { fn to_j(&self) -> Value { json!(self) } }
impl ToJ for str { fn to_j(&self) -> Value { json!(self) } }
impl FromJ for () {
    fn from_j(v: &Value) -> Result<Self, String> { if v.is_null() { Ok(()) } else { Err(format!("expected null, got {}", v)) } }
}
impl ToJ for () { fn to_j(&self) -> Value { Value::Null } }
impl<T: ToJ + ?Sized> ToJ for &T { fn to_j(&self) -> Value { (**self).to_j() } }
impl<T: FromJ> FromJ for Vec<T> {
    fn from_j(v: &Value) -> Result<Self, String> {
        v.as_array().ok_or_else(|| format!("expected an array, got {}", v))?.iter().map(T::from_j).collect()
    }
}
impl<T: ToJ> ToJ for Vec<T> { fn to_j(&self) -> Value { Value::Array(self.iter().map(|x| x.to_j()).collect()) } }
impl<T: ToJ> ToJ for [T] { fn to_j(&self) -> Value { Value::Array(self.iter().map(|x| x.to_j()).collect()) } }
impl<T: FromJ> FromJ for Option<T> {
    fn from_j(v: &Value) -> Result<Self, String> { if v.is_null() { Ok(None) } else { Ok(Some(T::from_j(v)?)) } }
}
impl<T: ToJ> ToJ for Option<T> {
    fn to_j(&self) -> Value { match self { Some(x) => x.to_j(), None => Value::Null } }
}
impl<V: FromJ> FromJ for HashMap<String, V> {
    fn from_j(v: &Value) -> Result<Self, String> {
        let o = v.as_object().ok_or_else(|| format!("expected an object, got {}", v))?;
        let mut m = HashMap::new();
        for (k, x) in o { m.insert(k.clone(), V::from_j(x)?); }
        Ok(m)
    }
}
impl<V: ToJ> ToJ for HashMap<String, V> {
    fn to_j(&self) -> Value {
        let mut keys: Vec<&String> = self.keys().collect();
        keys.sort();
        let mut o = serde_json::Map::new();
        for k in keys { o.insert(k.clone(), self[k].to_j()); }
        Value::Object(o)
    }
}
impl<V: FromJ> FromJ for BTreeMap<String, V> {
    fn from_j(v: &Value) -> Result<Self, String> {
        let o = v.as_object().ok_or_else(|| format!("expected an object, got {}", v))?;
        let mut m = BTreeMap::new();
        for (k, x) in o { m.insert(k.clone(), V::from_j(x)?); }
        Ok(m)
    }
}
impl<V: ToJ> ToJ for BTreeMap<String, V> {
    fn to_j(&self) -> Value {
        let mut o = serde_json::Map::new();
        for (k, x) in self { o.insert(k.clone(), x.to_j()); }
        Value::Object(o)
    }
}
macro_rules! tuple_impl { ($($n:tt $t:ident),+; $len:expr) => {
    impl<$($t: FromJ),+> FromJ for ($($t,)+) {
        fn from_j(v: &Value) -> Result<Self, String> {
            let a = v.as_array().ok_or_else(|| format!("expected an array, got {}", v))?;
            if a.len() != $len { return Err("tuple arity".to_string()); }
            Ok(($(<$t as FromJ>::from_j(&a[$n])?,)+))
        }
    }
    impl<$($t: ToJ),+> ToJ for ($($t,)+) {
        fn to_j(&self) -> Value { Value::Array(vec![$(self.$n.to_j()),+]) }
    }
} }
tuple_impl!(0 A; 1);
tuple_impl!(0 A, 1 B; 2);
tuple_impl!(0 A, 1 B, 2 C; 3);
tuple_impl!(0 A, 1 B, 2 C, 3 D; 4);
"""

SHARED_IMPLS = r"""
impl<T: FromJ> FromJ for python2rust_rt::Shared<T> {
    fn from_j(v: &Value) -> Result<Self, String> { T::from_j(v).map(Self::new) }
}
impl<T: ToJ> ToJ for python2rust_rt::Shared<T> {
    fn to_j(&self) -> Value { self.borrow().to_j() }
}
"""

INDEXMAP_IMPLS = r"""
use indexmap::IndexMap; // the parameter text `IndexMap<String, V>` names it unqualified
impl<V: FromJ> FromJ for indexmap::IndexMap<String, V> {
    fn from_j(v: &Value) -> Result<Self, String> {
        let o = v.as_object().ok_or_else(|| format!("expected an object, got {}", v))?;
        let mut m = indexmap::IndexMap::new();
        for (k, x) in o { m.insert(k.clone(), V::from_j(x)?); }
        Ok(m)
    }
}
impl<V: ToJ> ToJ for indexmap::IndexMap<String, V> {
    fn to_j(&self) -> Value {
        let mut o = serde_json::Map::new();
        for (k, x) in self { o.insert(k.clone(), x.to_j()); }
        Value::Object(o)
    }
}
"""

MAIN = r"""
fn kind_of(dbg: &str) -> String {
    if dbg.starts_with('"') { return "Error".to_string(); }
    dbg.chars().take_while(|c| c.is_alphanumeric() || *c == '_').collect()
}
fn emit(v: Value) { println!("@@P2R {}", v); }
fn main() {
    std::panic::set_hook(Box::new(|_| {}));
    let init_ok = module_init();
    let stdin = std::io::stdin();
    for line in stdin.lock().lines() {
        let line = match line { Ok(l) => l, Err(_) => break };
        if line.trim().is_empty() { continue; }
        let req: Value = match serde_json::from_str(&line) {
            Ok(v) => v,
            Err(e) => { emit(json!({"skip": format!("bad request: {}", e)})); continue; }
        };
        if !init_ok { emit(json!({"skip": "a module's top-level code panicked when it was initialised"})); continue; }
        let f = req["fn"].as_str().unwrap_or("").to_string();
        let args: Vec<Value> = req["args"].as_array().cloned().unwrap_or_default();
        emit(dispatch(&f, &args));
    }
}
"""


@dataclass
class PlanFn:
    key: str  # "m000::add"
    module: str  # "m000"
    ident: str
    params: list[RTy]
    ret: RTy


@dataclass
class PlanModel:
    key: str  # "model:m000::User"
    path: str  # "m000::User"


@dataclass
class HarnessPlan:
    fns: list[PlanFn] = field(default_factory=list)
    models: list[PlanModel] = field(default_factory=list)
    modules: list[str] = field(default_factory=list)
    # `<module>::py2rs_module_init` of every module that has one: the import-time statements and
    # module values, which Python runs once when the module is imported (idempotent, behind a Once).
    # The harness runs them at startup, in module order. `py2rs_main` (the same plus the
    # `if __name__ == "__main__":` body) is never called: importing a module does not run that body.
    init_calls: list[str] = field(default_factory=list)

    def uses_indexmap(self) -> bool:
        def walk(t: RTy) -> bool:
            return t.name == "IndexMap" or any(walk(c) for c in t.args)

        return any(walk(t) for f in self.fns for t in [*f.params, f.ret])


def _fn_arm(f: PlanFn, debug_err: bool) -> str:
    decls, call_args, observed = [], [], []
    for i, p in enumerate(f.params):
        decls.append(f"let a{i}: {p.owned} = FromJ::from_j(&args[{i}])?;")
        call_args.append(f"&a{i}" if p.ref else f"a{i}.clone()" if p.has_shared else f"a{i}")
        if p.has_shared:
            observed.append(f"ToJ::to_j(&a{i})")
    ret = f.ret
    if ret.kind == "result":
        err = (
            'let d = format!("{:?}", e); json!({"err": kind_of(&d), "msg": d})'
            if debug_err
            else 'json!({"err": "Error"})'
        )
        if ret.name.strip().endswith("PyError"):
            # the core's error type carries the Python exception kind: its Debug output starts with
            # the struct name, which says nothing about which exception it stands for
            err = 'json!({"err": e.kind.name, "msg": e.message.clone()})'
        out = f'match r {{ Ok(v) => json!({{"ok": ToJ::to_j(&v)}}), Err(e) => {{ {err} }} }}'
    else:
        out = 'json!({"ok": ToJ::to_j(&r)})'
    decl_text = "\n            ".join(decls)
    mut = "mut " if observed else ""
    post = f'reply["args_after"] = json!([{", ".join(observed)}]);' if observed else ""
    return f"""        "{f.key}" => (|| -> Result<Value, String> {{
            if args.len() != {len(f.params)} {{ return Err("arity".to_string()); }}
            {decl_text}
            let {mut}reply = match catch_unwind(AssertUnwindSafe(|| {f.module}::{f.ident}({", ".join(call_args)}))) {{
                Ok(r) => {out},
                Err(_) => json!({{"err": "panic"}}),
            }};
            {post}
            Ok(reply)
        }})().unwrap_or_else(|e| json!({{"skip": e}})),
"""


def _model_arm(m: PlanModel) -> str:
    return f"""        "{m.key}" => match args.first().map(|p| serde_json::from_value::<{m.path}>(p.clone())) {{
            Some(Ok(m)) => match serde_json::to_value(&m) {{
                Ok(v) => json!({{"ok": v}}),
                Err(_) => json!({{"err": "serialize"}}),
            }},
            _ => json!({{"err": "reject"}}),
        }},
"""


def harness_source(plan: HarnessPlan, *, debug_err: bool = True) -> str:
    uses = ", ".join(sorted({m.split("::")[0] for m in plan.modules}))
    arms = "".join(_fn_arm(f, debug_err) for f in plan.fns) + "".join(
        _model_arm(m) for m in plan.models
    )
    dispatch = (
        "fn dispatch(f: &str, args: &[Value]) -> Value {\n    match f {\n"
        + arms
        + '        _ => json!({"skip": format!("unknown function {}", f)}),\n    }\n}\n'
    )
    init = "".join(f"    {c}();\n" for c in plan.init_calls)
    module_init = (
        "fn module_init() -> bool {\n"
        "    std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {\n"
        + init
        + "    })).is_ok()\n}\n"
    )
    return (
        "#![allow(unused, dead_code, unused_imports)]\n"
        f"use python2rust_check::{{{uses}}};\n"
        + PRELUDE
        + (INDEXMAP_IMPLS if plan.uses_indexmap() else "")
        + (SHARED_IMPLS if any(t.has_shared for f in plan.fns for t in [*f.params, f.ret]) else "")
        + module_init
        + dispatch
        + MAIN
    )


# --- build --------------------------------------------------------------------------------------

_MIN_DEPS: dict[str, Any] = {
    "serde": {"version": "1", "features": ["derive"]},
    "serde_json": {"version": "1", "features": ["preserve_order", "float_roundtrip"]},
    "indexmap": {"version": "2", "features": ["serde"]},
}


def harness_dependencies(
    deps_from: str | None, modules: list[chk.CheckModule] | None = None
) -> dict[str, Any]:
    """The dependency table: the project's (or the default crate table) plus what the harness needs."""
    if deps_from:
        deps = chk.read_dependencies(deps_from)
    else:
        deps = (
            {} if os.environ.get(chk.NO_DEFAULT_DEPS_ENV) == "1" else chk.default_dependencies()[0]
        )
        deps = chk.with_required_crates(deps, modules or [])  # python2rust-rt and its features, ...
    for name, spec in _MIN_DEPS.items():
        have = deps.get(name)
        if have is None:
            deps[name] = spec
        elif name == "serde_json":  # key order is observable, floats must round-trip exactly
            base = {"version": have} if isinstance(have, str) else dict(have)
            base["features"] = sorted({*base.get("features", []), *_MIN_DEPS[name]["features"]})
            deps[name] = base
    return deps


@dataclass
class Build:
    exe: str | None = None
    error: str | None = None
    notes: list[str] = field(default_factory=list)


def build_harness(
    modules: list[CheckModule],
    plan: HarnessPlan,
    work: Path,
    *,
    deps_from: str | None = None,
    offline: bool = False,
    timeout: float = 300,
    target_dir: str | None = None,
) -> Build:
    """Write the scratch crate under `work/crate`, `cargo build` it, return the harness binary."""
    cargo = shutil.which("cargo")
    if cargo is None:
        return Build(error="cargo was not found on PATH")
    crate = work / "crate"
    chk.write_scratch_crate(crate, modules, harness_dependencies(deps_from, modules))
    tdir = Path(target_dir) if target_dir else chk._cache_dir()
    tdir.mkdir(parents=True, exist_ok=True)
    build = Build()
    for debug_err in (True, False):
        (crate / "src" / "main.rs").write_text(
            harness_source(plan, debug_err=debug_err), encoding="utf-8"
        )
        for attempt_offline in dict.fromkeys([offline, True]):
            run = chk.run_in_crate(
                crate, "build", offline=attempt_offline, timeout=timeout, target_dir=str(tdir)
            )
            if run.returncode == 0 and run.executables:
                return Build(exe=run.executables[-1], notes=build.notes)
            errors = [
                msg["message"]["message"]
                for msg in run.messages
                if str(msg.get("message", {}).get("level", "")).startswith("error")
            ]
            if errors:
                build.error = "; ".join(errors[:3])
                break
            tail = " ".join(run.stderr.strip().splitlines()[-2:])
            build.error = run.reason or f"cargo build failed: {tail}"
        if not any(f.ret.kind == "result" for f in plan.fns):
            break
    return build


def scratch_env() -> dict[str, str]:
    """The only environment child processes get: no tokens, keys or proxies."""
    env = {"PATH": os.environ.get("PATH", ""), "RUST_BACKTRACE": "0", "PYTHONIOENCODING": "utf-8"}
    if os.name == "nt":
        env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", "")
    return env


def make_workdir() -> Path:
    return Path(tempfile.mkdtemp(prefix="python2rust-equiv-"))
