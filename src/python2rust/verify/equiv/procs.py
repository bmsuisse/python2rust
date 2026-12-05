"""Child processes of `verify --level equiv`: the Python runner and the Rust harness.

Both speak JSON lines (replies carry the prefix `@@P2R `; anything else a child prints is ignored).
`LineProc.request` enforces the per-call timeout by killing the child; the runners restart it and
report the call as `{"__timeout__": True}` (or `__dead__` / `__memory__` / `__output__`). This
module starts the runner script as a subprocess and never imports or executes user code itself.

A child's output is read in bounded chunks: a line may not exceed `LINE_CAP` bytes and one call may
not produce more than `CALL_CAP` bytes in all (a `print!` flood without newlines would otherwise
grow the parent's memory without bound); beyond either the child is killed and the call is reported
as `{"__output__": "output limit exceeded"}`. Children run in their own session and are killed as a
process group, so processes the user's code forks do not outlive the run (best effort: a child that
starts its own session escapes).
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from python2rust.verify.equiv.harness import scratch_env

PREFIX = "@@P2R "
_PREFIX = PREFIX.encode()
LINE_CAP = 16 * 1024 * 1024  # bytes in one line, reply or not
CALL_CAP = 64 * 1024 * 1024  # bytes a child may write while one call is pending
_CHUNK = 64 * 1024
_RESTART = (
    "__timeout__",
    "__dead__",
    "__memory__",
    "__output__",
)  # replies after which a child restarts
RUNNER = Path(__file__).with_name("runner.py")


def _hook(d: dict[str, Any]) -> Any:
    if len(d) == 1 and "$f" in d and d["$f"] in ("nan", "inf", "-inf"):
        return float(d["$f"])
    return d


def parse_reply(line: str) -> dict[str, Any]:
    """One reply line -> dict (non-finite floats restored, key order kept)."""
    try:
        data = json.loads(line, object_hook=_hook)
    except ValueError:
        return {"__dead__": "garbled output"}
    return data if isinstance(data, dict) else {"__dead__": "garbled output"}


def rss_mb(pid: int) -> float | None:
    """Resident memory of a process in MiB, via `ps` (works on Linux and macOS)."""
    try:
        out = subprocess.run(
            ["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, timeout=5
        ).stdout.strip()
        return int(out) / 1024 if out else None
    except OSError, ValueError, subprocess.SubprocessError:
        return None


class LineProc:
    """A long-lived child process spoken to in JSON lines."""

    def __init__(self, argv: list[str], *, cwd: Path) -> None:
        self.proc = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=cwd, env=scratch_env(), bufsize=0, start_new_session=os.name != "nt",
        )  # fmt: skip
        self.lines: queue.Queue[str | None] = queue.Queue()
        self.received = 0  # bytes the child wrote since the pending call began
        self.flooded: str | None = None
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        """Split the child's stdout into lines without ever holding more than a capped line."""
        assert self.proc.stdout is not None
        line, skipping, length = bytearray(), False, 0  # `line` only while it can be a reply
        while True:
            try:
                chunk = self.proc.stdout.read(_CHUNK)
            except OSError, ValueError:
                break
            if not chunk:
                break
            self.received += len(chunk)
            if self.received > CALL_CAP:
                self._flood()
                break
            for piece in chunk.splitlines(keepends=True):
                done = piece.endswith(b"\n")
                length += len(piece)
                if length > LINE_CAP:
                    self._flood()
                    return
                if not skipping:
                    line += piece
                    head = bytes(line[: len(_PREFIX)])
                    skipping = not _PREFIX.startswith(head) and not head.startswith(_PREFIX)
                    if skipping:
                        line.clear()
                if done:
                    if not skipping and line.startswith(_PREFIX):
                        self.lines.put(line[len(_PREFIX) :].decode("utf-8", "replace"))
                    line, skipping, length = bytearray(), False, 0
        self.lines.put(None)

    def _flood(self) -> None:
        self.flooded = "output limit exceeded"
        self._kill_group()
        self.lines.put(None)

    def _kill_group(self) -> None:
        """SIGKILL the child and everything in its process group (what the user's code forked)."""
        if os.name != "nt":
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.proc.pid, signal.SIGKILL)
        with contextlib.suppress(ProcessLookupError):
            self.proc.kill()

    def kill(self) -> None:
        self._kill_group()
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.proc.wait(timeout=5)

    def request(
        self, obj: dict[str, Any], timeout: float, over_limit: Callable[[int], bool] | None = None
    ) -> dict[str, Any]:
        assert self.proc.stdin is not None
        if self.flooded:
            return {"__output__": self.flooded}
        self.received = 0
        try:
            self.proc.stdin.write((json.dumps(obj, allow_nan=False) + "\n").encode())
            self.proc.stdin.flush()
        except BrokenPipeError, OSError:
            return {"__dead__": self.proc.poll()}
        deadline, last_poll = time.monotonic() + timeout, 0.0
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                self.kill()
                return {"__timeout__": True}
            try:
                line = self.lines.get(timeout=min(left, 0.1))
            except queue.Empty:
                if over_limit is not None and time.monotonic() - last_poll > 0.25:
                    last_poll = time.monotonic()
                    if over_limit(self.proc.pid):
                        self.kill()
                        return {"__memory__": True}
                continue
            if line is None:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    self.proc.wait(timeout=5)
                if self.flooded:
                    return {"__output__": self.flooded}
                return {"__dead__": self.proc.returncode}
            return parse_reply(line)

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=2)
        except OSError, subprocess.TimeoutExpired:
            pass
        self.kill()  # also reaps what the child forked and left behind


class PythonRunner:
    """The user's module, imported in a child process (`python -I runner.py`)."""

    def __init__(
        self,
        path: str,
        sig: dict[str, Any],
        models: dict[str, Any],
        *,
        timeout: float,
        memory_mb: int,
        cwd: Path,
        extra_path: list[str],
    ) -> None:
        self.init_req = {
            "op": "init", "path": path, "extra_path": extra_path, "memory_mb": memory_mb,
            "sig": sig, "models": models,
        }  # fmt: skip
        self.timeout, self.memory_mb, self.cwd = timeout, memory_mb, cwd
        self.proc: LineProc | None = None
        self.info: dict[str, Any] = {}
        self.restarts = 0

    def start(self) -> dict[str, Any]:
        self.proc = LineProc([sys.executable, "-I", str(RUNNER)], cwd=self.cwd)
        self.info = self.proc.request(self.init_req, max(self.timeout, 30.0))
        return self.info

    def _over_limit(self, pid: int) -> bool:
        if self.info.get("limits", {}).get("as"):
            return False  # the kernel enforces it
        used = rss_mb(pid)
        return used is not None and used > self.memory_mb

    def _send(self, req: dict[str, Any]) -> dict[str, Any]:
        assert self.proc is not None
        reply = self.proc.request(req, self.timeout, self._over_limit)
        if any(k in reply for k in _RESTART):
            self.restarts += 1
            self.proc.kill()
            self.start()
        return reply

    def call(self, fn: str, args: list[Any], *, observe: list[int] | None = None) -> dict[str, Any]:
        return self._send({"op": "call", "fn": fn, "args": args, "observe": observe or []})

    def model(self, name: str, payload: Any) -> dict[str, Any]:
        return self._send({"op": "model", "name": name, "payload": payload})

    def close(self) -> None:
        if self.proc is not None:
            self.proc.close()


class RustRunner:
    """The compiled harness binary."""

    def __init__(self, exe: str, *, timeout: float, cwd: Path, memory_mb: int = 1024) -> None:
        self.exe, self.timeout, self.cwd, self.memory_mb = exe, timeout, cwd, memory_mb
        self.proc = LineProc([exe], cwd=cwd)

    def _over_limit(self, pid: int) -> bool:
        used = rss_mb(pid)
        return used is not None and used > self.memory_mb

    def call(self, key: str, args: list[Any]) -> dict[str, Any]:
        reply = self.proc.request({"fn": key, "args": args}, self.timeout, self._over_limit)
        if any(k in reply for k in _RESTART):
            self.proc.kill()
            self.proc = LineProc([self.exe], cwd=self.cwd)
        return reply

    def close(self) -> None:
        self.proc.close()
