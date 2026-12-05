"""Agent backends: stdlib HTTP clients against a local fake server, the cmd backend, output parsing."""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from python2rust.agent import agents
from python2rust.errors import UsageError

KEY = "sk-test-secret-123"


def backend(*args, **kwargs):
    b = agents.make_backend(*args, **kwargs)
    assert b is not None
    return b


class Fake:
    """A one-thread HTTP server that records requests and replays scripted responses."""

    def __init__(self, responses: list[tuple[int, dict]]):
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(
                    {
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body,
                    }
                )
                code, payload = responses[min(len(outer.requests) - 1, len(responses) - 1)]
                data = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


@pytest.fixture
def fake():
    made = []

    def make(responses):
        f = Fake(responses)
        made.append(f)
        return f

    yield make
    for f in made:
        f.close()


def test_parse_patch_variants():
    assert agents.parse_patch('{"replacement": "a + b"}') == "a + b"
    assert agents.parse_patch("Sure!\n```rust\nlet x = 1;\nx\n```\nbye") == "let x = 1;\nx"
    assert agents.parse_patch('```json\n{"replacement": "7"}\n```') == "7"
    assert agents.parse_patch("just text") == "just text"
    assert agents.parse_patch("   \n") is None
    assert agents.extract_json_object('noise {"a": 1} tail') == {"a": 1}
    assert agents.extract_json_object("no json here") is None


def test_anthropic_request_shape_and_tokens(fake, monkeypatch):
    srv = fake(
        [
            (
                200,
                {
                    "content": [{"type": "text", "text": "```rust\n1\n```"}],
                    "usage": {"input_tokens": 3, "output_tokens": 4},
                },
            )
        ]
    )
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    b = backend("anthropic", model="m1", base_url=srv.url + "/v1")
    done = b.complete("function-body", {}, "SYS", "USER")
    assert done.tokens == 7 and agents.parse_patch(done.text) == "1"
    req = srv.requests[0]
    assert req["path"] == "/v1/messages" and req["headers"]["x-api-key"] == KEY
    assert req["headers"]["anthropic-version"] == agents.ANTHROPIC_VERSION
    assert req["body"]["model"] == "m1" and req["body"]["temperature"] == 0.0
    assert req["body"]["system"] == "SYS" and req["body"]["messages"][0]["content"] == "USER"


def test_openai_chat_and_responses(fake, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    chat = fake([(200, {"choices": [{"message": {"content": "x"}}], "usage": {"total_tokens": 9}})])
    done = backend("openai", model="m", base_url=chat.url + "/v1").complete("k", {}, "S", "U")
    assert (done.text, done.tokens) == ("x", 9)
    assert chat.requests[0]["path"] == "/v1/chat/completions"
    assert chat.requests[0]["headers"]["authorization"] == f"Bearer {KEY}"
    assert [m["role"] for m in chat.requests[0]["body"]["messages"]] == ["system", "user"]
    resp = fake(
        [
            (
                200,
                {
                    "output": [{"content": [{"type": "output_text", "text": "y"}]}],
                    "usage": {"total_tokens": 5},
                },
            )
        ]
    )
    done = backend("openai", model="m", base_url=resp.url + "/v1", openai_api="responses").complete(
        "k", {}, "S", "U"
    )
    assert (done.text, done.tokens) == ("y", 5) and resp.requests[0]["path"] == "/v1/responses"
    assert (
        resp.requests[0]["body"]["instructions"] == "S" and resp.requests[0]["body"]["input"] == "U"
    )


def test_azure_style_endpoint_uses_the_api_key_header_and_the_full_url(fake, monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", KEY)
    srv = fake([(200, {"choices": [{"message": {"content": "z"}}]})])
    full = srv.url + "/openai/deployments/d1/chat/completions?api-version=2024-02-01"
    done = backend("azure", model="d1", base_url=full).complete("k", {}, "S", "U")
    assert done.text == "z"
    assert srv.requests[0]["path"].startswith("/openai/deployments/d1/chat/completions")
    assert (
        srv.requests[0]["headers"]["api-key"] == KEY
        and "authorization" not in srv.requests[0]["headers"]
    )


def test_retries_5xx_but_not_4xx_and_never_leaks_the_key(fake, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    srv = fake([(503, {}), (429, {}), (200, {"choices": [{"message": {"content": "ok"}}]})])
    sleeps = []
    b = agents.HttpBackend("openai", "m", base_url=srv.url + "/v1", sleep=sleeps.append)
    assert (
        b.complete("k", {}, "S", "U").text == "ok" and len(srv.requests) == 3 and len(sleeps) == 2
    )
    bad = fake([(401, {"error": f"bad key {KEY}"})])
    b = agents.HttpBackend("openai", "m", base_url=bad.url + "/v1", sleep=sleeps.append)
    with pytest.raises(agents.BackendError) as exc:
        b.complete("k", {}, "S", "U")
    assert "401" in str(exc.value) and KEY not in str(exc.value) and len(bad.requests) == 1
    down = fake([(500, {})])
    b = agents.HttpBackend(
        "openai", "m", base_url=down.url + "/v1", retries=2, sleep=lambda s: None
    )
    with pytest.raises(agents.BackendError, match="3 attempts"):
        b.complete("k", {}, "S", "U")


def test_prompts_are_only_printed_with_verbose(fake, monkeypatch, capsys):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    srv = fake([(200, {"choices": [{"message": {"content": "ok"}}]})])
    quiet = agents.HttpBackend("openai", "m", base_url=srv.url + "/v1")
    quiet.complete("k", {}, "SECRET-SYSTEM", "SECRET-USER")
    assert "SECRET" not in capsys.readouterr().err
    loud = agents.HttpBackend("openai", "m", base_url=srv.url + "/v1", verbose=True)
    loud.complete("k", {}, "SECRET-SYSTEM", "SECRET-USER")
    err = capsys.readouterr().err
    assert "SECRET-USER" in err and KEY not in err


def test_configuration_errors(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("AZURE_OPENAI_ENDPOINT", raising=False)
    with pytest.raises(UsageError, match="ANTHROPIC_API_KEY"):
        agents.make_backend("anthropic", model="m")
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    with pytest.raises(UsageError, match="--model"):
        agents.make_backend("anthropic")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", KEY)
    with pytest.raises(UsageError, match="base-url"):
        backend("azure", model="d")
    with pytest.raises(UsageError, match="agent-cmd"):
        agents.make_backend("cmd")
    with pytest.raises(UsageError, match="https"):
        agents.make_backend("anthropic", model="m", base_url="ftp://x")
    assert agents.make_backend("none") is None


def test_cmd_backend_roundtrip_timeout_and_failure(tmp_path):
    echo = tmp_path / "echo.py"
    echo.write_text(
        "import json, sys\nreq = json.load(sys.stdin)\n"
        "print(json.dumps({'replacement': req['kind'] + ':' + req['task']['x'], 'tokens': 5}))\n"
    )
    b = agents.CmdBackend(f"{sys.executable} {echo}")
    done = b.complete("function-body", {"x": "42"}, "SYS", "USER")
    assert agents.parse_patch(done.text) == "function-body:42" and done.tokens == 5
    slow = tmp_path / "slow.py"
    slow.write_text("import time; time.sleep(30)")
    with pytest.raises(agents.BackendError, match="timed out"):
        agents.CmdBackend(f"{sys.executable} {slow}", timeout=0.3).complete("k", {}, "S", "U")
    boom = tmp_path / "boom.py"
    boom.write_text("import sys; sys.stderr.write('nope'); sys.exit(3)")
    with pytest.raises(agents.BackendError, match="exited 3"):
        agents.CmdBackend(f"{sys.executable} {boom}").complete("k", {}, "S", "U")
    with pytest.raises(agents.BackendError, match="cannot run"):
        agents.CmdBackend("definitely-not-a-command-xyz").complete("k", {}, "S", "U")
