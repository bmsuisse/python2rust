"""The CLI's review floor adds needs_review for areas the core's patterns do not cover."""

from __future__ import annotations

import pytest

from python2rust.agent.review import apply_floor


def todo(snippet: str, needs_review: bool = False, reason: str | None = None) -> dict:
    return {"python_snippet": snippet, "needs_review": needs_review, "review_reason": reason}


@pytest.mark.parametrize(
    ("snippet", "area"),
    [
        ("return hashlib.sha1(b).hexdigest()", "crypto"),
        ("sig = hmac.new(k, m)", "crypto"),
        ("subprocess.run(cmd)", "subprocess"),
        ("os.system(cmd)", "subprocess"),
        ("open(path, 'w').write(s)", "file writes"),
        ('open(path, mode="ab")', "file writes"),
        ("path.write_text(s)", "file writes"),
        ("shutil.rmtree(d)", "file writes"),
        ("os.unlink(p)", "file writes"),
        ("os.chmod(p, 0o777)", "permissions"),
        ("check_permission(user)", "permissions"),
    ],
)
def test_floor_flags_the_area(snippet, area):
    out = apply_floor(todo(snippet))
    assert out["needs_review"] is True and area in out["review_reason"]


@pytest.mark.parametrize(
    "snippet",
    ["return a + b", "open(path).read()", "open(path, 'r')", "s.replace('a', 'b')", "shutils = 1"],
)
def test_floor_leaves_ordinary_code_alone(snippet):
    assert apply_floor(todo(snippet))["needs_review"] is False


def test_floor_never_removes_or_rewrites_a_core_flag():
    flagged = todo("return a + b", True, "core said so")
    assert apply_floor(flagged) == flagged
