"""User configuration (TOML): import/library/type maps and review patterns."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_REVIEW_PATTERNS: tuple[str, ...] = (
    r"(?i)\b(auth\w*|token\w*|password\w*|secret\w*|credential\w*)\b",
    r"(?i)\b(insert|update|delete)\b.*\b(into|from|set)\b",
    r"(?i)\b(requests|httpx|urllib|aiohttp)\b",
)

# Name as written in Python source -> template. `{0}`, `{1}` are lowered positional arguments.
DEFAULT_LIBRARY_MAP: dict[str, dict[str, str]] = {
    "math.sqrt": {"rust": "({0} as f64).sqrt()", "returns": "float"},
    "math.floor": {"rust": "({0} as f64).floor() as i64", "returns": "int"},
    "math.ceil": {"rust": "({0} as f64).ceil() as i64", "returns": "int"},
    "math.pi": {"rust": "std::f64::consts::PI", "returns": "float"},
    "math.e": {"rust": "std::f64::consts::E", "returns": "float"},
}


@dataclass(frozen=True)
class Config:
    """Translation settings. Every field has a safe default."""

    import_map: dict[str, str] = field(default_factory=dict)
    library_map: dict[str, dict[str, str]] = field(default_factory=lambda: dict(DEFAULT_LIBRARY_MAP))
    type_map: dict[str, str] = field(default_factory=dict)
    review_patterns: tuple[str, ...] = DEFAULT_REVIEW_PATTERNS
    utoipa: bool = False
    format: bool = True
    vendor_runtime: bool = False


def _library_entry(value: object) -> dict[str, str]:
    if isinstance(value, str):
        return {"rust": value}
    if isinstance(value, dict):
        return {str(k): str(v) for k, v in value.items()}
    raise ValueError(f"library_map entries must be a string or a table, got {value!r}")


def load_config(path: str | None) -> Config:
    """Load a TOML config; `None` gives the defaults. Maps extend the built-in ones."""
    if path is None:
        return Config()
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    library = dict(DEFAULT_LIBRARY_MAP)
    library.update({k: _library_entry(v) for k, v in data.get("library_map", {}).items()})
    patterns = tuple(data.get("review_patterns", DEFAULT_REVIEW_PATTERNS))
    return Config(
        import_map={str(k): str(v) for k, v in data.get("import_map", {}).items()},
        library_map=library,
        type_map={str(k): str(v) for k, v in data.get("type_map", {}).items()},
        review_patterns=patterns,
        utoipa=bool(data.get("utoipa", False)),
        format=bool(data.get("format", True)),
        vendor_runtime=bool(data.get("vendor_runtime", False)),
    )
