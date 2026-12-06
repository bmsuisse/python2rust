"""Whole-app black-box HTTP & CLI record/replay with bytewise vs technical parity.

Two parity modes cover real-world porting without burning LLM tokens on formatting noise:
- `bytewise`: exact status/exit code, exact bytes, exact JSON key order and float rendering.
- `technical`: status/exit code + canonical JSON/text with 2x-run auto-detected wildcards
  (timestamps, UUIDs, request IDs), optional float tolerance, FastAPI 422 shape equivalence,
  and optional side-effect comparison (DB snapshot or outbound call log).

Record runs every case twice by default (`runs=2`) against the reference implementation so
nondeterministic JSON paths and output lines are detected automatically and marked volatile.
Replay supports `--case <name>` for fast single-case agent loops, emits compact path-level
diffs (never dumping whole bodies into LLM context), and renders a deterministic
`replay-report.md` (zero timings or temp paths) suitable for CI diffing.
"""

from __future__ import annotations

import contextlib
import json
import math
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from python2rust.errors import UsageError

PARITY_MODES = ("bytewise", "technical")
KINDS = ("http", "cli")

# Built-in normalizer regexes applied in `technical` mode (and opt-in via `--normalize`).
BUILTIN_NORMALIZERS: dict[str, tuple[re.Pattern[str], str]] = {
    "timestamps": (
        re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"),
        "<TS>",
    ),
    "uuids": (
        re.compile(
            r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
        ),
        "<UUID>",
    ),
    "whitespace": (re.compile(r"[ \t]+\r?\n"), "\n"),
}

DEFAULT_TECHNICAL_NORMALIZERS = ("timestamps", "uuids")
# Transport headers that legitimately vary between Python (uvicorn) and Rust (axum) servers.
VOLATILE_HTTP_HEADERS = frozenset(
    {"date", "server", "content-length", "connection", "keep-alive", "transfer-encoding"}
)
_MAX_SNIPPET = 120


@dataclass(frozen=True)
class ParityConfig:
    mode: str = "technical"  # "bytewise" | "technical"
    normalizers: tuple[str, ...] = ()
    custom_regex: tuple[tuple[str, str], ...] = ()  # (pattern, replacement)
    float_tolerance: float | None = None
    ignore_headers: frozenset[str] = VOLATILE_HTTP_HEADERS
    pinned_headers: frozenset[str] = frozenset()
    max_diffs: int = 5


def parse_normalizers(
    specs: Sequence[str], *, mode: str = "technical"
) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]]:
    """Split `--normalize` flags into built-in names and custom `name=regex` replacements."""
    builtins: list[str] = list(DEFAULT_TECHNICAL_NORMALIZERS) if mode == "technical" else []
    custom: list[tuple[str, str]] = []
    for raw in specs:
        item = raw.strip()
        if not item:
            continue
        if "=" in item:
            label, pattern = item.split("=", 1)
            label = label.strip() or "NORM"
            try:
                re.compile(pattern)
            except re.error as exc:
                raise UsageError(f"invalid --normalize regex {item!r}: {exc}") from exc
            custom.append((pattern, f"<{label.upper()}>"))
        elif item in BUILTIN_NORMALIZERS or item == "key-order":
            if item not in builtins:
                builtins.append(item)
        else:
            allowed = ", ".join((*BUILTIN_NORMALIZERS, "key-order", "name=regex"))
            raise UsageError(f"unknown --normalize {item!r}; allowed: {allowed}")
    return tuple(builtins), tuple(custom)


def _trunc(val: Any, limit: int = _MAX_SNIPPET) -> str:
    text = val if isinstance(val, str) else json.dumps(val, sort_keys=True, ensure_ascii=False)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _apply_text_normalizers(text: str, cfg: ParityConfig) -> str:
    out = text
    for name in cfg.normalizers:
        entry = BUILTIN_NORMALIZERS.get(name)
        if entry is not None:
            pattern, repl = entry
            out = pattern.sub(repl, out)
    for pattern, repl in cfg.custom_regex:
        out = re.sub(pattern, repl, out)
    return out


def _try_parse_json(raw: str) -> tuple[bool, Any]:
    stripped = raw.strip()
    if not stripped or stripped[0] not in '{["-0123456789tfn':
        return False, None
    try:
        return True, json.loads(stripped)
    except ValueError:
        return False, None


# --- 2x run nondeterminism detection ------------------------------------------------------------


def detect_volatile_json_paths(first: Any, second: Any, prefix: str = "$") -> list[str]:
    """Return sorted JSON paths whose leaf values differed across two reference runs."""
    if type(first) is not type(second):
        return [prefix]
    if isinstance(first, dict):
        paths: list[str] = []
        keys = sorted(set(first) | set(second))
        for k in keys:
            sub = f"{prefix}.{k}"
            if k not in first or k not in second:
                paths.append(sub)
            else:
                paths.extend(detect_volatile_json_paths(first[k], second[k], sub))
        return paths
    if isinstance(first, list):
        if len(first) != len(second):
            return [prefix]
        paths = []
        for idx, (a, b) in enumerate(zip(first, second, strict=True)):
            paths.extend(detect_volatile_json_paths(a, b, f"{prefix}[{idx}]"))
        return paths
    if first != second:
        return [prefix]
    return []


def detect_volatile_lines(first: str, second: str) -> list[int]:
    """Return 1-based line numbers whose text differed between two reference runs."""
    a_lines = first.splitlines()
    b_lines = second.splitlines()
    n = max(len(a_lines), len(b_lines))
    out: list[int] = []
    for i in range(n):
        la = a_lines[i] if i < len(a_lines) else None
        lb = b_lines[i] if i < len(b_lines) else None
        if la != lb:
            out.append(i + 1)
    return out


# --- compact parity comparison ------------------------------------------------------------------


def _is_fastapi_422_shape(val: Any) -> bool:
    if not isinstance(val, dict) or not isinstance(val.get("detail"), list):
        return False
    return all(isinstance(item, dict) and "loc" in item for item in val["detail"])


def _compare_fastapi_422(expected: dict[str, Any], actual: dict[str, Any]) -> list[dict[str, Any]]:
    """In technical mode, 422 validation errors match when every reported `loc` matches."""
    exp_locs = sorted(json.dumps(item.get("loc"), sort_keys=True) for item in expected["detail"])
    act_locs = sorted(json.dumps(item.get("loc"), sort_keys=True) for item in actual["detail"])
    if exp_locs == act_locs:
        return []
    return [
        {
            "path": "$.detail[*].loc",
            "kind": "validation_loc",
            "expected": _trunc(exp_locs),
            "actual": _trunc(act_locs),
        }
    ]


def _compare_json(
    expected: Any,
    actual: Any,
    *,
    cfg: ParityConfig,
    volatile_paths: frozenset[str],
    prefix: str,
    diffs: list[dict[str, Any]],
) -> None:
    if len(diffs) >= cfg.max_diffs:
        return
    if cfg.mode == "technical" and prefix in volatile_paths:
        return
    # Booleans are a subclass of int in Python; distinguish them explicitly.
    if isinstance(expected, bool) or isinstance(actual, bool):
        if type(expected) is not type(actual) or expected != actual:
            diffs.append(
                {
                    "path": prefix,
                    "kind": "value",
                    "expected": _trunc(expected),
                    "actual": _trunc(actual),
                }
            )
        return
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        if cfg.mode == "bytewise":
            if type(expected) is not type(actual) or expected != actual:
                diffs.append(
                    {
                        "path": prefix,
                        "kind": "number",
                        "expected": _trunc(expected),
                        "actual": _trunc(actual),
                    }
                )
            return
        tol = cfg.float_tolerance
        if tol is not None:
            if not math.isclose(float(expected), float(actual), rel_tol=tol, abs_tol=tol):
                diffs.append(
                    {
                        "path": prefix,
                        "kind": "float_tolerance",
                        "expected": _trunc(expected),
                        "actual": _trunc(actual),
                    }
                )
            return
        if expected != actual:
            diffs.append(
                {
                    "path": prefix,
                    "kind": "number",
                    "expected": _trunc(expected),
                    "actual": _trunc(actual),
                }
            )
        return
    if isinstance(expected, str) and isinstance(actual, str):
        e_str = expected if cfg.mode == "bytewise" else _apply_text_normalizers(expected, cfg)
        a_str = actual if cfg.mode == "bytewise" else _apply_text_normalizers(actual, cfg)
        if e_str != a_str:
            diffs.append(
                {
                    "path": prefix,
                    "kind": "string",
                    "expected": _trunc(e_str),
                    "actual": _trunc(a_str),
                }
            )
        return
    if isinstance(expected, dict) and isinstance(actual, dict):
        if cfg.mode == "bytewise" and list(expected.keys()) != list(actual.keys()):
            diffs.append(
                {
                    "path": prefix,
                    "kind": "key_order",
                    "expected": _trunc(list(expected.keys())),
                    "actual": _trunc(list(actual.keys())),
                }
            )
            return
        for key in sorted(set(expected) | set(actual)):
            if len(diffs) >= cfg.max_diffs:
                return
            sub = f"{prefix}.{key}"
            if cfg.mode == "technical" and sub in volatile_paths:
                continue
            if key not in expected:
                diffs.append(
                    {
                        "path": sub,
                        "kind": "extra_key",
                        "expected": None,
                        "actual": _trunc(actual[key]),
                    }
                )
            elif key not in actual:
                diffs.append(
                    {
                        "path": sub,
                        "kind": "missing_key",
                        "expected": _trunc(expected[key]),
                        "actual": None,
                    }
                )
            else:
                _compare_json(
                    expected[key],
                    actual[key],
                    cfg=cfg,
                    volatile_paths=volatile_paths,
                    prefix=sub,
                    diffs=diffs,
                )
        return
    if isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            diffs.append(
                {
                    "path": prefix,
                    "kind": "length",
                    "expected": str(len(expected)),
                    "actual": str(len(actual)),
                }
            )
            return
        for idx, (e_item, a_item) in enumerate(zip(expected, actual, strict=True)):
            if len(diffs) >= cfg.max_diffs:
                return
            _compare_json(
                e_item,
                a_item,
                cfg=cfg,
                volatile_paths=volatile_paths,
                prefix=f"{prefix}[{idx}]",
                diffs=diffs,
            )
        return
    if expected != actual:
        diffs.append(
            {
                "path": prefix,
                "kind": "type" if type(expected) is not type(actual) else "value",
                "expected": _trunc(expected),
                "actual": _trunc(actual),
            }
        )


def _compare_text(
    expected: str,
    actual: str,
    *,
    field_name: str,
    cfg: ParityConfig,
    volatile_lines: frozenset[int],
    diffs: list[dict[str, Any]],
) -> None:
    if len(diffs) >= cfg.max_diffs:
        return
    if cfg.mode == "bytewise":
        if expected != actual:
            diffs.append(
                {
                    "path": field_name,
                    "kind": "bytes",
                    "expected": _trunc(expected),
                    "actual": _trunc(actual),
                }
            )
        return
    e_lines = _apply_text_normalizers(expected, cfg).splitlines()
    a_lines = _apply_text_normalizers(actual, cfg).splitlines()
    n = max(len(e_lines), len(a_lines))
    for i in range(n):
        if len(diffs) >= cfg.max_diffs:
            return
        line_no = i + 1
        if line_no in volatile_lines:
            continue
        el = e_lines[i] if i < len(e_lines) else None
        al = a_lines[i] if i < len(a_lines) else None
        if el != al:
            diffs.append(
                {
                    "path": f"{field_name}:L{line_no}",
                    "kind": "line",
                    "expected": _trunc(el) if el is not None else "<EOF>",
                    "actual": _trunc(al) if al is not None else "<EOF>",
                }
            )


def compare_http_response(
    expected: Mapping[str, Any],
    actual: Mapping[str, Any],
    *,
    cfg: ParityConfig,
    volatile_paths: Sequence[str] = (),
    volatile_lines: Sequence[int] = (),
) -> list[dict[str, Any]]:
    """Compare one recorded HTTP response against an actual replay response."""
    diffs: list[dict[str, Any]] = []
    if expected.get("status") != actual.get("status"):
        diffs.append(
            {
                "path": "$.status",
                "kind": "status",
                "expected": str(expected.get("status")),
                "actual": str(actual.get("status")),
            }
        )
    exp_headers = {k.lower(): v for k, v in (expected.get("headers") or {}).items()}
    act_headers = {k.lower(): v for k, v in (actual.get("headers") or {}).items()}
    check_headers = (
        sorted((set(exp_headers) | set(act_headers)) - cfg.ignore_headers)
        if cfg.mode == "bytewise"
        else sorted(cfg.pinned_headers)
    )
    for h in check_headers:
        if len(diffs) >= cfg.max_diffs:
            break
        ev = exp_headers.get(h)
        av = act_headers.get(h)
        if ev != av:
            diffs.append(
                {
                    "path": f"header:{h}",
                    "kind": "header",
                    "expected": _trunc(ev),
                    "actual": _trunc(av),
                }
            )

    exp_body = str(expected.get("body", ""))
    act_body = str(actual.get("body", ""))
    if cfg.mode == "bytewise":
        if exp_body != act_body and len(diffs) < cfg.max_diffs:
            e_ok, e_val = _try_parse_json(exp_body)
            a_ok, a_val = _try_parse_json(act_body)
            if e_ok and a_ok:
                _compare_json(
                    e_val, a_val, cfg=cfg, volatile_paths=frozenset(), prefix="$", diffs=diffs
                )
            if not diffs:
                diffs.append(
                    {
                        "path": "body",
                        "kind": "bytes",
                        "expected": _trunc(exp_body),
                        "actual": _trunc(act_body),
                    }
                )
    else:
        e_ok, e_val = _try_parse_json(exp_body)
        a_ok, a_val = _try_parse_json(act_body)
        if e_ok and a_ok:
            if (
                expected.get("status") == 422
                and actual.get("status") == 422
                and _is_fastapi_422_shape(e_val)
                and _is_fastapi_422_shape(a_val)
            ):
                diffs.extend(_compare_fastapi_422(e_val, a_val)[: cfg.max_diffs - len(diffs)])
            else:
                _compare_json(
                    e_val,
                    a_val,
                    cfg=cfg,
                    volatile_paths=frozenset(volatile_paths),
                    prefix="$",
                    diffs=diffs,
                )
        else:
            _compare_text(
                exp_body,
                act_body,
                field_name="body",
                cfg=cfg,
                volatile_lines=frozenset(volatile_lines),
                diffs=diffs,
            )

    _compare_side_effects(expected, actual, cfg=cfg, diffs=diffs)
    return diffs[: cfg.max_diffs]


def compare_cli_result(
    expected: Mapping[str, Any],
    actual: Mapping[str, Any],
    *,
    cfg: ParityConfig,
    volatile_paths: Sequence[str] = (),
    volatile_lines: Sequence[int] = (),
    volatile_stderr_lines: Sequence[int] = (),
) -> list[dict[str, Any]]:
    """Compare one recorded CLI execution against an actual replay execution."""
    diffs: list[dict[str, Any]] = []
    if expected.get("exit_code") != actual.get("exit_code"):
        diffs.append(
            {
                "path": "exit_code",
                "kind": "exit_code",
                "expected": str(expected.get("exit_code")),
                "actual": str(actual.get("exit_code")),
            }
        )
    exp_out = str(expected.get("stdout", ""))
    act_out = str(actual.get("stdout", ""))
    if cfg.mode == "technical":
        e_ok, e_val = _try_parse_json(exp_out)
        a_ok, a_val = _try_parse_json(act_out)
        if e_ok and a_ok:
            _compare_json(
                e_val,
                a_val,
                cfg=cfg,
                volatile_paths=frozenset(volatile_paths),
                prefix="stdout:$",
                diffs=diffs,
            )
        else:
            _compare_text(
                exp_out,
                act_out,
                field_name="stdout",
                cfg=cfg,
                volatile_lines=frozenset(volatile_lines),
                diffs=diffs,
            )
    else:
        _compare_text(
            exp_out,
            act_out,
            field_name="stdout",
            cfg=cfg,
            volatile_lines=frozenset(),
            diffs=diffs,
        )
    _compare_text(
        str(expected.get("stderr", "")),
        str(actual.get("stderr", "")),
        field_name="stderr",
        cfg=cfg,
        volatile_lines=frozenset(volatile_stderr_lines),
        diffs=diffs,
    )
    _compare_side_effects(expected, actual, cfg=cfg, diffs=diffs)
    return diffs[: cfg.max_diffs]


def _compare_side_effects(
    expected: Mapping[str, Any],
    actual: Mapping[str, Any],
    *,
    cfg: ParityConfig,
    diffs: list[dict[str, Any]],
) -> None:
    if len(diffs) >= cfg.max_diffs:
        return
    if "side_effects" not in expected and "side_effects" not in actual:
        return
    exp_se = str(expected.get("side_effects") or "")
    act_se = str(actual.get("side_effects") or "")
    if cfg.mode == "technical":
        e_ok, e_val = _try_parse_json(exp_se)
        a_ok, a_val = _try_parse_json(act_se)
        if e_ok and a_ok:
            _compare_json(
                e_val,
                a_val,
                cfg=cfg,
                volatile_paths=frozenset(expected.get("volatile_side_effect_paths") or ()),
                prefix="side_effects:$",
                diffs=diffs,
            )
            return
    _compare_text(
        exp_se,
        act_se,
        field_name="side_effects",
        cfg=cfg,
        volatile_lines=frozenset(expected.get("volatile_side_effect_lines") or ()),
        diffs=diffs,
    )


# --- HTTP / CLI execution helpers ---------------------------------------------------------------


def _run_side_effect_cmd(cmd: str | None, timeout: float) -> str | None:
    if not cmd:
        return None
    proc = subprocess.run(
        cmd,
        shell=True,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise UsageError(
            f"side-effect command failed (exit {proc.returncode}): {proc.stderr.strip()}"
        )
    return proc.stdout


def execute_http_case(
    base_url: str,
    req: Mapping[str, Any],
    *,
    timeout: float = 10.0,
    side_effect_cmd: str | None = None,
) -> dict[str, Any]:
    """Execute one HTTP request against `base_url` and capture status, headers, and body."""
    method = str(req.get("method", "GET")).upper()
    path = str(req.get("path", "/"))
    query = req.get("query")
    url = base_url.rstrip("/") + "/" + path.lstrip("/")
    if query:
        if isinstance(query, Mapping):
            qs = urllib.parse.urlencode(list(query.items()), doseq=True)
        elif isinstance(query, list):
            qs = urllib.parse.urlencode(query)
        else:
            qs = str(query).lstrip("?")
        if qs:
            url = f"{url}?{qs}"
    headers = {str(k): str(v) for k, v in (req.get("headers") or {}).items()}
    data: bytes | None = None
    if "json" in req and req["json"] is not None:
        data = json.dumps(req["json"], ensure_ascii=False).encode("utf-8")
        headers.setdefault("Content-Type", "application/json")
    elif "body" in req and req["body"] is not None:
        body_val = req["body"]
        data = body_val.encode("utf-8") if isinstance(body_val, str) else bytes(body_val)

    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            status = resp.status
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as err:
        status = err.code
        resp_headers = {k.lower(): v for k, v in err.headers.items()} if err.headers else {}
        body = err.read().decode("utf-8", errors="replace")
    except urllib.error.URLError as err:
        raise UsageError(f"HTTP request failed for {method} {url}: {err.reason}") from err

    out: dict[str, Any] = {"status": status, "headers": resp_headers, "body": body}
    if side_effect_cmd:
        out["side_effects"] = _run_side_effect_cmd(side_effect_cmd, timeout)
    return out


def execute_cli_case(
    cmd: Sequence[str],
    spec: Mapping[str, Any],
    *,
    timeout: float = 10.0,
    side_effect_cmd: str | None = None,
) -> dict[str, Any]:
    """Execute one CLI invocation and capture exit code, stdout, and stderr."""
    args = [str(a) for a in (spec.get("args") or ())]
    stdin_text = spec.get("stdin")
    env_extra = spec.get("env")
    env = None
    if env_extra:
        import os

        env = {**os.environ, **{str(k): str(v) for k, v in env_extra.items()}}
    proc = subprocess.run(
        [*cmd, *args],
        input=str(stdin_text) if stdin_text is not None else None,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )
    out: dict[str, Any] = {
        "exit_code": proc.returncode,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
    }
    if side_effect_cmd:
        out["side_effects"] = _run_side_effect_cmd(side_effect_cmd, timeout)
    return out


# --- OpenAPI auto-seeding & case loading --------------------------------------------------------


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "case"


def seed_http_cases_from_openapi(spec: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Generate baseline + semantic edge-trap HTTP cases from an OpenAPI 3.x document."""
    cases: list[dict[str, Any]] = []
    paths = spec.get("paths") or {}
    for raw_path in sorted(paths):
        path_item = paths[raw_path]
        if not isinstance(path_item, Mapping):
            continue
        concrete_path = re.sub(r"\{[^}]+\}", "sample_1", raw_path)
        for method in sorted(path_item):
            ml = method.lower()
            if ml not in ("get", "post", "put", "patch", "delete", "head", "options"):
                continue
            op = path_item[method]
            if not isinstance(op, Mapping):
                continue
            base_name = _slug(f"{ml}_{raw_path}")
            req: dict[str, Any] = {"method": ml.upper(), "path": concrete_path}
            if ml in ("post", "put", "patch") and op.get("requestBody"):
                req["json"] = {}
            cases.append(
                {
                    "name": base_name,
                    "route": f"{ml.upper()} {raw_path}",
                    "request": req,
                    "tags": ["openapi"],
                }
            )
            # Semantic trap: protected route with invalid payload and NO auth header must 401/403 before 422.
            if op.get("security"):
                cases.append(
                    {
                        "name": f"{base_name}_unauth_trap",
                        "route": f"{ml.upper()} {raw_path}",
                        "request": {
                            "method": ml.upper(),
                            "path": concrete_path,
                            "headers": {},
                            **(
                                {"json": {"__invalid__": True}}
                                if ml in ("post", "put", "patch")
                                else {}
                            ),
                        },
                        "tags": ["openapi", "auth-trap"],
                    }
                )
    return cases


def load_input_cases(path: Path) -> list[dict[str, Any]]:
    """Load cases from a `.jsonl` (one JSON object per line) or `.json` (array) file."""
    if not path.is_file():
        raise UsageError(f"inputs file not found: {path}")
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".json":
        data = json.loads(text)
        if not isinstance(data, list):
            raise UsageError(f"{path} must contain a JSON array of cases")
        raw_cases = data
    else:
        raw_cases = [json.loads(line) for line in text.splitlines() if line.strip()]
    cases: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_cases, 1):
        if not isinstance(item, dict):
            raise UsageError(f"case #{idx} in {path} must be a JSON object")
        name = str(item.get("name") or f"case_{idx:03d}")
        cases.append({**item, "name": name})
    return cases


# --- Record & Replay entrypoints ----------------------------------------------------------------


def record_cases(
    out_dir: Path,
    *,
    kind: str,
    cases: Sequence[Mapping[str, Any]],
    url: str | None = None,
    cmd: Sequence[str] | None = None,
    runs: int = 2,
    timeout: float = 10.0,
    side_effect_cmd: str | None = None,
) -> dict[str, Any]:
    """Run reference cases (default 2x for nondeterminism detection) and save `cases.jsonl`."""
    if kind not in KINDS:
        raise UsageError(f"unknown record kind {kind!r}; allowed: {', '.join(KINDS)}")
    if kind == "http" and not url:
        raise UsageError("record --kind http requires --url")
    if kind == "cli" and not cmd:
        raise UsageError("record --kind cli requires --cmd")
    if runs < 1:
        raise UsageError("--runs must be >= 1")
    if not cases:
        raise UsageError("no cases to record; pass --inputs or --openapi")

    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    recorded: list[dict[str, Any]] = []
    volatile_count = 0
    for idx, raw in enumerate(cases, 1):
        name = str(raw.get("name") or f"case_{idx:03d}")
        if kind == "http":
            req = dict(
                raw.get("request")
                or {
                    k: v
                    for k, v in raw.items()
                    if k in ("method", "path", "query", "headers", "json", "body")
                }
            )
            first = execute_http_case(
                url or "", req, timeout=timeout, side_effect_cmd=side_effect_cmd
            )
            v_paths: list[str] = []
            v_lines: list[int] = []
            v_se_paths: list[str] = []
            v_se_lines: list[int] = []
            if runs >= 2:
                second = execute_http_case(
                    url or "", req, timeout=timeout, side_effect_cmd=side_effect_cmd
                )
                e_ok, e_val = _try_parse_json(first["body"])
                s_ok, s_val = _try_parse_json(second["body"])
                if e_ok and s_ok:
                    v_paths = detect_volatile_json_paths(e_val, s_val)
                else:
                    v_lines = detect_volatile_lines(first["body"], second["body"])
                if "side_effects" in first and "side_effects" in second:
                    se1_ok, se1_val = _try_parse_json(first["side_effects"] or "")
                    se2_ok, se2_val = _try_parse_json(second["side_effects"] or "")
                    if se1_ok and se2_ok:
                        v_se_paths = detect_volatile_json_paths(se1_val, se2_val)
                    else:
                        v_se_lines = detect_volatile_lines(
                            first["side_effects"] or "", second["side_effects"] or ""
                        )
            if v_paths or v_lines or v_se_paths or v_se_lines:
                volatile_count += 1
            entry: dict[str, Any] = {
                "name": name,
                "kind": "http",
                "route": raw.get("route")
                or f"{str(req.get('method', 'GET')).upper()} {req.get('path', '/')}",
                "tags": list(raw.get("tags") or []),
                "request": req,
                "expected": {
                    **first,
                    **({"volatile_side_effect_paths": v_se_paths} if v_se_paths else {}),
                    **({"volatile_side_effect_lines": v_se_lines} if v_se_lines else {}),
                },
                "volatile_paths": v_paths,
                "volatile_lines": v_lines,
            }
            if raw.get("function"):
                entry["function"] = raw["function"]
            recorded.append(entry)
        else:
            spec = dict(
                raw.get("cli") or {k: v for k, v in raw.items() if k in ("args", "stdin", "env")}
            )
            first = execute_cli_case(
                cmd or (), spec, timeout=timeout, side_effect_cmd=side_effect_cmd
            )
            v_paths = []
            v_lines = []
            v_err_lines: list[int] = []
            if runs >= 2:
                second = execute_cli_case(
                    cmd or (), spec, timeout=timeout, side_effect_cmd=side_effect_cmd
                )
                e_ok, e_val = _try_parse_json(first["stdout"])
                s_ok, s_val = _try_parse_json(second["stdout"])
                if e_ok and s_ok:
                    v_paths = detect_volatile_json_paths(e_val, s_val)
                else:
                    v_lines = detect_volatile_lines(first["stdout"], second["stdout"])
                v_err_lines = detect_volatile_lines(first["stderr"], second["stderr"])
            if v_paths or v_lines or v_err_lines:
                volatile_count += 1
            entry = {
                "name": name,
                "kind": "cli",
                "tags": list(raw.get("tags") or []),
                "cli": spec,
                "expected": first,
                "volatile_paths": v_paths,
                "volatile_lines": v_lines,
                "volatile_stderr_lines": v_err_lines,
            }
            if raw.get("function"):
                entry["function"] = raw["function"]
            recorded.append(entry)

    recorded.sort(key=lambda c: c["name"])
    cases_file = out_dir / "cases.jsonl"
    cases_file.write_text(
        "".join(json.dumps(c, sort_keys=True, ensure_ascii=False) + "\n" for c in recorded),
        encoding="utf-8",
    )
    meta = {
        "schema_version": 1,
        "kind": kind,
        "runs": runs,
        "cases": len(recorded),
        "volatile_cases": volatile_count,
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return {
        "out_dir": str(out_dir),
        "cases_file": str(cases_file),
        "kind": kind,
        "runs": runs,
        "cases_recorded": len(recorded),
        "volatile_cases": volatile_count,
        "case_names": [c["name"] for c in recorded],
    }


def load_recorded_cases(cases_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Load `manifest.json` and `cases.jsonl` from a recorded directory."""
    cases_file = cases_dir / "cases.jsonl" if cases_dir.is_dir() else cases_dir
    if not cases_file.is_file():
        raise UsageError(f"recorded cases not found: {cases_file}")
    manifest_file = cases_file.parent / "manifest.json"
    manifest = (
        json.loads(manifest_file.read_text(encoding="utf-8")) if manifest_file.is_file() else {}
    )
    cases = [
        json.loads(line)
        for line in cases_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return manifest, cases


def replay_cases(
    cases_dir: Path,
    *,
    url: str | None = None,
    cmd: Sequence[str] | None = None,
    parity: str = "technical",
    normalizers: Sequence[str] = (),
    float_tolerance: float | None = None,
    pinned_headers: Sequence[str] = (),
    case_name: str | None = None,
    timeout: float = 10.0,
    side_effect_cmd: str | None = None,
    report_out: Path | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """Replay recorded cases against the Rust target and return a compact paginated report."""
    if parity not in PARITY_MODES:
        raise UsageError(f"unknown --parity {parity!r}; allowed: {', '.join(PARITY_MODES)}")
    manifest, all_cases = load_recorded_cases(cases_dir)
    selected = [c for c in all_cases if case_name is None or c["name"] == case_name]
    if case_name is not None and not selected:
        raise UsageError(f"case {case_name!r} not found in {cases_dir}")

    norm_builtins, norm_custom = parse_normalizers(normalizers, mode=parity)
    cfg = ParityConfig(
        mode=parity,
        normalizers=norm_builtins,
        custom_regex=norm_custom,
        float_tolerance=float_tolerance,
        pinned_headers=frozenset(h.lower() for h in pinned_headers),
    )

    results: list[dict[str, Any]] = []
    passed = 0
    failed = 0
    routes_passed: set[str] = set()
    routes_failed: set[str] = set()

    for case in selected:
        kind = case.get("kind") or manifest.get("kind") or "http"
        if kind == "http":
            if not url:
                raise UsageError("replay of HTTP cases requires --url")
            actual = execute_http_case(
                url, case["request"], timeout=timeout, side_effect_cmd=side_effect_cmd
            )
            diffs = compare_http_response(
                case["expected"],
                actual,
                cfg=cfg,
                volatile_paths=case.get("volatile_paths") or (),
                volatile_lines=case.get("volatile_lines") or (),
            )
        else:
            if not cmd:
                raise UsageError("replay of CLI cases requires --cmd")
            actual = execute_cli_case(
                cmd, case["cli"], timeout=timeout, side_effect_cmd=side_effect_cmd
            )
            diffs = compare_cli_result(
                case["expected"],
                actual,
                cfg=cfg,
                volatile_paths=case.get("volatile_paths") or (),
                volatile_lines=case.get("volatile_lines") or (),
                volatile_stderr_lines=case.get("volatile_stderr_lines") or (),
            )
        ok = not diffs
        if ok:
            passed += 1
            if case.get("route"):
                routes_passed.add(case["route"])
        else:
            failed += 1
            if case.get("route"):
                routes_failed.add(case["route"])
        entry: dict[str, Any] = {
            "name": case["name"],
            "kind": kind,
            "ok": ok,
            "diffs": diffs,
        }
        if case.get("route"):
            entry["route"] = case["route"]
        if case.get("function"):
            entry["function"] = case["function"]
        if case.get("volatile_paths") or case.get("volatile_lines"):
            entry["volatile"] = True
        results.append(entry)

    # Compact paging (craft-anything pattern): keep failing cases first so the agent sees them immediately.
    ordered = sorted(results, key=lambda r: (r["ok"], r["name"]))
    page = max(1, page)
    page_size = max(1, page_size)
    start = (page - 1) * page_size
    page_items = ordered[start : start + page_size]
    total_pages = max(1, math.ceil(len(ordered) / page_size))

    report_md = render_replay_report(
        parity=parity,
        results=sorted(results, key=lambda r: r["name"]),
        passed=passed,
        failed=failed,
    )
    if report_out is not None:
        report_out.parent.mkdir(parents=True, exist_ok=True)
        report_out.write_text(report_md, encoding="utf-8")

    # Also save last replay summary next to cases.jsonl so `obligations check` can read evidence.
    summary_path = (
        (cases_dir / "last-replay.json")
        if cases_dir.is_dir()
        else (cases_dir.parent / "last-replay.json")
    )
    summary_payload = {
        "parity": parity,
        "total": len(results),
        "passed": passed,
        "failed": failed,
        "routes_passed": sorted(routes_passed - routes_failed),
        "routes_failed": sorted(routes_failed),
        "cases_passed": sorted(r["name"] for r in results if r["ok"]),
        "cases_failed": sorted(r["name"] for r in results if not r["ok"]),
    }
    with contextlib.suppress(OSError):
        summary_path.write_text(
            json.dumps(summary_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

    return {
        "ok": failed == 0,
        "parity": parity,
        "cases_dir": str(cases_dir),
        "totals": {
            "total": len(results),
            "passed": passed,
            "failed": failed,
            "pass_pct": round(100.0 * passed / len(results), 1) if results else 100.0,
        },
        "routes_passed": sorted(routes_passed - routes_failed),
        "routes_failed": sorted(routes_failed),
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "results": page_items,
        "report_path": str(report_out) if report_out is not None else None,
        "markdown": report_md,
    }


def render_replay_report(
    *,
    parity: str,
    results: Sequence[Mapping[str, Any]],
    passed: int,
    failed: int,
) -> str:
    """Deterministic, commit-friendly Markdown report (no timestamps or temp paths)."""
    total = passed + failed
    pct = f"{(100.0 * passed / total):.1f}%" if total else "100.0%"
    lines = [
        "# Replay Report",
        "",
        f"- Parity mode: `{parity}`",
        f"- Result: **{passed}/{total} passed** ({pct}), {failed} failed",
        "",
        "| Case | Route | Status | First diff |",
        "| --- | --- | --- | --- |",
    ]
    for r in results:
        status = "PASS" if r["ok"] else "FAIL"
        route = r.get("route") or "-"
        if r["diffs"]:
            d0 = r["diffs"][0]
            first_diff = (
                f"`{d0['path']}` ({d0['kind']}): expected `{d0['expected']}`, got `{d0['actual']}`"
            )
        else:
            first_diff = "-"
        lines.append(f"| `{r['name']}` | `{route}` | {status} | {first_diff} |")
    lines.append("")
    return "\n".join(lines)
