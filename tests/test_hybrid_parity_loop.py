"""End-to-end tests for v0.3.0: parity modes, HTTP/CLI record & replay, rules, 4-stage hybrid loop,
obligations cutover gate, and strangler-fig front-door scaffold.
"""

from __future__ import annotations

import http.server
import json
import socketserver
import sys
import threading
import uuid
from pathlib import Path
from typing import Any

import pytest

from python2rust.agent import agents, fixers, hybrid, idiom_review, loop
from python2rust.cli.main import main
from python2rust.report.schemas import SCHEMAS
from python2rust.verify import layers, obligations, replay, sandbox
from python2rust.workflow import brief, rules


@pytest.fixture(autouse=True)
def _reset_cli_sandbox() -> Any:
    sandbox.reset_cli()
    yield
    sandbox.reset_cli()


# --- helpers ------------------------------------------------------------------------------------


def _run_cli(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, dict[str, Any]]:
    code = main([*argv, "--json", "--quiet"])
    out = capsys.readouterr().out
    return code, json.loads(out)


def _start_server(
    handler_cls: type[http.server.BaseHTTPRequestHandler],
) -> tuple[socketserver.TCPServer, str]:
    class _ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    srv = _ThreadingServer(("127.0.0.1", 0), handler_cls)
    host, port = srv.server_address[:2]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    return srv, f"http://{host}:{port}"


class _FakeBackend:
    name = "fake-llm"

    def __init__(self, reply_fn: Any):
        self._reply_fn = reply_fn
        self.calls: list[dict[str, Any]] = []

    def complete(
        self,
        kind: str,
        payload: dict[str, Any],
        system: str,
        user: str,
        *,
        temperature: float = 0.0,
        max_tokens: int = 4096,
    ) -> agents.Completion:
        self.calls.append({"kind": kind, "payload": payload, "system": system, "user": user})
        text = self._reply_fn(kind, payload, user)
        return agents.Completion(text=text, tokens=120)


# --- 1. Persistent rules ------------------------------------------------------------------------


def test_rules_cli_and_prompt_injection(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, doc = _run_cli(
        ["rules", "add", "Use rust_decimal::Decimal for money fields", "--project", str(tmp_path)],
        capsys,
    )
    assert code == 0
    assert doc["ok"] is True
    assert doc["rule"]["id"] == "R001"
    assert doc["count"] == 1

    # Duplicate add is idempotent
    code2, doc2 = _run_cli(
        ["rules", "add", "Use rust_decimal::Decimal for money fields", "--project", str(tmp_path)],
        capsys,
    )
    assert code2 == 0
    assert doc2["count"] == 1

    # Scoped rule
    code3, doc3 = _run_cli(
        [
            "rules",
            "add",
            "Map missing item to ApiError::not_found",
            "--scope",
            "fn:get_item",
            "--project",
            str(tmp_path),
        ],
        capsys,
    )
    assert code3 == 0
    assert doc3["rule"]["id"] == "R002"

    # Invalid scope fails with exit 2
    bad_code, _ = _run_cli(
        ["rules", "add", "bad scope", "--scope", "unknown:x", "--project", str(tmp_path)],
        capsys,
    )
    assert bad_code == 2

    # Config [rules] merges cleanly and scope filter works
    cfg = tmp_path / "python2rust.toml"
    cfg.write_text('[rules]\nitems = ["Never block Tokio threads"]\n', encoding="utf-8")
    for_get = rules.load_rules(tmp_path, config_path=cfg, function="get_item")
    for_other = rules.load_rules(tmp_path, config_path=cfg, function="other_fn")
    assert {r.id for r in for_get} == {"R001", "R002", "CFG001"}
    assert {r.id for r in for_other} == {"R001", "CFG001"}

    # Injected into AgentFixer task + rendered user prompt
    prompt_lines = rules.format_rules_for_prompt(for_get)
    failure = loop.Failure(
        key="shop.py::get_item",
        file="shop.py",
        function="get_item",
        python="def get_item(x: int) -> int:\n    return x\n",
        python_line=1,
        rust="pub fn get_item(x: i64) -> i64 { todo!() }",
        rust_line=1,
        todos=1,
    )
    task = fixers.build_task(failure, [], "agent", [], prompt_lines)
    assert "project_rules" in task
    rendered = fixers.render_user_prompt(task)
    assert "Project rules (always follow):" in rendered
    assert "rust_decimal::Decimal" in rendered

    # Injected into unit brief
    unit = {
        "id": "shop",
        "order": 1,
        "modules": ["shop"],
        "files": ["shop.py"],
        "depends_on": [],
        "depends_on_python": [],
        "tests": [],
        "difficulty": {"level": "low", "score": 1, "reasons": []},
        "risk": {"areas": [], "dynamic": [], "cycle": False},
        "size": {"lines": 10},
        "coverage": {"needs_review_todos": 0},
        "third_party": [],
        "stdlib": [],
        "async_functions": 0,
        "try_blocks": 0,
        "exception_classes": [],
    }
    answers = {
        "output_tier": "draft",
        "equivalence": "functional",
        "int_overflow": "checked",
        "ordering": "insertion",
        "error_style": "crate-enum",
        "async_http": "tokio-axum",
        "run_python": "no",
        "crate_name": "shop",
        "backend": "none",
        "budget_tokens": None,
        "budget_seconds": None,
    }
    built = brief.build(unit, answers, tmp_path, remaining=1)
    assert "project_rules" in built
    assert "### Project rules" in built["markdown"]

    # Remove rule
    rm_code, rm_doc = _run_cli(["rules", "rm", "R001", "--project", str(tmp_path)], capsys)
    assert rm_code == 0
    assert rm_doc["count"] == 1


# --- 2. HTTP & CLI record/replay with 2x nondeterminism & bytewise vs technical parity ----------


def test_http_record_replay_bytewise_vs_technical_and_side_effects(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    py_counter = {"n": 0}
    rs_counter = {"n": 0}
    side_effect_log = tmp_path / "effects.log"

    class PyHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            py_counter["n"] += 1
            if self.path == "/items/1":
                payload = json.dumps(
                    {
                        "id": 1,
                        "price": 12.5000001,
                        "request_id": str(uuid.uuid4()),
                        "generated_at": f"2026-12-06T12:00:0{py_counter['n']}Z",
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(payload)
                side_effect_log.write_text('{"writes": 1}\n', encoding="utf-8")
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            payload = json.dumps(
                {"detail": [{"type": "missing", "loc": ["body", "qty"], "msg": "Field required"}]}
            ).encode()
            self.send_response(422)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(payload)
            side_effect_log.write_text('{"writes": 0}\n', encoding="utf-8")

    # Rust server: different key order, different UUID/timestamp, tiny float delta, different 422 wording.
    class RustHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            rs_counter["n"] += 1
            payload = json.dumps(
                {
                    "generated_at": f"2026-12-06T14:55:0{rs_counter['n']}Z",
                    "request_id": str(uuid.uuid4()),
                    "price": 12.5000002,
                    "id": 1,
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(payload)
            side_effect_log.write_text('{"writes": 1}\n', encoding="utf-8")

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            payload = json.dumps(
                {
                    "detail": [
                        {"type": "value_error", "loc": ["body", "qty"], "msg": "qty is required"}
                    ]
                }
            ).encode()
            self.send_response(422)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(payload)
            side_effect_log.write_text('{"writes": 0}\n', encoding="utf-8")

    py_srv, py_url = _start_server(PyHandler)
    rs_srv, rs_url = _start_server(RustHandler)
    try:
        inputs_file = tmp_path / "cases_in.jsonl"
        inputs_file.write_text(
            "\n".join(
                [
                    json.dumps({"name": "get_item", "method": "GET", "path": "/items/1"}),
                    json.dumps(
                        {"name": "create_invalid", "method": "POST", "path": "/items", "json": {}}
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        cases_dir = tmp_path / "recorded"
        se_cmd = f"{sys.executable} -c \"from pathlib import Path; print(Path({str(side_effect_log)!r}).read_text(), end='')\""

        rec_code, rec_doc = _run_cli(
            [
                "record",
                "--kind",
                "http",
                "--url",
                py_url,
                "--inputs",
                str(inputs_file),
                "-o",
                str(cases_dir),
                "--runs",
                "2",
                "--side-effect-cmd",
                se_cmd,
            ],
            capsys,
        )
        assert rec_code == 0
        assert rec_doc["cases_recorded"] == 2
        assert rec_doc["volatile_cases"] == 1  # get_item had volatile request_id & generated_at

        # Technical parity passes (auto-wildcards + key-order + 422 loc shape + float tolerance)
        report_md = tmp_path / "replay-report.md"
        tech_code, tech_doc = _run_cli(
            [
                "replay",
                str(cases_dir),
                "--url",
                rs_url,
                "--parity",
                "technical",
                "--float-tolerance",
                "1e-5",
                "--side-effect-cmd",
                se_cmd,
                "--report-out",
                str(report_md),
            ],
            capsys,
        )
        assert tech_code == 0
        assert tech_doc["ok"] is True
        assert tech_doc["totals"] == {"total": 2, "passed": 2, "failed": 0, "pass_pct": 100.0}
        assert report_md.is_file()
        assert "| `get_item` |" in report_md.read_text(encoding="utf-8")

        # Bytewise parity fails (different key order / volatile bytes / different 422 wording)
        bw_code, bw_doc = _run_cli(
            ["replay", str(cases_dir), "--url", rs_url, "--parity", "bytewise"],
            capsys,
        )
        assert bw_code == 1
        assert bw_doc["ok"] is False
        assert bw_doc["totals"]["failed"] == 2
        assert all(len(r["diffs"]) >= 1 for r in bw_doc["results"])

        # Fast single-case replay
        one_code, one_doc = _run_cli(
            [
                "replay",
                str(cases_dir),
                "--url",
                rs_url,
                "--parity",
                "technical",
                "--float-tolerance",
                "1e-5",
                "--side-effect-cmd",
                se_cmd,
                "--case",
                "get_item",
            ],
            capsys,
        )
        assert one_code == 0
        assert one_doc["totals"]["total"] == 1

        # Side-effect divergence fails even when HTTP status & body match!
        bad_se_cmd = f"{sys.executable} -c \"import json; print(json.dumps({{'writes': 0}}))\""
        se_fail_code, se_fail_doc = _run_cli(
            [
                "replay",
                str(cases_dir),
                "--url",
                rs_url,
                "--parity",
                "technical",
                "--float-tolerance",
                "1e-5",
                "--case",
                "get_item",
                "--side-effect-cmd",
                bad_se_cmd,
            ],
            capsys,
        )
        assert se_fail_code == 1
        assert se_fail_doc["results"][0]["diffs"][0]["path"] == "side_effects:$.writes"
    finally:
        py_srv.shutdown()
        rs_srv.shutdown()


def test_cli_record_and_replay_and_openapi_seeding(tmp_path: Path) -> None:
    # OpenAPI seeding generates baseline + auth-trap cases
    spec = {
        "openapi": "3.1.0",
        "paths": {
            "/health": {"get": {"responses": {"200": {"description": "ok"}}}},
            "/orders/{order_id}": {
                "post": {
                    "security": [{"bearer": []}],
                    "requestBody": {"content": {"application/json": {}}},
                    "responses": {"200": {"description": "ok"}},
                }
            },
        },
    }
    seeded = replay.seed_http_cases_from_openapi(spec)
    names = [c["name"] for c in seeded]
    assert "get_health" in names
    assert "post_orders_order_id" in names
    assert "post_orders_order_id_unauth_trap" in names

    # CLI record & replay
    py_script = tmp_path / "tool.py"
    py_script.write_text(
        "import sys, uuid\nprint('result=' + sys.argv[1])\nprint('id=' + str(uuid.uuid4()))\n",
        encoding="utf-8",
    )
    cases_dir = tmp_path / "cli_cases"
    rec = replay.record_cases(
        cases_dir,
        kind="cli",
        cases=[{"name": "echo_ok", "args": ["42"]}],
        cmd=[sys.executable, str(py_script)],
        runs=2,
    )
    assert rec["cases_recorded"] == 1
    assert rec["volatile_cases"] == 1

    rep_tech = replay.replay_cases(
        cases_dir, cmd=[sys.executable, str(py_script)], parity="technical"
    )
    assert rep_tech["ok"] is True

    rep_bw = replay.replay_cases(cases_dir, cmd=[sys.executable, str(py_script)], parity="bytewise")
    assert rep_bw["ok"] is False


# --- 3. 4-Stage Token-Efficient Hybrid Loop (`go`) ----------------------------------------------


def test_hybrid_go_dry_run_and_leverage_metrics(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "calc.py"
    src.write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n\n"
        "def double(x: int) -> int:\n    return x * 2\n",
        encoding="utf-8",
    )
    crate = tmp_path / "calc_rs"
    code, doc = _run_cli(
        [
            "go",
            str(src),
            "-o",
            str(crate),
            "--parity",
            "technical",
            "--cleanup",
            "--project",
            str(tmp_path),
            "--allow-unsandboxed-compile",
        ],
        capsys,
    )
    assert code == 0
    assert doc["ok"] is True
    assert doc["parity"] == "technical"
    assert doc["leverage"]["mechanical_lines"] > 0
    assert doc["leverage"]["total_tokens"] == 0
    assert doc["leverage"]["mechanical_pct"] == 100.0
    assert (crate / "Cargo.toml").is_file()


def test_hybrid_stage2_parity_repair_and_stage3_cleanup_rollback(tmp_path: Path) -> None:
    src = tmp_path / "math_ops.py"
    src.write_text(
        "def score(x: int) -> int:\n    return x + 1\n",
        encoding="utf-8",
    )
    rules.add_rule(tmp_path, "Always keep score pure and overflow-safe", scope="fn:score")

    # Stage 2: simulate a failing parity check on first call, passing once repaired body contains `+ 2`
    crate_s2 = tmp_path / "crate_s2"
    parity_calls = {"n": 0}

    def fake_equiv_stage2() -> dict[str, Any]:
        parity_calls["n"] += 1
        rs_file = crate_s2 / "src" / "math_ops.rs"
        text = rs_file.read_text(encoding="utf-8") if rs_file.is_file() else ""
        if "+ 2" in text:
            return {"status": "passed", "failures": []}
        return {
            "status": "failed",
            "failures": [
                {
                    "file": str(src),
                    "function": "score",
                    "status": "failed",
                    "cases": [{"input": [1], "python": 3, "rust": 2}],
                }
            ],
        }

    backend_s2 = _FakeBackend(lambda kind, payload, user: "```rust\n    x + 2\n```")
    doc_s2, code_s2 = hybrid.run_hybrid_loop(
        [str(src)],
        str(crate_s2),
        config_path=None,
        project=str(tmp_path),
        backend=backend_s2,
        options=hybrid.HybridOptions(parity="technical", cleanup=False),
        equiv_fn=fake_equiv_stage2,
    )
    assert code_s2 == 0
    assert doc_s2["stages"]["parity_repair"]["ok"] is True
    assert any("Always keep score pure" in c["user"] for c in backend_s2.calls)
    assert doc_s2["leverage"]["tokens_by_stage"]["parity_repair"] == 120

    # Stage 3: parity-gated cleanup rolls back a candidate that breaks parity!
    crate_s3 = tmp_path / "crate_s3"
    src_bad = tmp_path / "risky.py"
    src_bad.write_text("def pick(x: int) -> int:\n    return x + 1\n", encoding="utf-8")

    # Seed a patch that compiles cleanly but contains a `BR-BOOL-PARAM` / `BR-UNSAFE` / review finding?
    # Better: use an unidiomatic finding allowed by patch_gate (`regex::Regex::new` inside loop or `#[allow]`?
    # Note: patch_gate forbids unwrap/unsafe/#[allow]; we can test rollback directly via `_apply_checked_body`).
    from python2rust.agent import port
    from python2rust.agent.patches import PatchStore
    from python2rust.cli import inputs, ops

    sources = inputs.collect([str(src_bad)])
    cfg = ops.load_config(None, fmt=False)
    files, _ = port.translate_all(sources, cfg, PatchStore(tmp_path, ()), tmp_path)
    ws = port.CrateWorkspace(crate_s3, files, PatchStore(tmp_path, ()))
    ws.scaffold()
    ws.write()
    key = f"{files[0].display}::pick"
    before_text = (crate_s3 / "src" / files[0].rel).read_text(encoding="utf-8")

    # Candidate compiles fine, improves post_check, but fails parity_check -> MUST roll back!
    accepted, reason = hybrid._apply_checked_body(
        ws,
        key,
        "    x + 999\n",
        allow=(),
        parity_check=lambda: False,
        post_check=lambda _f: True,
    )
    assert accepted is False
    assert "parity regression" in reason
    assert (crate_s3 / "src" / files[0].rel).read_text(encoding="utf-8") == before_text


# --- 4. Obligations cutover gate ----------------------------------------------------------------


def test_obligations_gate_and_human_waive_attest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    openapi = tmp_path / "openapi.json"
    openapi.write_text(
        json.dumps(
            {
                "openapi": "3.1.0",
                "paths": {
                    "/health": {"get": {"responses": {"200": {"description": "ok"}}}},
                    "/legacy": {"delete": {"responses": {"204": {"description": "gone"}}}},
                },
            }
        ),
        encoding="utf-8",
    )
    replay_dir = tmp_path / "cases"
    replay_dir.mkdir()
    (replay_dir / "last-replay.json").write_text(
        json.dumps(
            {
                "parity": "technical",
                "total": 1,
                "passed": 1,
                "failed": 0,
                "routes_passed": ["GET /health"],
                "routes_failed": [],
            }
        ),
        encoding="utf-8",
    )

    # Initially open: DELETE /legacy has no replay coverage
    code, doc = _run_cli(
        [
            "obligations",
            "check",
            "--project",
            str(tmp_path),
            "--openapi",
            str(openapi),
            "--replay-dir",
            str(replay_dir),
        ],
        capsys,
    )
    assert code == 1
    assert doc["ok"] is False
    assert [o["id"] for o in doc["open"]] == ["route:DELETE /legacy"]

    # Human waive requires --reason and --by
    bad_code, _ = _run_cli(
        ["obligations", "waive", "route:DELETE /legacy", "--project", str(tmp_path)],
        capsys,
    )
    assert bad_code == 2

    w_code, w_doc = _run_cli(
        [
            "obligations",
            "waive",
            "route:DELETE /legacy",
            "--reason",
            "deprecated endpoint dropped in v2",
            "--by",
            "alice",
            "--project",
            str(tmp_path),
        ],
        capsys,
    )
    assert w_code == 0
    assert w_doc["entry"]["kind"] == "waived"

    # Now obligations check passes!
    ok_code, ok_doc = _run_cli(
        [
            "obligations",
            "check",
            "--project",
            str(tmp_path),
            "--openapi",
            str(openapi),
            "--replay-dir",
            str(replay_dir),
        ],
        capsys,
    )
    assert ok_code == 0
    assert ok_doc["ok"] is True
    assert ok_doc["totals"]["waived"] == 1
    assert ok_doc["totals"]["open"] == 0

    # Attestation also works cleanly
    att = obligations.attest_obligation(
        tmp_path, "gate:manual_load_test", evidence="k6 run #42 passed", by="bob"
    )
    assert att["kind"] == "attested"


# --- 5. Strangler-fig front-door scaffold + layers + review ------------------------------------


def test_scaffold_fastapi_front_door_clean_under_layers_and_review(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_dir = tmp_path / "shop-ws"
    code, doc = _run_cli(
        ["scaffold", "fastapi", "-o", str(out_dir), "--name", "shop", "--front-door"],
        capsys,
    )
    assert code == 0
    assert doc["front_door"] is True
    fd_rs = out_dir / "crates" / "shop-api" / "src" / "front_door.rs"
    assert fd_rs.is_file()
    assert "UPSTREAM_PYTHON_URL" in (
        out_dir / "crates" / "shop-core" / "src" / "settings.rs"
    ).read_text(encoding="utf-8")
    assert "front_door::proxy_fallback" in (
        out_dir / "crates" / "shop-api" / "src" / "app.rs"
    ).read_text(encoding="utf-8")
    assert "reqwest" in (out_dir / "Cargo.toml").read_text(encoding="utf-8")

    # Zero layering violations and zero static review findings!
    layer_res = layers.check_layers(out_dir / "crates", max_total=0)
    assert layer_res["ok"] is True, layer_res["problems"]
    rev_res = idiom_review.review_paths([out_dir / "crates"], profile="application")
    assert rev_res["finding_count"] == 0, rev_res["findings"]


# --- 6. Schemas & MCP safety invariant ---------------------------------------------------------


def test_new_schemas_registered_and_mcp_never_exposes_waive_or_attest() -> None:
    for name in ("rules", "record", "replay", "go", "obligations", "scaffold"):
        assert name in SCHEMAS

    from python2rust.server import mcp_server

    src_text = Path(mcp_server.__file__).read_text(encoding="utf-8")
    assert "async def list_rules(" in src_text
    assert "async def replay_cases(" in src_text
    assert "async def check_obligations(" in src_text
    assert "waive_obligation" not in src_text
    assert "attest_obligation" not in src_text
