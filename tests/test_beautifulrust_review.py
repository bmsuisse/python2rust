"""Tests for BeautifulRust lint profiles, `explain-lint`, and `python2rust review`."""

from __future__ import annotations

from pathlib import Path

from python2rust.agent.idiom_review import review_source
from python2rust.verify.lints import (
    explain_lint,
    render_cargo_lints,
    render_clippy_toml,
)


def test_lint_profiles_distinguish_application_and_library():
    app = render_cargo_lints("application", workspace=True)
    lib = render_cargo_lints("library", workspace=False)
    assert "[workspace.lints.rust]" in app
    assert 'unsafe_code = "forbid"' in app
    assert 'elided_lifetimes_in_paths = "allow"' in app
    assert "missing_docs" not in app

    assert "[lints.rust]" in lib
    assert 'missing_docs = "warn"' in lib
    assert 'exhaustive_enums = "warn"' in lib
    assert 'pedantic = { level = "warn", priority = -1 }' in lib

    assert render_cargo_lints("none") == ""
    assert "allow-unwrap-in-tests = true" in render_clippy_toml("application")
    assert "max-fn-params-bools = 0" not in render_clippy_toml("application")
    assert "max-fn-params-bools = 0" in render_clippy_toml("library")


def test_explain_lint_known_and_unknown():
    info = explain_lint("clippy::unwrap_used", run_clippy=False)
    assert info["known"] is True
    assert info["lint"] == "unwrap_used"
    assert "ratchet" in info["profiles"]["application"]
    assert info["profiles"]["library"] == "warn"

    elided = explain_lint("elided_lifetimes_in_paths", run_clippy=False)
    assert elided["known"] is True
    assert "utoipa" in elided["why"]

    unknown = explain_lint("nonexistent_fake_lint_xyz", run_clippy=False)
    assert unknown["known"] is False


def test_review_catches_axum_and_beautifulrust_hazards():
    bad = """\
#![deny(warnings)]
use axum::{Json, extract::Query, response::Response};

#[utoipa::path(get, path = "/items")]
pub async fn list_items() -> Result<String, Response> {
    Ok(String::new())
}

#[utoipa::path(post, path = "/items/{id}")]
pub async fn update_item(Json(body): Json<String>, caller: VerifiedCaller) -> Result<String, anyhow::Error> {
    let guard = state.lock();
    do_io().await;
    let _ = guard;
    let _ = std::fs::read_to_string("a.txt").unwrap();
    for x in 0..3 {
        let _re = Regex::new("abc");
    }
    #[allow(dead_code)]
    let _ = x;
    unsafe { std::ptr::null::<u8>().read(); }
    Ok(body)
}

pub fn leak(x: rt::Shared<Vec<i64>>, strict: bool) -> i64 {
    let _ = (x, strict);
    0
}

pub fn router() {
    let _ = routes!(list_items, update_item);
}

#[cfg(test)]
mod tests {
    #[test]
    fn panics_in_tests_are_ignored() {
        let x: Option<i32> = Some(1);
        assert_eq!(x.unwrap(), 1);
    }
}
"""
    findings = review_source(bad, "src/handlers.rs", profile="application")
    rules = {f.rule for f in findings}
    assert "AXUM-EXTRACTOR-ORDER" in rules
    assert "AXUM-ROUTES-MULTI-PATH" in rules
    assert "AXUM-LARGE-ERR" in rules
    assert "AXUM-BLOCKING-IN-ASYNC" in rules
    assert "BR-LOCK-AWAIT" in rules
    assert "BR-DENY-WARNINGS" in rules
    assert "BR-UNSAFE" in rules
    assert "BR-PANIC" in rules
    assert "BR-ALLOW" in rules
    assert "BR-SHARED-LEAK" in rules
    assert "BR-ANYHOW-API" in rules
    assert "BR-REGEX-IN-LOOP" in rules
    assert "BR-BOOL-PARAM" in rules
    # Test module unwrap must not trigger BR-PANIC.
    test_line = bad.splitlines().index("        assert_eq!(x.unwrap(), 1);") + 1
    assert all(f.line != test_line for f in findings)


def test_review_ignores_strings_comments_and_clean_code():
    clean = """\
use axum::Json;

// .unwrap() and unsafe and routes!(a, b) inside comments must not trigger.
#[utoipa::path(get, path = "/items")]
pub async fn list_items(caller: VerifiedCaller, query: Query<Params>) -> Result<Json<String>, ApiError> {
    let msg = "std::fs::read_to_string().unwrap() unsafe #[allow(all)]";
    let snapshot = {
        let guard = state.lock();
        guard.clone()
    };
    do_io(&snapshot).await;
    Ok(Json(msg.to_owned()))
}

#[utoipa::path(post, path = "/items")]
pub async fn create_item(caller: VerifiedCaller, Json(body): Json<String>) -> Result<Json<String>, ApiError> {
    Ok(Json(body))
}

pub fn routes() {
    // Same path (GET + POST /items) in one routes!() call is valid in utoipa-axum.
    let _ = routes!(list_items, create_item);
}
"""
    findings = review_source(clean, "src/clean.rs", profile="application")
    assert findings == []


def test_cli_review_and_explain_lint_schemas(cli, schema_check, tmp_path: Path):
    f = tmp_path / "bad.rs"
    f.write_text("pub fn boom(x: Option<i32>) -> i32 { x.unwrap() }\n", encoding="utf-8")

    r = cli("review", str(f), "--json")
    assert r.code == 1
    schema_check("review", r.json)
    assert r.json["finding_count"] == 1
    assert r.json["findings"][0]["rule"] == "BR-PANIC"

    e = cli("explain-lint", "unwrap_used", "--no-clippy", "--json")
    assert e.code == 0
    schema_check("explain-lint", e.json)
    assert e.json["known"] is True
