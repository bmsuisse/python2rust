"""Equivalence harness for container parameters: `dict[str, V]`, lists, Optional, nested.

A function whose Rust signature names `IndexMap` must compare, not stop at "the comparison harness
did not build". All Python and Rust here is synthetic.
"""

from __future__ import annotations

import shutil

import pytest

from tests.test_equiv import Suite, target_dir  # noqa: F401  (the module-scoped fixture)

pytestmark = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")

PY = """
from dataclasses import dataclass
from typing import Optional

@dataclass
class Cart:
    prices: dict[str, int]
    tags: list[str]
    note: Optional[str] = None

def pick(d: dict[str, int], name: str) -> int:
    return d.get(name, 0)

def pick_wrong(d: dict[str, int], name: str) -> int:
    return d.get(name, 0)

def invert(d: dict[str, int]) -> dict[str, int]:
    return {k: -v for k, v in d.items()}

def count_hm(d: dict[str, int]) -> int:
    return len(d)

def nested(d: dict[str, list[int]]) -> int:
    return sum(len(v) for v in d.values())

def maybe(d: Optional[dict[str, int]]) -> int:
    return len(d) if d else -1

def rows(xs: list[dict[str, int]]) -> int:
    return sum(len(r) for r in xs)
"""

RUST = """
use indexmap::IndexMap;
use serde::{Deserialize, Serialize};

#[derive(Serialize, Deserialize, Debug)]
pub struct Cart {
    pub prices: IndexMap<String, i64>,
    pub tags: Vec<String>,
    #[serde(default)]
    pub note: Option<String>,
}

use std::collections::HashMap;
pub fn pick(d: IndexMap<String, i64>, name: String) -> i64 { d.get(&name).copied().unwrap_or(0) }
pub fn pick_wrong(d: IndexMap<String, i64>, name: String) -> i64 { d.get(&name).copied().unwrap_or(1) }
pub fn invert(d: IndexMap<String, i64>) -> IndexMap<String, i64> {
    d.into_iter().map(|(k, v)| (k, -v)).collect()
}
pub fn count_hm(d: HashMap<String, i64>) -> i64 { d.len() as i64 }
pub fn nested(d: &IndexMap<String, Vec<i64>>) -> i64 { d.values().map(|v| v.len() as i64).sum() }
pub fn maybe(d: Option<IndexMap<String, i64>>) -> i64 { d.map_or(-1, |m| if m.is_empty() { -1 } else { m.len() as i64 }) }
pub fn rows(xs: Vec<IndexMap<String, i64>>) -> i64 { xs.iter().map(|r| r.len() as i64).sum() }
"""


@pytest.fixture(scope="module")
def run(tmp_path_factory, target_dir):  # noqa: F811
    suite = Suite(tmp_path_factory.mktemp("containers"), PY, RUST, target_dir)
    files, _, fns = suite.run(inputs=30)
    return files, fns


@pytest.mark.parametrize("name", ["pick", "invert", "count_hm", "nested", "maybe", "rows"])
def test_functions_with_dict_parameters_build_and_compare_equal(run, name):
    _, fns = run
    assert fns[name]["equiv"] == "passed", fns[name]["equiv_reason"]
    assert fns[name]["equiv_inputs"] > 0


def test_a_dict_parameter_function_that_differs_fails_with_a_counterexample(run):
    _, fns = run
    assert fns["pick_wrong"]["equiv"] == "failed"
    cx = fns["pick_wrong"]["equiv_counterexample"]
    assert cx["python"]["ok"] == 0 and cx["rust"]["ok"] == 1


def test_a_model_with_dict_list_and_optional_fields_round_trips(run):
    files, _ = run
    (cart,) = files[0]["models"]
    assert cart["model"] == "Cart"
    assert cart["equiv"] == "passed", cart["equiv_reason"]
    assert cart["equiv_inputs"] >= 3
