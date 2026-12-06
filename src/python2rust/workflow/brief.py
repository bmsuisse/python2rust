"""`python2rust next`: one unit as a self-contained brief, and the PORTING.md that records the decisions."""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Any

from python2rust.workflow import rules as project_rules
from python2rust.workflow.interview import agent_flags

PORTING = "PORTING.md"
CONFIG = "python2rust.toml"

_CRATES = {
    "requests": "reqwest", "httpx": "reqwest", "aiohttp": "reqwest (client) or axum (server)",
    "aiofiles": "tokio::fs", "aiopath": "tokio::fs + std::path::PathBuf",
    "aioredis": "redis (tokio-comp)", "aiosqlite": "sqlx (sqlite)", "asyncpg": "sqlx (postgres)",
    "flask": "axum", "fastapi": "axum", "starlette": "axum", "pydantic": "native Rust structs + serde",
    "pydantic_settings": "envy / figment / std::env",
    "langchain": "rig-core", "langchain_core": "rig-core", "pydantic_ai": "rig-core + serde",
    "rich": "fast-rich / indicatif", "docling": "docling (docling.rs)",
    "numpy": "ndarray", "pandas": "polars", "yaml": "serde_yml", "dateutil": "chrono",
    "pytz": "chrono-tz", "click": "clap", "typer": "clap", "sqlalchemy": "sqlx / sea-orm",
    "sqlmodel": "sqlx (FromRow) + serde", "duckdb": "duckdb", "alembic": "sqlx migrate",
    "psycopg": "sqlx / postgres", "psycopg2": "sqlx / postgres", "redis": "redis", "jwt": "jsonwebtoken",
    "bcrypt": "bcrypt", "tqdm": "indicatif", "tenacity": "backon", "cachetools": "moka",
    "orjson": "serde_json", "lxml": "quick-xml", "attrs": "structs with derives",
}  # fmt: skip
_STD = {
    "json": "serde_json", "re": "regex", "datetime": "chrono", "logging": "tracing",
    "argparse": "clap", "sqlite3": "rusqlite", "random": "rand", "uuid": "uuid",
    "asyncio": "tokio", "subprocess": "std::process", "pathlib": "std::path",
    "collections": "std::collections or indexmap", "hashlib": "sha2 and friends",
    "base64": "base64", "csv": "csv", "decimal": "rust_decimal", "tempfile": "tempfile",
    "threading": "std::thread", "zlib": "flate2", "heapq": "BinaryHeap",
}  # fmt: skip


def _type_notes(a: dict[str, Any]) -> list[str]:
    maps = {"insertion": "IndexMap", "maps-ordered": "IndexMap", "hash": "HashMap"}[a["ordering"]]
    sets = {"insertion": "IndexSet", "maps-ordered": "HashSet", "hash": "HashSet"}[a["ordering"]]
    errors = (
        "one crate-level error enum"
        if a["error_style"] == "crate-enum"
        else "one error type per module"
    )
    return [
        f"`int` -> `i64` ({a['int_overflow']} arithmetic); `float` -> `f64`; `bool` -> `bool`; `bytes` -> `Vec<u8>`",
        "`str` -> `String` (`&str` for borrowed parameters); `list[T]` -> `Vec<T>`; `tuple` -> tuple",
        f"`dict[K, V]` -> `{maps}`; `set[T]` -> `{sets}`; `Optional[T]` -> `Option<T>`",
        "classes and dataclasses -> structs; inheritance -> traits or an enum (decide per unit)",
        f"exceptions -> {errors}",
    ]


def unit_decisions(u: dict[str, Any], a: dict[str, Any]) -> list[dict[str, str]]:
    def d(qid: str, text: str) -> dict[str, str]:
        return {"id": qid, "decision": text}

    out = [
        d("output_tier", f"finish to the `{a['output_tier']}` tier"),
        d("equivalence", f"output equality: {a['equivalence']}"),
        d("int_overflow", f"integer arithmetic: {a['int_overflow']}"),
        d("ordering", f"dict and set ordering: {a['ordering']}"),
        d(
            "lint_profile",
            f"BeautifulRust lint & review profile: {a.get('lint_profile', 'application')}",
        ),
    ]
    if u["async_functions"]:
        out.append(d("async_http", f"async and HTTP stack: {a['async_http']}"))
    if u["try_blocks"] or u["exception_classes"]:
        out.append(d("error_style", f"errors: {a['error_style']}"))
    if u["risk"]["areas"]:
        out.append(d("review_areas", "a human reviews: " + ", ".join(u["risk"]["areas"])))
    return out


def mapping_notes(u: dict[str, Any], a: dict[str, Any]) -> dict[str, Any]:
    crates = [{"python": m, "rust": _CRATES[m]} for m in u["third_party"] if m in _CRATES]
    crates += [{"python": m, "rust": _STD[m]} for m in u["stdlib"] if m in _STD]
    unmapped = [m for m in u["third_party"] if m not in _CRATES]
    return {
        "types": _type_notes(a),
        "crates": sorted(crates, key=lambda c: c["python"]),
        "unmapped_imports": unmapped,
        "exception_classes": u["exception_classes"],
    }


def open_questions(u: dict[str, Any], a: dict[str, Any]) -> list[str]:
    qs = [
        f"Third-party import `{m}` has no suggested crate: which crate replaces it?"
        for m in mapping_notes(u, a)["unmapped_imports"]
    ]
    if u["exception_classes"]:
        qs.append(
            "Exception classes "
            + ", ".join(u["exception_classes"])
            + ": confirm the variant names and fields."
        )
    if u["depends_on_python"]:
        qs.append(
            "Imports Python that stays Python ("
            + ", ".join(u["depends_on_python"])
            + "): port that API or bridge it?"
        )
    if u["risk"]["dynamic"]:
        qs.append(
            "Dynamic features ("
            + ", ".join(u["risk"]["dynamic"])
            + ") have no static Rust form: redesign or leave a TODO?"
        )
    if not u["tests"]:
        qs.append("No tests reference this unit: which cases define correct behaviour?")
    if u["risk"]["cycle"]:
        qs.append("Import cycle: which module owns the shared types?")
    return qs


def needs_equiv(a: dict[str, Any]) -> bool:
    """The tier includes the equivalence rung and the user allowed running their Python."""
    return a["output_tier"] != "draft" and a["run_python"] == "yes"


def done_command(unit_id: str, answers: dict[str, Any]) -> str:
    """The exact `done` call for a unit; it carries `--run-python` when the tier needs equivalence
    and the human allowed it (the flag, given at run time, is what lets Python run)."""
    flag = ["--run-python"] if needs_equiv(answers) else []
    return sh("python2rust", "done", unit_id, "--project", ".", *flag, "--json")


def sh(*argv: str) -> str:
    """One shell-safe command line: every word goes through shlex.quote."""
    return shlex.join(argv)


def commands(u: dict[str, Any], a: dict[str, Any], root: Path) -> list[dict[str, str]]:
    # every command works on the whole planned project and narrows to this unit with --unit: the
    # unit's imports of other units resolve, the crate lists every module, the tests that import the
    # unit run (a unit translated alone would flatten its paths and orphan the units done before it)
    unit = [f"--unit={u['id']}"] if u["id"].startswith("-") else ["--unit", u["id"]]
    crate = f"rust/{a['crate_name']}"
    cfg = ["--project", ".", "--config", CONFIG]
    flags = agent_flags(a)
    if flags and a["budget_tokens"]:
        flags += ["--budget-tokens", str(a["budget_tokens"])]
    if flags and a["budget_seconds"]:
        flags += ["--budget-seconds", str(a["budget_seconds"])]
    equiv = needs_equiv(a)
    level = (
        "equiv"
        if equiv
        else {"draft": "check", "verified": "check", "production": "test"}[a["output_tier"]]
    )
    vflags: list[str] = []
    if equiv:
        compare = "strict" if a["equivalence"] == "strict" else "functional"
        vflags = ["--run-python", "--compare", compare]
        vflags += flags if a["equivalence"] == "functional-judge" else []
    deps = ["--deps-from", f"{crate}/Cargo.toml"] if (root / crate / "Cargo.toml").is_file() else []
    # equivalence runs the user's Python: `--run-python` only with their consent; with run_python=no
    # the fix is accepted at check+tests and records that equivalence was not compared (--no-equiv)
    patch_flag = ["--run-python"] if a["run_python"] == "yes" else ["--no-equiv"]
    return [
        {"step": "port", "purpose": "translate the project, compile and repair this unit into the crate"
         + ("" if flags else " (no backend: a dry run that lists the repair tasks for you)"),
         "command": sh("python2rust", "port", *unit, "-o", crate, *cfg, *flags, "--json")},
        {"step": "todos", "purpose": "the work list; needs_review ones are for a human",
         "command": sh("python2rust", "todos", *unit, *cfg, "--json")},
        {"step": "apply", "purpose": "store the fix for one todo (never edit generated Rust); also promotes a fix `port` stored unverified: its id is fn-..., --patch .python2rust/patches/ID.rs",
         "command": sh("python2rust", "apply", "TODO_ID", "--patch", "FILE", *unit, *cfg, *deps, *patch_flag, "--json")},
        {"step": "verify", "purpose": f"run the ladder up to `{level}`",
         "command": sh("python2rust", "verify", *unit, "--level", level, *cfg, *deps, *vflags, "--json")},
        {"step": "review", "purpose": "run BeautifulRust + FastAPI/Axum static idiom review on the crate",
         "command": sh("python2rust", "review", crate, "--profile", a.get("lint_profile", "application"), "--json")},
        {"step": "done", "purpose": "record the unit as done if the required rungs pass",
         "command": done_command(u["id"], a)},
    ]  # fmt: skip


def acceptance(u: dict[str, Any], a: dict[str, Any]) -> list[str]:
    tier, out = a["output_tier"], ["every function has Rust output and no `todo!()` is left"]
    out.append(
        "`cargo check` passes for the unit's files (compiled together with the units it depends on)"
    )
    if tier == "production":
        out += [
            "`cargo clippy` reports no warnings",
            "`cargo test` passes and at least one Rust test exists"
            if u["tests"]
            else "`cargo test` passes",
        ]
    if tier != "draft":
        if a["run_python"] == "yes":
            how = {"strict": "byte for byte", "functional": "functionally (canonical JSON, [equivalence] rules)",
                   "functional-judge": "functionally; leftovers judged by the model and queued for review"}[a["equivalence"]]  # fmt: skip
            out.append(
                f"the equivalence rung passes: Rust and Python outputs match {how}; it only runs "
                "when `done` gets --run-python (otherwise the unit is recorded as compiled/tested, "
                "never verified)"
            )
        else:
            out.append("equivalence is NOT run (run_python=no): `done` records it as not verified")
    if u["tests"]:
        out.append(
            "port " + ", ".join(u["tests"]) + " together with the code; never weaken an assertion"
        )
    if u["coverage"]["needs_review_todos"] or u["risk"]["areas"]:
        out.append(
            "needs_review work is handed to a human; they confirm with `python2rust done UNIT --reviewed`"
        )
    if "fastapi" in u.get("third_party", []):
        out.append(
            "FastAPI routes: verify auth/caller extractors run BEFORE Query/Json extractors (401/403 before 422), keep one `routes!()` per distinct path, and check `python2rust contract` + `python2rust layers`"
        )
    return out


def build(u: dict[str, Any], a: dict[str, Any], root: Path, remaining: int) -> dict[str, Any]:
    loaded_rules = project_rules.load_rules(root, config_path=root / CONFIG)
    brief: dict[str, Any] = {
        "unit": {
            k: u[k]
            for k in (
                "id",
                "order",
                "modules",
                "files",
                "depends_on",
                "depends_on_python",
                "tests",
                "difficulty",
                "risk",
                "size",
                "coverage",
            )
        },
        "remaining": remaining,
        "decisions": unit_decisions(u, a),
        "mapping_notes": mapping_notes(u, a),
        "open_questions": open_questions(u, a),
        "commands": commands(u, a, root),
        "acceptance": acceptance(u, a),
        "porting_md": PORTING,
    }
    if loaded_rules:
        brief["project_rules"] = [r.as_dict() for r in loaded_rules]
    brief["markdown"] = markdown(u, brief)
    return brief


def _unit_section(u: dict[str, Any], b: dict[str, Any]) -> list[str]:
    n = b["mapping_notes"]
    lines = [f"## Unit: {u['id']}", ""]
    lines += [f"- files: {', '.join(f'`{f}`' for f in u['files'])}"]
    lines += [f"- depends on: {', '.join(u['depends_on']) or 'nothing (a leaf)'}"]
    lines += [f"- tests found: {', '.join(u['tests']) or 'none'}"]
    d = u["difficulty"]
    lines += [
        f"- difficulty: {d['level']} ({d['score']}): {'; '.join(d['reasons']) or 'small and plain'}",
        "",
    ]
    lines += ["### Decisions", *(f"- {x['decision']} (`{x['id']}`)" for x in b["decisions"]), ""]
    lines += ["### Mapping notes"]
    lines += [f"- `{c['python']}` -> {c['rust']}" for c in n["crates"]] or [
        "- no library imports to map"
    ]
    lines += [
        "",
        "### Open questions",
        *([f"- {q}" for q in b["open_questions"]] or ["- none"]),
        "",
    ]
    if b.get("project_rules"):
        lines += [
            "### Project rules",
            *(f"- [{r['id']}] ({r['scope']}) {r['text']}" for r in b["project_rules"]),
            "",
        ]
    return lines


def longest_backticks(text: str) -> int:
    return max((len(m) for m in re.findall(r"`+", text)), default=0)


def markdown(u: dict[str, Any], b: dict[str, Any]) -> str:
    lines = [f"# Next unit: {u['id']} ({b['remaining']} unit(s) left including this one)", ""]
    lines += _unit_section(u, b)[2:]
    lines += ["### Commands (run from the project root)", ""]
    for i, c in enumerate(b["commands"], 1):
        fence = "`" * max(3, longest_backticks(c["command"]) + 1)
        lines += [f"{i}. {c['purpose']}:", "", f"{fence}sh", c["command"], fence, ""]
    lines += ["", "### Acceptance", *(f"- {x}" for x in b["acceptance"]), ""]
    return "\n".join(lines)


# --- PORTING.md ---------------------------------------------------------------------------------


def _block(key: str, body: str) -> str:
    return f"<!-- python2rust:begin {key} -->\n{body.rstrip()}\n<!-- python2rust:end {key} -->"


def refresh_porting(root: Path, plan: dict[str, Any], a: dict[str, Any]) -> Path:
    """Create or refresh PORTING.md: generated blocks are replaced, anything else is kept."""
    path = root / PORTING
    text = path.read_text(encoding="utf-8") if path.is_file() else "# PORTING\n\n"
    blocks = {"global": "## Decisions for the whole port\n\n"
              + "\n".join(f"- {line}" for line in _global_lines(a)) + "\n\n### Type mapping\n\n"
              + "\n".join(f"- {t}" for t in _type_notes(a))}  # fmt: skip
    for u in plan["units"]:
        blocks[f"unit {u['id']}"] = "\n".join(_unit_section(u, build(u, a, root, 0)))
    for key, body in blocks.items():
        block = _block(key, body)
        pat = re.compile(
            rf"<!-- python2rust:begin {re.escape(key)} -->.*?<!-- python2rust:end {re.escape(key)} -->",
            re.S,
        )
        text = (
            pat.sub(lambda _m, b=block: b, text)
            if pat.search(text)
            else text.rstrip() + "\n\n" + block + "\n"
        )
    path.write_text(text, encoding="utf-8")
    return path


def _global_lines(a: dict[str, Any]) -> list[str]:
    return [
        f"goal: {a['goal']}; scope: {', '.join(a['scope'])}; stays Python: {', '.join(a['keep_python']) or 'nothing'}",
        f"equivalence: {a['equivalence']}; oracles: {', '.join(a['oracles']) or 'none'}; run Python: {a['run_python']}",
        f"model backend: {a['backend']} (nothing is sent unless this is not `none`)",
        f"crate: rust/{a['crate_name']} ({a['crate_layout']}); async/HTTP: {a['async_http']}",
        f"human review areas: {', '.join(a['review_areas']) or 'none'}; commits: {a['commit_policy']}; tier: {a['output_tier']}",
    ]
