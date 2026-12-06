"""User configuration (TOML): import/library/type maps and review patterns."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_REVIEW_PATTERNS: tuple[str, ...] = (
    r"(?i)(auth|token|password|secret|credential)",
    r"(?i)\b(insert|update|delete)\b.*\b(into|from|set)\b",
    r"(?i)\b(requests|httpx|urllib|aiohttp)\b",
)

# Name as written in Python source -> template. `{0}`, `{1}` are lowered positional arguments.
DEFAULT_LIBRARY_MAP: dict[str, dict[str, str]] = {
    "json.loads": {
        "rust": "rt::json_loads({0}.as_str())",
        "returns": "value",
        "raises": "JSONDecodeError",
    },
    "json.dumps": {"rust": "rt::json_dumps(&{0})", "returns": "str", "coerce": "value"},
    "uuid.uuid4": {"rust": "uuid::Uuid::new_v4()", "returns": "type:uuid::Uuid"},
    "time.time": {
        "rust": "std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_secs_f64()",
        "returns": "float",
    },
    "time.monotonic": {"rust": "rt::monotonic()", "returns": "float"},
    "time.perf_counter": {"rust": "rt::monotonic()", "returns": "float"},
    "time.sleep": {
        "rust": "std::thread::sleep(std::time::Duration::from_secs_f64({0} as f64))",
        "returns": "unit",
    },
    "html.escape": {"rust": "rt::html_escape({0}.as_str())", "returns": "str", "params": "s"},
    "urllib.parse.quote": {
        "rust": "rt::url_quote({0}.as_str(), {1}.as_str())",
        "returns": "str",
        "params": "string, safe='/'",
    },
    "urllib.parse.quote_plus": {
        "rust": "rt::url_quote_plus({0}.as_str(), {1}.as_str())",
        "returns": "str",
        "params": "string, safe=''",
    },
    "urllib.parse.unquote": {
        "rust": "rt::url_unquote({0}.as_str())",
        "returns": "str",
        "params": "string",
    },
    "urllib.parse.urlencode": {
        "rust": "rt::urlencode({0}.iter())",
        "returns": "str",
        "params": "query",
    },
    "math.isfinite": {"rust": "({0} as f64).is_finite()", "returns": "bool"},
    "math.isnan": {"rust": "({0} as f64).is_nan()", "returns": "bool"},
    "math.isinf": {"rust": "({0} as f64).is_infinite()", "returns": "bool"},
    "re.compile": {
        "rust": "rt::re::Pattern::new({0}.as_str(), {1})",
        "returns": "type:rt::re::Pattern",
        "params": "pattern, flags=0",
        "feature": "regex",
    },
    "re.IGNORECASE": {"rust": "2", "returns": "int"},
    "re.I": {"rust": "2", "returns": "int"},
    "re.MULTILINE": {"rust": "8", "returns": "int"},
    "re.M": {"rust": "8", "returns": "int"},
    "re.DOTALL": {"rust": "16", "returns": "int"},
    "re.S": {"rust": "16", "returns": "int"},
    "re.VERBOSE": {"rust": "64", "returns": "int"},
    "re.X": {"rust": "64", "returns": "int"},
    "re.search": {
        "rust": "rt::re::search({0}.as_str(), {1}.as_str())",
        "returns": "option:type:rt::re::Match",
        "raises": "error",
        "feature": "regex",
    },
    "re.match": {
        "rust": "rt::re::match_({0}.as_str(), {1}.as_str())",
        "returns": "option:type:rt::re::Match",
        "raises": "error",
        "feature": "regex",
    },
    "re.fullmatch": {
        "rust": "rt::re::fullmatch({0}.as_str(), {1}.as_str())",
        "returns": "option:type:rt::re::Match",
        "raises": "error",
        "feature": "regex",
    },
    "re.sub": {
        "rust": "rt::re::sub({0}.as_str(), {1}.as_str(), {2}.as_str())",
        "returns": "str",
        "raises": "error",
        "feature": "regex",
    },
    "re.findall": {
        "rust": "rt::re::findall({0}.as_str(), {1}.as_str())",
        "returns": "vec:str",
        "raises": "error",
        "feature": "regex",
    },
    "re.split": {
        "rust": "rt::re::split({0}.as_str(), {1}.as_str())",
        "returns": "vec:str",
        "raises": "error",
        "feature": "regex",
    },
    "hashlib.sha256": {
        "rust": "rt::sha256({0}.as_slice())",
        "returns": "type:rt::Digest",
        "feature": "hash",
    },
    "hashlib.md5": {
        "rust": "rt::md5({0}.as_slice())",
        "returns": "type:rt::Digest",
        "feature": "hash",
    },
    "hmac.compare_digest": {
        "rust": "rt::compare_digest(&{0}, &{1})",
        "returns": "bool",
    },
    "secrets.compare_digest": {
        "rust": "rt::compare_digest(&{0}, &{1})",
        "returns": "bool",
    },
    "base64.b64encode": {
        "rust": "rt::b64::encode({0}.as_slice())",
        "returns": "bytes",
        "coerce": "bytes",
        "feature": "base64",
    },
    "base64.urlsafe_b64encode": {
        "rust": "rt::b64::urlsafe_encode({0}.as_slice())",
        "returns": "bytes",
        "coerce": "bytes",
        "feature": "base64",
    },
    "base64.b64decode": {
        "rust": "rt::b64::decode({0}.as_slice())",
        "returns": "bytes",
        "coerce": "bytes",
        "raises": "ValueError",
        "feature": "base64",
    },
    "base64.urlsafe_b64decode": {
        "rust": "rt::b64::urlsafe_decode({0}.as_slice())",
        "returns": "bytes",
        "coerce": "bytes",
        "raises": "ValueError",
        "feature": "base64",
    },
    "asyncio.sleep": {
        "rust": "tokio::time::sleep(std::time::Duration::from_secs_f64({0} as f64))",
        "returns": "future",
    },
    "math.sqrt": {"rust": "({0} as f64).sqrt()", "returns": "float"},
    "math.floor": {"rust": "rt::float_to_int(({0} as f64).floor())", "returns": "int"},
    "math.ceil": {"rust": "rt::float_to_int(({0} as f64).ceil())", "returns": "int"},
    "math.trunc": {"rust": "rt::float_to_int(({0} as f64).trunc())", "returns": "int"},
    "math.pi": {"rust": "std::f64::consts::PI", "returns": "float"},
    "math.e": {"rust": "std::f64::consts::E", "returns": "float"},
}


# Rust types for common stdlib types (needs the chrono and uuid crates; Decimal stays a string, as in JSON).
DEFAULT_TYPE_MAP: dict[str, str] = {
    "datetime": "chrono::DateTime<chrono::Utc>",
    "date": "chrono::NaiveDate",
    "UUID": "uuid::Uuid",
    "Decimal": "String",
    "SecretStr": "String",
}


@dataclass(frozen=True)
class Config:
    """Translation settings. Every field has a safe default.

    Build one programmatically (`Config(format=False, int_overflow="wrapping")`) or load a TOML
    file with `load_config(path)`. `format` is the one switch for rustfmt: when false the Rust text
    is returned as emitted (`PY2RS031` is only reported when formatting was requested and failed).
    """

    import_map: dict[str, str] = field(default_factory=dict)
    library_map: dict[str, dict[str, str]] = field(
        default_factory=lambda: dict(DEFAULT_LIBRARY_MAP)
    )
    type_map: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_TYPE_MAP))
    review_patterns: tuple[str, ...] = DEFAULT_REVIEW_PATTERNS
    profile: str | None = None  # "fastapi" turns schema generation on by default
    schema: str | None = None  # "utoipa" | "none"; None = by profile
    query_models: tuple[
        str, ...
    ] = ()  # models used as query parameters: IntoParams instead of ToSchema
    format: bool = True
    vendor_runtime: bool = False
    tests: bool = True  # lower pytest/unittest tests and doctests to #[test] functions
    exception_map: dict[str, str] = field(
        default_factory=dict
    )  # exception class -> Rust ExcKind path
    omit_none: bool = False  # skip None fields when serialising (Pydantic itself writes null)
    shared: str = (
        "rc"  # rc | arc | off: Python objects are Shared<T> handles (rc/arc) or plain values
    )
    devirtualize: bool = True  # plain owned values for locals that are provably not aliased
    assume_module_init: bool = False  # import-time code is run by py2rs_main(): items stay clean
    builtin_errors: str = "reachable"  # reachable | always: which built-in errors are Results
    i64_models: bool = False  # accept that model ints are limited to i64 (otherwise: not clean)
    # external model base classes: dotted name -> its model_config keys (e.g. {"extra": "forbid"})
    model_bases: dict[str, dict] = field(default_factory=dict)
    set_type: str = "indexset"  # "indexset" | "btreeset" | "hashset" (Python sets are unordered)
    int_overflow: str = (
        "checked"  # "checked" (panic on overflow) | "wrapping" | "native" (plain Rust operators)
    )
    max_source_bytes: int = 4_000_000
    max_depth: int = 250  # AST nesting depth per top-level statement

    @property
    def schema_enabled(self) -> bool:
        return (self.schema or ("utoipa" if self.profile == "fastapi" else "none")) == "utoipa"


def _library_entry(value: object) -> dict[str, str]:
    if isinstance(value, str):
        return {"rust": value}
    if isinstance(value, dict):
        return {str(k): str(v) for k, v in value.items()}
    raise ValueError(f"library_map entries must be a string or a table, got {value!r}")


def load_config(path: str | None) -> Config:
    """Load a TOML config; `None` gives the defaults. Maps extend the built-in ones.

    The file is shared with the CLI. The core reads the top-level keys listed in `Config` (profile,
    schema, import_map, library_map, type_map, exception_map, model_bases, review_patterns, ...)
    and the same keys inside an optional `[core]` table. Every other table (`[agent]`, `[judge]`,
    the equivalence profile, `[patch_gate]`, ...) belongs to the CLI and is ignored here.
    """
    if path is None:
        return Config()
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    data = {**data, **data.get("core", {})}  # keys of an explicit [core] table win
    library = dict(DEFAULT_LIBRARY_MAP)
    library.update({k: _library_entry(v) for k, v in data.get("library_map", {}).items()})
    patterns = tuple(data.get("review_patterns", DEFAULT_REVIEW_PATTERNS))
    return Config(
        import_map={str(k): str(v) for k, v in data.get("import_map", {}).items()},
        library_map=library,
        type_map={
            **DEFAULT_TYPE_MAP,
            **{str(k): str(v) for k, v in data.get("type_map", {}).items()},
        },
        review_patterns=patterns,
        profile=data.get("profile"),
        schema=data.get("schema"),
        query_models=tuple(data.get("query_models", ())),
        format=bool(data.get("format", True)),
        vendor_runtime=bool(data.get("vendor_runtime", False)),
        tests=bool(data.get("tests", True)),
        exception_map={str(k): str(v) for k, v in data.get("exception_map", {}).items()},
        omit_none=bool(data.get("omit_none", False)),
        shared=str(data.get("shared", "rc")),
        devirtualize=bool(data.get("devirtualize", True)),
        assume_module_init=bool(data.get("assume_module_init", False)),
        builtin_errors=str(data.get("builtin_errors", "reachable")),
        i64_models=bool(data.get("i64_models", False)),
        model_bases={str(k): dict(v) for k, v in data.get("model_bases", {}).items()},
        set_type=str(data.get("set_type", "indexset")),
        int_overflow=str(data.get("int_overflow", "checked")),
        max_source_bytes=int(data.get("max_source_bytes", 4_000_000)),
        max_depth=int(data.get("max_depth", 250)),
    )
