"""Tests for `layers`, `fallbacks`, `scaffold fastapi`, route-inventory gen, live prober, and MCP tools."""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from python2rust.report import contract
from python2rust.server.mcp_server import build_server
from python2rust.verify import layers
from python2rust.workflow.scaffold import scaffold_fastapi


def test_layers_ratchet_enforces_r1_r2_r4_and_only_moves_down(tmp_path: Path):
    (tmp_path / "crates/core/src").mkdir(parents=True)
    (tmp_path / "crates/api/src/routes").mkdir(parents=True)
    (tmp_path / "crates/api/src/handlers").mkdir(parents=True)

    # R1 violation: axum in domain lib.
    (tmp_path / "crates/core/src/domain.rs").write_text(
        "use axum::Json;\n// axum::Router in comment ignored\n#[cfg(test)]\nmod tests { use axum::Router; }\n",
        encoding="utf-8",
    )
    # R1 allowlisted shared HTTP error module: clean.
    (tmp_path / "crates/core/src/api_error.rs").write_text(
        "use axum::response::IntoResponse;\n", encoding="utf-8"
    )
    # R2 violation: handler touching SQL directly.
    (tmp_path / "crates/api/src/handlers/items.rs").write_text(
        'pub async fn h(pool: PgPool) { let _ = pool.query("SELECT 1"); }\n', encoding="utf-8"
    )
    # R4 violation: control flow in routes/ (string "/api/match" must NOT count!).
    (tmp_path / "crates/api/src/routes/items.rs").write_text(
        'pub fn routes() { let _p = "/api/match"; if true { run().await; } }\n', encoding="utf-8"
    )

    res = layers.check_layers(tmp_path)
    assert res["ok"] is False
    assert res["totals"] == {"r1": 1, "r2": 2, "r4": 2}

    # Record baseline ratchet.
    baseline = tmp_path / "layers.json"
    baseline.write_text(json.dumps(res["counts"]), encoding="utf-8")
    ok_res = layers.check_layers(tmp_path, baseline_path=baseline)
    assert ok_res["ok"] is True

    # Adding a new offender fails against the baseline.
    (tmp_path / "crates/core/src/other.rs").write_text("use axum::Router;\n", encoding="utf-8")
    regressed = layers.check_layers(tmp_path, baseline_path=baseline)
    assert regressed["ok"] is False
    assert any("r1" in p["rule"] for p in regressed["problems"])

    # Removing the offender + fixing R1 lets `--update` lower the ratchet.
    (tmp_path / "crates/core/src/other.rs").unlink()
    (tmp_path / "crates/core/src/domain.rs").write_text(
        "pub fn pure() -> i32 { 1 }\n", encoding="utf-8"
    )
    lowered = layers.check_layers(tmp_path, baseline_path=baseline, update=True)
    assert lowered["ok"] is True and lowered["updated"] is True
    assert json.loads(baseline.read_text())["r1"] == {}


def test_fallbacks_ratchet_and_cutover_max_zero(cli, schema_check, tmp_path: Path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "handler.rs").write_text(
        "pub async fn h() { compatibility.forward(req).await; }\n", encoding="utf-8"
    )
    r = cli("fallbacks", str(src), "--max", "0", "--json")
    assert r.code == 1
    schema_check("fallbacks", r.json)
    assert r.json["total_sites"] == 1

    r_ok = cli("fallbacks", str(src), "--max", "1", "--json")
    assert r_ok.code == 0


def test_scaffold_fastapi_passes_layers_and_review_cleanly(cli, schema_check, tmp_path: Path):
    out = tmp_path / "my_service"
    r = cli("scaffold", "fastapi", "-o", str(out), "--name", "shop", "--json")
    assert r.code == 0
    schema_check("scaffold", r.json)
    assert (out / "Cargo.toml").is_file()
    assert (out / "clippy.toml").is_file()
    assert (out / "layers-ratchet.json").is_file()

    # The scaffolded workspace must pass both `layers --max 0` and `review` with zero findings!
    lay = cli("layers", str(out / "crates"), "--max", "0", "--json")
    assert lay.code == 0, lay.out
    schema_check("layers", lay.json)

    rev = cli("review", str(out / "crates"), "--profile", "application", "--json")
    assert rev.code == 0, rev.out
    schema_check("review", rev.json)


def test_contract_inventory_generator_and_live_auth_before_422_probe(cli, tmp_path: Path):
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "shop", "version": "0.1.0"},
        "paths": {
            "/health": {
                "get": {"operationId": "health", "responses": {"200": {"description": "ok"}}}
            },
            "/api/admin/items": {
                "post": {
                    "operationId": "create_item",
                    "security": [{"bearerAuth": []}],
                    "requestBody": {
                        "content": {"application/json": {"schema": {"type": "object"}}}
                    },
                    "responses": {"201": {"description": "created"}},
                }
            },
        },
    }
    spec_file = tmp_path / "openapi.json"
    spec_file.write_text(json.dumps(spec), encoding="utf-8")

    # 1. Generate Rust route_inventory_tests.rs
    inv_out = tmp_path / "route_inventory.rs"
    r_gen = cli("contract", str(spec_file), "--generate-inventory-test", str(inv_out), "--json")
    assert r_gen.code == 0
    generated = inv_out.read_text(encoding="utf-8")
    assert "assert_route_inventory" in generated
    assert '"/api/admin/items"' in generated
    assert "protected: true" in generated

    # 2. Live HTTP server returning 422 on protected route (simulating Axum extractor-order bug!).
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')

        def do_POST(self):
            self.send_response(422)  # Bug: 422 before 401!
            self.end_headers()
            self.wfile.write(b'{"detail":"validation error"}')

        def log_message(self, format, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        probe = contract.probe_live_service(spec, f"http://127.0.0.1:{port}")
        assert probe["ok"] is False
        assert probe["unrouted_count"] == 0
        assert probe["auth_before_422_count"] == 1
        assert probe["auth_before_422"][0]["operation"] == "POST /api/admin/items"
    finally:
        server.shutdown()
        server.server_close()


def test_mcp_new_tools_review_explain_lint_and_layers(tmp_path: Path):
    scaffold_fastapi(tmp_path / "ws", "demo")
    srv = build_server(str(tmp_path))

    async def run() -> None:
        tools = {t.name for t in await srv.list_tools()}
        assert {"review_rust", "explain_lint", "check_layers"} <= tools

        def decode(res) -> dict:
            if hasattr(res, "structured_content") and isinstance(res.structured_content, dict):
                return res.structured_content
            return json.loads(res.content[0].text)

        rev = decode(
            await srv.call_tool(
                "review_rust",
                {
                    "rust_source": "pub fn f(x: Option<i32>) -> i32 { x.unwrap() }",
                    "profile": "application",
                },
            )
        )
        assert rev["ok"] is False
        assert rev["findings"][0]["rule"] == "BR-PANIC"

        lint = decode(await srv.call_tool("explain_lint", {"lint": "unwrap_used"}))
        assert lint["ok"] is True
        assert lint["lint"] == "unwrap_used"

        lay = decode(await srv.call_tool("check_layers", {"path": "ws/crates", "max_total": 0}))
        assert lay["ok"] is True
        assert lay["total_hits"] == 0

    asyncio.run(run())
