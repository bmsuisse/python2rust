"""Tests for common Python stdlib and ecosystem packages added in v0.7.0:
- `urllib.parse`: `urlparse`, `urlsplit`, `urljoin`, `urlunparse`, `parse_qsl`, `parse_qs`, `unquote_plus`
- `pathlib.Path` + `os` / `os.path`: `Path` `/`, `.name`/`.stem`/`.suffix`/`.parent`, `.exists()`/`.read_text()`/`.write_text()`, `os.getenv`, `os.path.*`
- `orjson`, `html.unescape`, `math.*` (`gcd`, `lcm`, `isclose`, `log`, `sin`, `cos`, `tau`, `inf`), `hashlib.sha384`/`sha512`
- `datetime` (`UTC`, `datetime.now`, `fromisoformat`, `.year`/`.month`/`.day`/`.isoformat()`/`.timestamp()`/`.date()`)
- `itertools.chain` & `functools.reduce`
- `httpx` / `requests` -> `reqwest` and `pandas` / `numpy` -> `polars` / `ndarray` (+ `crates.py` auto-deps)
- bare `Final` module constants + actionable `PY2RS010` Rust crate hints
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from python2rust.cli.main import main
from python2rust.core.emit.translate import translate_source
from python2rust.verify import sandbox
from python2rust.verify.check import VETTED_CRATES


@pytest.fixture(autouse=True)
def _reset_cli_sandbox() -> Any:
    sandbox.reset_cli()
    yield
    sandbox.reset_cli()


def _run_cli(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, dict[str, Any]]:
    code = main([*argv, "--json", "--quiet"])
    return code, json.loads(capsys.readouterr().out)


def test_urllib_parse_extended_compiles_clippy_and_matches_cpython(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "urls.py"
    src.write_text(
        """from urllib.parse import parse_qs, parse_qsl, unquote_plus, urljoin, urlparse, urlsplit, urlunparse


def decode_plus(s: str) -> str:
    return unquote_plus(s)


def inspect_url(url: str) -> tuple[str, str, str, str]:
    p = urlparse(url)
    return (p.scheme, p.netloc, p.path, p.query)


def split_and_rebuild(url: str) -> str:
    p = urlsplit(url)
    return p.geturl()


def resolve_fixed() -> tuple[str, str]:
    return (
        urljoin("https://example.com/a/b/c.html", "../d?x=1"),
        urljoin("https://example.com/a/b/c.html", "/root/page"),
    )


def query_pairs(qs: str) -> list[tuple[str, str]]:
    return parse_qsl(qs)


def query_map(qs: str) -> dict[str, list[str]]:
    return parse_qs(qs)


def build_url(scheme: str, host: str, path: str) -> str:
    return urlunparse([scheme, host, path, "", "", ""])
""",
        encoding="utf-8",
    )

    translated = translate_source(src.read_text(encoding="utf-8"), str(src))
    assert translated.stats["todo_count"] == 0, translated.diagnostics

    code, doc = _run_cli(
        ["verify", str(src), "--level", "equiv", "--run-python", "--parity", "technical"],
        capsys,
    )
    assert code == 0, doc
    assert doc["ok"] is True
    rungs = doc["files"][0]["rungs"]
    assert rungs["check"]["status"] == "pass"
    assert rungs["clippy"]["status"] == "pass"
    assert rungs["equiv"]["status"] == "pass"


def test_pathlib_os_and_os_path_compile_and_verify(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "paths.py"
    src.write_text(
        """import os
from pathlib import Path


def path_parts(root: str, child: str) -> tuple[str, str, str]:
    p = Path(root) / child
    return (p.name, p.stem, p.suffix)


def replace_ext(p: Path, ext: str) -> str:
    return str(p.with_suffix(ext))


def env_or_default(key: str) -> str:
    return os.getenv(key, "fallback")


def env_opt(key: str) -> str | None:
    return os.getenv(key)


def split_and_dir(raw: str) -> tuple[str, str, str]:
    stem, ext = os.path.splitext(raw)
    return (os.path.dirname(raw), stem, ext)


def base_name(raw: str) -> str:
    return os.path.basename(raw)
""",
        encoding="utf-8",
    )

    translated = translate_source(src.read_text(encoding="utf-8"), str(src))
    assert translated.stats["todo_count"] == 0, translated.diagnostics

    code, doc = _run_cli(
        ["verify", str(src), "--level", "equiv", "--run-python", "--parity", "technical"],
        capsys,
    )
    assert code == 0, doc
    assert doc["ok"] is True
    rungs = doc["files"][0]["rungs"]
    assert rungs["check"]["status"] == "pass"
    assert rungs["clippy"]["status"] == "pass"


def test_orjson_html_math_hashlib_itertools_functools_and_datetime(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "stdlib_ext.py"
    src.write_text(
        """import functools
import hashlib
import html
import itertools
import math
from datetime import date, datetime
import orjson


def unescape_text(s: str) -> str:
    return html.unescape(s)


def math_ops(a: int, b: int) -> tuple[int, int]:
    return (math.gcd(a, b), math.lcm(a, b))


def close_enough(a: float, b: float) -> bool:
    return math.isclose(a, b)


def sha512_hex(data: bytes) -> str:
    return hashlib.sha512(data).hexdigest()


def chain_sum(a: list[int], b: list[int]) -> int:
    return sum(itertools.chain(a, b))


def fold_weighted(nums: list[int]) -> int:
    return functools.reduce(lambda acc, x: acc * 2 + x, nums, 0)


def json_roundtrip(raw: str) -> bytes:
    parsed = orjson.loads(raw)
    return orjson.dumps(parsed)


def date_parts(iso: str) -> tuple[int, int, int, str]:
    d = date.fromisoformat(iso)
    return (d.year, d.month, d.day, d.isoformat())


def dt_year(iso: str) -> int:
    return datetime.fromisoformat(iso).year
""",
        encoding="utf-8",
    )

    translated = translate_source(src.read_text(encoding="utf-8"), str(src))
    assert translated.stats["todo_count"] == 0, translated.diagnostics

    code, doc = _run_cli(
        ["verify", str(src), "--level", "clippy"],
        capsys,
    )
    assert code == 0, doc
    assert doc["files"][0]["rungs"]["check"]["status"] == "pass"
    assert doc["files"][0]["rungs"]["clippy"]["status"] == "pass"


def test_httpx_requests_pandas_numpy_translate_cleanly_with_vetted_crates() -> None:
    http_py = """import httpx
import requests


def fetch_status(url: str) -> int:
    resp = httpx.get(url)
    return resp.status_code


def fetch_ok(resp: requests.Response) -> bool:
    return resp.is_success and not resp.is_error


def make_clients() -> tuple[httpx.Client, httpx.AsyncClient]:
    return (httpx.Client(), httpx.AsyncClient())
"""
    http_res = translate_source(http_py, "http_client.py")
    assert http_res.stats["todo_count"] == 0, http_res.diagnostics
    http_crates = http_res.required_crates
    assert "reqwest" in http_crates
    assert "blocking" in http_crates["reqwest"]["features"]
    assert "reqwest" in VETTED_CRATES

    data_py = """import numpy as np
import pandas as pd


def load_preview(path: str, n: int) -> pd.DataFrame:
    df = pd.read_csv(path)
    return df.dropna().head(n)


def df_meta(df: pd.DataFrame) -> tuple[int, tuple[int, int], list[str]]:
    return (len(df), df.shape, df.columns)


def norm_val(x: float) -> float:
    return np.sqrt(np.abs(x))
"""
    data_res = translate_source(data_py, "etl.py")
    assert data_res.stats["todo_count"] == 0, data_res.diagnostics
    data_crates = data_res.required_crates
    assert "polars" in data_crates
    assert "polars" in VETTED_CRATES
    assert "ndarray" in VETTED_CRATES


def test_bare_final_const_and_unmapped_package_hints() -> None:
    py = """from typing import Final
import langchain
import pydantic_ai
import rich
import docling
import redis

MAX_RETRIES: Final = 5
APP_NAME: Final = "demo"
"""
    res = translate_source(py, "cfg.py")
    assert "pub const MAX_RETRIES: i64 = 5;" in res.rust
    assert 'pub const APP_NAME: &str = "demo";' in res.rust
    py2rs005 = [d for d in res.diagnostics if d.code == "PY2RS005"]
    assert not py2rs005
    hints = {d.construct: d.hint for d in res.diagnostics if d.code == "PY2RS010"}
    assert hints["import langchain"] and "rig-core" in hints["import langchain"]
    assert hints["import pydantic_ai"] and "rig-core" in hints["import pydantic_ai"]
    assert hints["import rich"] and "fast-rich" in hints["import rich"]
    assert hints["import docling"] and "docling" in hints["import docling"]
    assert hints["import redis"] and "redis" in hints["import redis"]


def test_timedelta_islice_counter_toml_yaml_and_aio_packages(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "extra_pkgs.py"
    src.write_text(
        """from collections import Counter
from datetime import timedelta
import itertools


def count_words(words: list[str]) -> dict[str, int]:
    return Counter(words)


def slice_head(nums: list[int], n: int) -> list[int]:
    return list(itertools.islice(nums, max(0, n)))


def slice_window(nums: list[int], lo: int, hi: int) -> list[int]:
    return list(itertools.islice(nums, max(0, lo), max(0, hi)))


def dur_secs(mins: int, secs: int) -> float:
    return timedelta(minutes=mins % 1000, seconds=secs % 60).total_seconds()
""",
        encoding="utf-8",
    )

    translated = translate_source(src.read_text(encoding="utf-8"), str(src))
    assert translated.stats["todo_count"] == 0, translated.diagnostics

    code, doc = _run_cli(
        ["verify", str(src), "--level", "equiv", "--run-python", "--parity", "technical"],
        capsys,
    )
    assert code == 0, doc
    assert doc["ok"] is True
    assert doc["files"][0]["rungs"]["clippy"]["status"] == "pass"

    cfg_py = """import tomllib
import yaml
import aiohttp
from aiopath import AsyncPath


def parse_toml(raw: str) -> object:
    return tomllib.loads(raw)


def parse_yaml(raw: str) -> object:
    return yaml.safe_load(raw)


def make_session() -> aiohttp.ClientSession:
    return aiohttp.ClientSession()


def join_async(base: str, name: str) -> AsyncPath:
    return AsyncPath(base) / name
"""
    cfg_res = translate_source(cfg_py, "cfg_aio.py")
    assert cfg_res.stats["todo_count"] == 0, cfg_res.diagnostics
    assert "toml" in cfg_res.required_crates
    assert "serde_yml" in cfg_res.required_crates
    assert "reqwest" in cfg_res.required_crates
