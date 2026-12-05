"""The scratch crate's default dependency table (utoipa and friends) and its offline fallback."""

from __future__ import annotations

import shutil

import pytest

from python2rust.core import runtime_source
from python2rust.verify import check

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")


def test_default_table_has_the_expected_crates():
    deps, _ = check.default_dependencies()
    assert {"serde", "serde_json", "indexmap", "utoipa", "chrono", "uuid", "python2rust-rt"} <= set(
        deps
    )
    assert deps["serde"]["features"] == ["derive"]
    assert {"uuid", "chrono", "indexmap", "axum_extras"} <= set(deps["utoipa"]["features"])


def test_runtime_crate_is_written_from_the_installed_package(tmp_path, monkeypatch):
    """No repo checkout is needed: the crate comes from the rt_lib.rs inside the package."""
    monkeypatch.delenv("PYTHON2RUST_RT_PATH", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    crate = check.runtime_crate_path()
    assert crate is not None and crate.is_relative_to(tmp_path)
    assert (crate / "src" / "lib.rs").read_text(encoding="utf-8") == runtime_source()
    assert 'name = "python2rust-rt"' in (crate / "Cargo.toml").read_text(encoding="utf-8")
    deps, notes = check.default_dependencies()
    assert deps["python2rust-rt"] == {"path": str(crate)} and notes == []
    assert check.runtime_crate_path() == crate  # idempotent


def test_runtime_crate_env_override_wins_only_when_it_holds_a_crate(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("PYTHON2RUST_RT_PATH", str(tmp_path))
    assert check.runtime_crate_path() != tmp_path  # no Cargo.toml there: fall back to the bundled
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "python2rust-rt"\nversion = "0.1.0"\n')
    assert check.runtime_crate_path() == tmp_path


def test_deps_from_overrides_the_defaults(tmp_path, monkeypatch):
    monkeypatch.delenv(check.NO_DEFAULT_DEPS_ENV, raising=False)
    manifest = tmp_path / "Cargo.toml"
    manifest.write_text('[package]\nname = "x"\nversion = "0.1.0"\n[dependencies]\n')
    seen = {}

    def fake_once(modules, sub, deps, *a, **k):
        seen["deps"] = deps
        return check.CargoRun("ran", returncode=0, available=True)

    monkeypatch.setattr(check, "_cargo_once", fake_once)
    run = check.run_cargo([], deps_from=str(manifest))
    assert seen["deps"] == {} and run.deps_source == "custom"


@needs_cargo
def test_unresolvable_default_table_falls_back_to_std_with_a_note(tmp_path, monkeypatch):
    monkeypatch.delenv(check.NO_DEFAULT_DEPS_ENV, raising=False)
    monkeypatch.setenv("CARGO_HOME", str(tmp_path / "empty-cargo-home"))  # no registry cache
    res = check.run_check(
        [check.CheckModule("a.rs", "pub fn f() -> i64 { 1 }\n")],
        offline=True,
        target_dir=str(tmp_path / "t"),
    )
    assert res["status"] == "ok" and res["dependencies"] == "none"
    assert any("default dependency table could not be resolved" in n for n in res["notes"])


@needs_cargo
def test_utoipa_derive_compiles_with_the_default_table(tmp_path, monkeypatch):
    monkeypatch.delenv(check.NO_DEFAULT_DEPS_ENV, raising=False)
    rust = (
        "use serde::{Deserialize, Serialize};\nuse utoipa::ToSchema;\n\n"
        "#[derive(Serialize, Deserialize, ToSchema)]\npub struct Item {\n    pub id: uuid::Uuid,\n"
        "    pub name: String,\n    pub at: chrono::DateTime<chrono::Utc>,\n}\n"
    )
    res = check.run_check([check.CheckModule("a.rs", rust)], timeout=600)
    if res["dependencies"] != "default":
        pytest.skip(f"default crates could not be resolved here: {res['notes']}")
    assert res["status"] == "ok", res


def test_target_dir_is_per_dependency_table_with_an_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.delenv(check.TARGET_DIR_ENV, raising=False)
    a = check._cache_dir({"serde": "1"})
    b = check._cache_dir({"serde": "2"})
    assert a != b and a == check._cache_dir({"serde": "1"}) and a.is_relative_to(tmp_path)
    monkeypatch.setenv(check.TARGET_DIR_ENV, str(tmp_path / "mine"))
    assert check._cache_dir({"serde": "1"}) == tmp_path / "mine"


def test_required_crates_are_merged_and_the_rt_crate_keeps_its_path_and_gets_exact_features():
    base = {"serde": {"version": "1", "features": ["derive"]}, "python2rust-rt": {"path": "/rt"}}
    mods = [
        check.CheckModule(
            "a.rs",
            "",
            required_crates={"python2rust-rt": {"version": "0.1", "features": ["regex"]}},
        ),
        check.CheckModule(
            "b.rs",
            "",
            required_crates={
                "python2rust-rt": {"version": "0.1", "features": ["hash", "regex"]},
                "tokio": {"version": "1", "features": ["rt", "time"]},
                "serde": {"version": "1", "features": ["derive", "rc"]},
            },
        ),
        check.CheckModule("c.rs", ""),  # a module that reported nothing changes nothing
    ]
    out = check.with_required_crates(base, mods)
    assert out["python2rust-rt"] == {"path": "/rt", "features": ["hash", "regex"]}
    assert out["tokio"] == {"version": "1", "features": ["rt", "time"]}
    assert out["serde"]["features"] == ["derive", "rc"]
    assert base["python2rust-rt"] == {"path": "/rt"}  # the input table is not mutated


def test_the_materialised_rt_manifest_declares_every_feature_rt_lib_gates_on():
    import re
    import tomllib
    from importlib import resources

    lib = resources.files("python2rust.core").joinpath("rt_lib.rs").read_text(encoding="utf-8")
    gated = set(re.findall(r'feature\s*=\s*"([a-z0-9_-]+)"', lib))
    declared = set(tomllib.loads(check._RT_MANIFEST)["features"]) - {"default", "all"}
    assert gated and gated <= declared, (
        f"rt_lib.rs gates on undeclared features: {gated - declared}"
    )


def test_the_materialised_rt_manifest_matches_the_repos_rt_crate():
    import tomllib
    from pathlib import Path

    repo = Path(__file__).resolve().parents[1] / "rt" / "Cargo.toml"
    if not repo.is_file():
        pytest.skip("rt/Cargo.toml is not in this checkout")
    ours, theirs = tomllib.loads(check._RT_MANIFEST), tomllib.loads(repo.read_text("utf-8"))
    for table in ("dependencies", "features"):
        assert ours[table] == theirs[table], table
