"""Which crates and python2rust-rt features the generated code needs (for the generated Cargo.toml)."""

from __future__ import annotations

import re
from typing import TypedDict


class CrateSpec(TypedDict):
    version: str
    features: list[str]


# Needle in the generated text -> (crate, version, features). python2rust-rt is added separately.
NEEDLES: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    (r"\bSerialize\b|\bDeserialize\b|#\[serde|serde::", "serde", "1", ("derive",)),
    (r"serde_json::", "serde_json", "1", ("preserve_order",)),  # dict order as in Python
    (r"\bIndex(?:Map|Set)\b", "indexmap", "2", ("serde",)),
    (r"\bToSchema\b|\bIntoParams\b|utoipa::", "utoipa", "5", ("uuid", "chrono", "indexmap")),
    (r"\bchrono::", "chrono", "0.4", ("serde",)),
    (r"\buuid::", "uuid", "1", ("serde", "v4")),
    (r"\btokio::", "tokio", "1", ("rt", "time")),
    (r"\btracing::", "tracing", "0.1", ()),
)
RT_VERSION = "0.6"


def required_crates(text: str, features: set[str]) -> dict[str, CrateSpec]:
    """Crates (with versions and features) the generated `text` uses, python2rust-rt included."""
    out: dict[str, CrateSpec] = {}
    for pattern, crate, version, feats in NEEDLES:
        if re.search(pattern, text):
            out[crate] = {"version": version, "features": list(feats)}
    if re.search(r"\brt::|python2rust_rt", text):
        out["python2rust-rt"] = {"version": RT_VERSION, "features": sorted(features)}
    return dict(sorted(out.items()))


def render_dependencies(crates: dict[str, CrateSpec], rt_path: str | None = None) -> str:
    """A `[dependencies]` TOML block; `rt_path` points python2rust-rt at a local checkout."""
    lines = ["[dependencies]"]
    for name, spec in crates.items():
        parts = (
            [f'version = "{spec["version"]}"'] if not (name == "python2rust-rt" and rt_path) else []
        )
        if name == "python2rust-rt" and rt_path:
            parts.append(f'path = "{rt_path}"')
        if spec["features"]:
            parts.append("features = [" + ", ".join(f'"{f}"' for f in spec["features"]) + "]")
        lines.append(f"{name} = {{ {', '.join(parts)} }}")
    return "\n".join(lines) + "\n"
