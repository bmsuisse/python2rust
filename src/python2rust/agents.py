"""Agent backends shared by `port` (repairing Rust) and the equivalence judge.

A backend turns one request into text. Nothing leaves the machine unless the user chose a backend
explicitly (`--agent cmd|anthropic|openai|azure`); the default is no backend. Standard library only:

* `cmd`: any command (`--agent-cmd "claude -p"`). It receives ONE JSON object on stdin
  (`{"kind", "task", "system", "user", "prompt"}`; `prompt` is system + user as plain text, which is
  what chat CLIs read) and prints the answer on stdout: JSON for the documented contracts, or free
  text containing a fenced block, which `parse_*` tolerate.
* `anthropic`: the Messages API (`ANTHROPIC_API_KEY`, `--base-url` / `ANTHROPIC_BASE_URL`).
* `openai`: any OpenAI-compatible endpoint, chat completions or responses (`OPENAI_API_KEY`,
  `--base-url` / `OPENAI_BASE_URL`, `--openai-api chat|responses`).
* `azure`: an Azure-style OpenAI deployment; `--base-url` is the full endpoint URL
  (`AZURE_OPENAI_API_KEY` is sent as `api-key`).

Keys come from the environment only and are never logged or put in errors. Prompts are printed only
with `--verbose`. Timeouts and bounded retries (429 / 5xx / network) apply to the HTTP backends.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol

from python2rust.errors import UsageError

BACKENDS = ("none", "cmd", "anthropic", "openai", "azure")
ANTHROPIC_VERSION = "2023-06-01"


@dataclass
class Completion:
    text: str
    tokens: int = 0


class Backend(Protocol):
    name: str

    def complete(
        self,
        kind: str,
        payload: dict[str, Any],
        system: str,
        user: str,
        *,
        temperature: float = 0.0,
        max_tokens: int = 4096,
    ) -> Completion: ...


class BackendError(Exception):
    """A backend call failed (after retries); the message never contains a key."""


# --- output parsing -----------------------------------------------------------------------------

_FENCE = re.compile(r"```[A-Za-z0-9_+-]*[ \t]*\n(.*?)```", re.S)


def extract_code(text: str) -> str:
    """The first fenced code block of `text`, else `text` itself (stripped)."""
    m = _FENCE.search(text)
    return (m.group(1) if m else text).strip("\n")


def extract_json_object(text: str) -> dict[str, Any] | None:
    """The first JSON object in `text` (bare, fenced, or embedded in prose), else None."""
    candidates = [text.strip(), *(m.group(1) for m in _FENCE.finditer(text))]
    for cand in candidates:
        try:
            data = json.loads(cand)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", text):
        try:
            data, _ = dec.raw_decode(text[m.start() :])
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return None


def parse_patch(text: str) -> str | None:
    """The replacement function body from an agent answer: JSON `{"replacement"}`, else a fenced
    block, else the whole text. None when the answer is empty."""
    obj = extract_json_object(text)
    if obj is not None and isinstance(obj.get("replacement"), str):
        body = obj["replacement"]
    else:
        body = extract_code(text)
    body = extract_code(body) if body.lstrip().startswith("```") else body
    return body.strip("\n") if body.strip() else None


# --- backends -----------------------------------------------------------------------------------


class CmdBackend:
    name = "cmd"

    def __init__(self, command: str, timeout: float = 600, verbose: bool = False):
        self.argv = shlex.split(command)
        if not self.argv:
            raise UsageError("--agent-cmd is empty")
        self.timeout, self.verbose = timeout, verbose

    def complete(
        self,
        kind: str,
        payload: dict[str, Any],
        system: str,
        user: str,
        *,
        temperature: float = 0.0,
        max_tokens: int = 4096,
    ) -> Completion:
        body = {
            "schema_version": 1,
            "kind": kind,
            "task": payload,
            "system": system,
            "user": user,
            "prompt": f"{system}\n\n{user}",
        }
        if self.verbose:
            print(
                f"[agent cmd] {' '.join(self.argv)} <- {kind} ({len(user)} chars)", file=sys.stderr
            )
        try:
            proc = subprocess.run(
                self.argv,
                input=json.dumps(body),
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
        except FileNotFoundError as exc:
            raise BackendError(f"cannot run {self.argv[0]}: {exc}") from exc
        except subprocess.TimeoutExpired:
            raise BackendError(f"{self.argv[0]} timed out after {self.timeout:g}s") from None
        if proc.returncode != 0:
            tail = " ".join(proc.stderr.strip().splitlines()[-3:])
            raise BackendError(f"{self.argv[0]} exited {proc.returncode}: {tail}")
        obj = extract_json_object(proc.stdout)
        tokens = int(obj["tokens"]) if obj and isinstance(obj.get("tokens"), int) else 0
        return Completion(proc.stdout, tokens)


class HttpBackend:
    """Anthropic Messages, OpenAI-compatible chat/responses, or an Azure-style deployment."""

    def __init__(
        self,
        provider: str,
        model: str,
        *,
        base_url: str | None = None,
        openai_api: str = "chat",
        timeout: float = 120,
        retries: int = 3,
        verbose: bool = False,
        sleep: Any = time.sleep,
    ):
        if not model:
            raise UsageError(f"--model is required for --agent {provider}")
        self.name, self.provider, self.model = provider, provider, model
        self.api, self.timeout, self.retries, self.verbose, self.sleep = (
            openai_api,
            timeout,
            retries,
            verbose,
            sleep,
        )
        env = {
            "anthropic": (
                "ANTHROPIC_API_KEY",
                "ANTHROPIC_BASE_URL",
                "https://api.anthropic.com/v1",
            ),
            "openai": ("OPENAI_API_KEY", "OPENAI_BASE_URL", "https://api.openai.com/v1"),
            "azure": ("AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT", ""),
        }[provider]
        self.key = os.environ.get(env[0], "")
        if not self.key:
            raise UsageError(
                f"--agent {provider} needs the API key in the environment variable {env[0]}"
            )
        url = base_url or os.environ.get(env[1]) or env[2]
        if not url:
            raise UsageError(
                "--agent azure needs --base-url (the full endpoint URL of the deployment)"
            )
        if provider == "anthropic":
            url = url.rstrip("/") + "/messages"
        elif provider == "openai":
            url = url.rstrip("/") + (
                "/responses" if openai_api == "responses" else "/chat/completions"
            )
        if not url.startswith(("https://", "http://")):
            raise UsageError(
                "the endpoint URL must start with https:// (or http:// for a local server)"
            )
        self.url = url

    def _request(
        self, system: str, user: str, temperature: float, max_tokens: int
    ) -> urllib.request.Request:
        if self.provider == "anthropic":
            body: dict[str, Any] = {
                "model": self.model, "max_tokens": max_tokens, "temperature": temperature,
                "system": system, "messages": [{"role": "user", "content": user}],
            }  # fmt: skip
            headers = {"x-api-key": self.key, "anthropic-version": ANTHROPIC_VERSION}
        else:
            if self.provider == "openai" and self.api == "responses":
                body = {
                    "model": self.model,
                    "instructions": system,
                    "input": user,
                    "temperature": temperature,
                    "max_output_tokens": max_tokens,
                }
            else:
                body = {
                    "model": self.model, "temperature": temperature, "max_tokens": max_tokens,
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                }  # fmt: skip
            headers = (
                {"api-key": self.key}
                if self.provider == "azure"
                else {"Authorization": f"Bearer {self.key}"}
            )
        headers["Content-Type"] = "application/json"
        return urllib.request.Request(self.url, json.dumps(body).encode(), headers, method="POST")

    def _parse(self, data: dict[str, Any]) -> Completion:
        usage = data.get("usage") or {}
        if self.provider == "anthropic":
            text = "".join(
                b.get("text", "") for b in data.get("content", []) if isinstance(b, dict)
            )
            return Completion(
                text, int(usage.get("input_tokens", 0)) + int(usage.get("output_tokens", 0))
            )
        if self.provider == "openai" and self.api == "responses":
            text = data.get("output_text") or "".join(
                c.get("text", "")
                for item in data.get("output", [])
                if isinstance(item, dict)
                for c in item.get("content", [])
                if isinstance(c, dict)
            )
            return Completion(text, int(usage.get("total_tokens", 0)))
        text = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        return Completion(text, int(usage.get("total_tokens", 0)))

    def complete(
        self,
        kind: str,
        payload: dict[str, Any],
        system: str,
        user: str,
        *,
        temperature: float = 0.0,
        max_tokens: int = 4096,
    ) -> Completion:
        if self.verbose:
            print(
                f"[agent {self.provider}] {self.model} <- {kind}\n{system}\n---\n{user}",
                file=sys.stderr,
            )
        last = "unknown error"
        for attempt in range(self.retries + 1):
            req = self._request(system, user, temperature, max_tokens)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return self._parse(json.loads(resp.read()))
            except urllib.error.HTTPError as exc:
                last = f"HTTP {exc.code}"
                if exc.code not in (408, 409, 429) and exc.code < 500:
                    raise BackendError(f"{self.provider} request rejected: {last}") from None
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                last = type(exc).__name__
            except ValueError:
                raise BackendError(f"{self.provider} returned a non-JSON response") from None
            if attempt < self.retries:
                self.sleep(min(2.0**attempt, 20.0))
        raise BackendError(
            f"{self.provider} request failed after {self.retries + 1} attempts ({last})"
        )


def make_backend(
    name: str,
    *,
    command: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    openai_api: str = "chat",
    timeout: float = 600,
    verbose: bool = False,
) -> Backend | None:
    """Build the chosen backend; `none` returns None (nothing is ever sent)."""
    if name == "none":
        return None
    if name == "cmd":
        if not command:
            raise UsageError("--agent cmd needs --agent-cmd")
        return CmdBackend(command, timeout, verbose)
    if name in ("anthropic", "openai", "azure"):
        return HttpBackend(
            name,
            model or "",
            base_url=base_url,
            openai_api=openai_api,
            timeout=min(timeout, 300),
            verbose=verbose,
        )
    raise UsageError(f"unknown agent {name!r}; choose from {', '.join(BACKENDS)}")
