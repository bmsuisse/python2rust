"""`apply` and judged equivalence passes: who may accept one, and what the document says about it.

The function below differs from its fix only in presentation (Python pads a trailing space), so the
rules cannot settle it and a judge is asked. The judge is scripted: nothing here calls a model.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from python2rust import _core
from python2rust.agent import apply
from python2rust.verify import equiv as eqv
from python2rust.verify.equiv import EquivOptions
from python2rust.verify.equiv.compare import Profile
from tests.test_apply_tests import make_core
from tests.test_equiv import FakeBackend

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")

TAG_PY = "def tag(s: str) -> str:\n    return (lambda token: token + ' ')(s)\n"
# the review floor also looks at the rest of the function: crypto outside the TODO's snippet
HASH_PY = (
    "import hashlib\n\n\ndef tag(s: str) -> str:\n"
    "    digest = hashlib.sha1(s.encode()).hexdigest()\n"
    "    return (lambda token: token + ' ')(s)\n"
)
TAG_RS = 'pub fn tag(s: String) -> String {\n    todo!("python2rust fn1abc PY2RS019: not translated")\n}\n'
FIX = "s.to_string()"  # no trailing space: the outputs differ in whitespace only


def judge(primary: str, confirm: str | None = None) -> FakeBackend:
    """A judge whose first call says `primary` and whose confirming (swapped) call says `confirm`."""
    answers: dict[str, str] = {"equiv-judge": primary, "equiv-judge-confirm": confirm or primary}
    return FakeBackend(lambda kind: answers.get(kind, "different"))


def run(
    tmp_path: Path, backend: FakeBackend | None, py: str = TAG_PY, review: bool = False, **kw: Any
):
    first = next(n for n, line in enumerate(py.splitlines(), 1) if line.startswith("def tag"))
    smap = [{"rust_line": 1, "py_file": "m.py", "py_line": first, "py_end_line": 9, "item": "tag"}]
    _core.set_core(make_core(TAG_RS, "fn1abc", py, smap, needs_review=review))
    try:
        f = tmp_path / "m.py"
        f.write_text(py, encoding="utf-8")
        opts = EquivOptions(inputs=8, offline=True, backend=backend, **kw.pop("options", {}))
        return apply.apply_patch(
            "fn1abc", FIX, paths=[str(f)], config_path=None, project=str(tmp_path), author="t",
            offline=True, equiv=opts, **kw,
        )  # fmt: skip
    finally:
        _core.set_core(None)


def meta(tmp_path: Path) -> dict[str, Any]:
    return json.loads((tmp_path / ".python2rust/patches/fn1abc.json").read_text())


@pytest.fixture(autouse=True)
def _target(target_dir, monkeypatch, tmp_path):
    monkeypatch.setenv("PYTHON2RUST_TARGET_DIR", target_dir)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))  # judge cache and keystore secret
    monkeypatch.delenv("PYTHON2RUST_SECRET_FILE", raising=False)


@needs_cargo
def test_a_judged_pass_is_not_accepted_without_accept_judged(tmp_path):
    backend = judge("same")
    doc, code = run(tmp_path, backend)
    assert code == 1 and doc["status"] == "unverified", doc["reason"]
    eq = doc["equiv"]
    assert eq["status"] == "passed-judged" and eq["decision"] == "unverified"
    assert eq["judged_accepted_by"] is None and doc["verified_level"] is None
    assert "--accept-judged" in doc["reason"] and "python2rust.toml" in doc["reason"]
    assert meta(tmp_path)["status"] == "unverified"


@needs_cargo
def test_accept_judged_in_the_users_toml_profile_also_accepts_a_judged_pass(tmp_path):
    doc, code = run(tmp_path, judge("same"), options={"profile": Profile(accept_judged=True)})
    assert code == 0 and doc["equiv"]["judged_accepted_by"] == "accept-judged", doc["reason"]


@needs_cargo
def test_a_judged_pass_with_accept_judged_is_accepted_and_reported_as_judged(tmp_path):
    backend = judge("same")
    doc, code = run(tmp_path, backend, options={"accept_judged": True})
    assert code == 0 and doc["status"] == "accepted", doc["reason"]
    eq = doc["equiv"]
    assert eq["status"] == "passed-judged"  # never `passed`: the rules did not settle it
    assert eq["decision"] == "accepted" and eq["judged_accepted_by"] == "accept-judged"
    assert eq["judged"] and eq["judged"][0]["confirmed"] is True
    assert doc["verified_level"] == "check+equivalence (judged)"
    assert backend.calls and [k for k, _ in backend.calls[:2]] == [
        "equiv-judge",
        "equiv-judge-confirm",
    ]
    stored = meta(tmp_path)
    assert stored["status"] == "accepted" and stored["equiv"] == "passed-judged"
    assert stored["verified_level"] == "check+equivalence (judged)"


@needs_cargo
def test_a_judged_pass_on_a_needs_review_todo_is_not_accepted_without_an_ack(tmp_path):
    doc, code = run(tmp_path, judge("same"), review=True)
    assert code == 1 and doc["status"] == "unverified", doc["reason"]
    eq = doc["equiv"]
    assert eq["status"] == "passed-judged" and eq["decision"] == "unverified"
    assert eq["judged_accepted_by"] is None and doc["verified_level"] is None
    assert "needs_review" in doc["reason"] and "--ack-review" in doc["reason"]
    assert meta(tmp_path)["status"] == "unverified"


@needs_cargo
def test_accept_judged_does_not_lift_the_needs_review_requirement(tmp_path):
    doc, code = run(tmp_path, judge("same"), review=True, options={"accept_judged": True})
    assert (
        code == 1 and doc["status"] == "unverified" and doc["equiv"]["judged_accepted_by"] is None
    )


@needs_cargo
def test_ack_review_accepts_a_judged_pass_on_a_needs_review_todo(tmp_path):
    doc, code = run(tmp_path, judge("same"), review=True, ack_review="fn1abc")
    assert code == 0 and doc["status"] == "accepted", doc["reason"]
    assert doc["equiv"]["status"] == "passed-judged"
    assert doc["equiv"]["judged_accepted_by"] == "ack-review"
    assert doc["verified_level"] == "check+equivalence (judged)"


@needs_cargo
def test_an_ack_for_another_todo_does_not_count(tmp_path):
    doc, code = run(tmp_path, judge("same"), review=True, ack_review="other")
    assert code == 1 and doc["status"] == "unverified"


@needs_cargo
def test_crypto_elsewhere_in_the_function_makes_it_needs_review_too(tmp_path):
    # the TODO's own snippet is innocent; the review floor reads the whole function
    doc, code = run(tmp_path, judge("same"), py=HASH_PY)
    assert code == 1 and doc["status"] == "unverified" and "needs_review" in doc["reason"]
    assert doc["equiv"]["needs_review"] is True
    ack, code = run(tmp_path, judge("same"), py=HASH_PY, ack_review="fn1abc")
    assert code == 0 and ack["equiv"]["judged_accepted_by"] == "ack-review"


@needs_cargo
@pytest.mark.parametrize("review", [False, True])
@pytest.mark.parametrize(
    "answer", [lambda: judge("same", "different"), lambda: judge("different", "same")]
)
def test_two_judge_calls_that_disagree_never_pass(tmp_path, review, answer: Callable[[], Any]):
    doc, code = run(tmp_path, answer(), review=review, ack_review="fn1abc" if review else None)
    assert code == 4 and doc["status"] == "failed"
    assert doc["equiv"]["status"] == "failed" and doc["equiv"]["decision"] == "failed"
    assert doc["equiv"]["judged_accepted_by"] is None and doc["verified_level"] is None
    assert not (tmp_path / ".python2rust" / "patches").exists()  # nothing stored


@needs_cargo
def test_an_unsure_judge_counts_as_different_and_never_passes(tmp_path):
    doc, code = run(tmp_path, judge("unsure"))
    assert code == 4 and doc["status"] == "failed" and doc["equiv"]["status"] == "failed"
    assert doc["equiv"]["judged_accepted_by"] is None
    assert not (tmp_path / ".python2rust" / "patches").exists()


@needs_cargo
def test_a_judge_that_could_not_rule_leaves_the_fix_unverified(tmp_path):
    doc, code = run(tmp_path, judge("same"), options={"judge_budget": 0})  # no call is allowed
    assert code == 1 and doc["status"] == "unverified"
    assert (
        doc["equiv"]["status"] == "needs-judgement" and doc["equiv"]["judged_accepted_by"] is None
    )
    assert meta(tmp_path)["status"] == "unverified"


@needs_cargo
def test_without_a_judge_the_presentation_difference_stays_unverified(tmp_path):
    doc, code = run(tmp_path, None)
    assert code == 1 and doc["status"] == "unverified"
    assert doc["equiv"]["status"] == "needs-judgement" and doc["equiv"]["decision"] == "unverified"


def test_judged_accepted_by_names_who_vouched():
    passed = {"status": "passed"}
    judged = {"status": "passed-judged"}

    def by(eq: dict[str, Any], *, review: bool = False, acked: bool = False, flag: bool = False):
        return eqv.judged_accepted_by(eq, needs_review=review, acked=acked, accept_judged=flag)

    assert by(passed) is None  # a rules-level pass needs nobody's word
    assert by(judged) is None and by(judged, flag=True) == "accept-judged"
    assert by(judged, review=True) is None and by(judged, review=True, flag=True) is None
    assert by(judged, review=True, acked=True) == "ack-review"
    assert by({"status": "failed"}, acked=True) is None


@needs_cargo
def test_a_cached_same_never_stands_in_for_the_double_call_in_apply(tmp_path):
    opts = {"accept_judged": True, "judge_cache": tmp_path / "cache"}
    first = judge("same")
    doc, code = run(tmp_path, first, options=dict(opts))
    assert code == 0 and doc["equiv"]["judged"][0]["cached"] is False and first.calls
    # the cache now says `same`; still saying `same` costs the full double call again, never `cached`
    again = judge("same")
    doc, code = run(tmp_path, again, options=dict(opts))
    assert code == 0 and len(again.calls) == len(first.calls)
    assert all(j["cached"] is False for j in doc["equiv"]["judged"])
    # a judge that changed its mind must be heard, whatever the cache holds
    second = judge("different")
    doc, code = run(tmp_path, second, options=dict(opts))
    assert code == 4 and doc["equiv"]["status"] == "failed", doc["reason"]
    assert [k for k, _ in second.calls] == ["equiv-judge"]
