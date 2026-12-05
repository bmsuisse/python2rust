"""Confine the cargo run that compiles Rust a model submitted (MCP): no network, reads limited.

Scanning submitted Rust for `include_str!` and friends (`agent.patches.host_access_violations`) is a
deny-list and keeps leaking: aliases, macros and attributes find ways around it. This module is the
boundary that does not depend on what the Rust says. The compile (rustc, and the build scripts and
proc-macros of vetted dependencies) runs under an OS sandbox that

* has no network,
* may read only the scratch crate, the allow-listed paths (cargo and rustup homes, the target dir,
  vetted path dependencies) and system libraries / toolchain locations,
* may write only the scratch crate and the target dir (and the temp dirs the linker needs),
* sees a scrubbed environment.

macOS uses `sandbox-exec` with a generated profile; Linux uses `bwrap` (bubblewrap). `unshare -n`
alone is not enough (it has no file confinement), so it does not count. Without a tool nothing
runs unless the caller opts out explicitly (`--allow-unsandboxed-compile`).
"""

from __future__ import annotations

import contextlib
import contextvars
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Generator, Iterable
from pathlib import Path

MISSING = (
    "no compile sandbox is available on this machine (needs `sandbox-exec` on macOS or `bwrap` on "
    "Linux), so Rust submitted through MCP is NOT compiled: cargo would run it unconfined, and a "
    "compile can read host files. Install bubblewrap, or start the server with "
    "--allow-unsandboxed-compile to accept that risk"
)

_ENV_KEEP = re.compile(
    r"(?:PATH|HOME|USER|LOGNAME|LANG|LC_[A-Z]+|TMPDIR|TEMP|TMP|SDKROOT|DEVELOPER_DIR|"
    r"MACOSX_DEPLOYMENT_TARGET|CC|CXX|AR|CFLAGS|LDFLAGS|XDG_CACHE_HOME|XDG_CONFIG_HOME|"
    r"CARGO_[A-Z_]+|RUST[A-Z_]*|PYTHON2RUST_[A-Z_]+)"
)
# never forward a credential even when its name matches a keep rule
_ENV_DROP = re.compile(r"TOKEN|SECRET|PASSWORD|CREDENTIAL|_KEY|REGISTRY", re.I)

_active: contextvars.ContextVar[bool] = contextvars.ContextVar("p2r_compile_sandbox", default=False)


def find() -> str | None:
    """Path of the sandbox tool for this OS, or None. Looked up on every call."""
    if sys.platform == "darwin":
        return shutil.which("sandbox-exec")
    return shutil.which("bwrap") if sys.platform.startswith("linux") else None


def confined() -> bool:
    """True inside `confine()`: cargo runs started by this thread must be sandboxed."""
    return _active.get()


@contextlib.contextmanager
def confine() -> Generator[None]:
    """Make every `check.run_cargo` in this context run sandboxed (or refuse when it cannot)."""
    token = _active.set(True)
    try:
        yield
    finally:
        _active.reset(token)


def cargo_home() -> Path:
    return Path(os.environ.get("CARGO_HOME") or Path.home() / ".cargo")


def rustup_home() -> Path:
    return Path(os.environ.get("RUSTUP_HOME") or Path.home() / ".rustup")


def scrubbed_env(tmpdir: str | Path | None = None) -> list[str]:
    """`NAME=value` pairs of the environment the sandboxed cargo may see (no credentials).

    `tmpdir` replaces TMPDIR so temp files land in the scratch dir, the only writable place."""
    env = {
        k: v for k, v in os.environ.items() if _ENV_KEEP.fullmatch(k) and not _ENV_DROP.search(k)
    }
    if tmpdir is not None:
        env["TMPDIR"] = str(tmpdir)
    return [f"{k}={v}" for k, v in env.items()]


def _sbpl(s: str | Path) -> str:
    return '"' + os.path.realpath(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _darwin_dirs() -> list[str]:
    """The per-user cache dir the Apple toolchain shims (xcrun) use."""
    try:
        out = subprocess.run(
            ["/usr/bin/getconf", "DARWIN_USER_CACHE_DIR"], capture_output=True, text=True, timeout=5
        ).stdout.strip()
    except OSError, subprocess.SubprocessError:
        return []
    return [out] if out else []


_SYSTEM_READ = (
    "/usr", "/System", "/Library", "/bin", "/sbin", "/Applications", "/opt/homebrew",
    "/private/etc", "/private/var/db", "/dev",
)  # fmt: skip


def darwin_profile(scratch: Path, allow_read: Iterable[Path], allow_write: Iterable[Path]) -> str:
    """The sandbox-exec profile: everything allowed, then network, reads and writes taken away.

    Later rules win in SBPL, so each `deny` is followed by the few `allow`s that restore access.
    Metadata (stat) stays readable so path lookups work; file contents and directory listings do not.
    """
    reads = [*_SYSTEM_READ, scratch, cargo_home(), rustup_home(), *allow_read, *allow_write]
    reads += _darwin_dirs()
    writes = [scratch, *allow_write, *_darwin_dirs()]
    lines = [
        "(version 1)",
        "(allow default)",
        "(deny network*)",
        '(deny file-read-data (subpath "/"))',
        *(f"(allow file-read-data (subpath {_sbpl(p)}))" for p in reads),
        '(allow file-read-data (literal "/"))',
        '(deny file-write* (subpath "/"))',
        *(f"(allow file-write* (subpath {_sbpl(p)}))" for p in writes),
        '(allow file-write* (subpath "/dev"))',
        f"(allow file-write* (literal {_sbpl(cargo_home() / '.package-cache')}))",
        f"(allow file-write* (literal {_sbpl(cargo_home() / '.package-cache-mutate')}))",
    ]
    return "\n".join(lines) + "\n"


def _bwrap_args(
    scratch: Path, allow_read: Iterable[Path], allow_write: Iterable[Path]
) -> list[str]:
    args = ["--die-with-parent", "--unshare-net", "--unshare-pid", "--unshare-ipc", "--unshare-uts"]
    for p in ("/usr", "/lib", "/lib64", "/bin", "/sbin", "/etc/alternatives", "/etc/ld.so.cache"):
        args += ["--ro-bind-try", p, p]
    args += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for p in (cargo_home(), rustup_home(), *allow_read):
        args += ["--ro-bind-try", str(p), str(p)]
    for p in (scratch, *allow_write):
        args += ["--bind", str(p), str(p)]
    return [*args, "--chdir", str(scratch)]


def wrap(
    argv: list[str],
    scratch: str | Path,
    *,
    allow_read: Iterable[str | Path] = (),
    allow_write: Iterable[str | Path] = (),
    tool: str | None = None,
) -> list[str]:
    """`argv` run inside the sandbox. `scratch` is the throwaway crate dir (read + write);
    `allow_read` are extra read-only paths, `allow_write` extra writable ones (the target dir).
    Raises RuntimeError when no sandbox tool exists (callers check `find()` first)."""
    tool = tool or find()
    if tool is None:
        raise RuntimeError(MISSING)
    scratch_p = Path(scratch)
    read = [Path(p) for p in allow_read]
    write = [Path(p) for p in allow_write]
    tmpdir = scratch_p / ".tmp"
    tmpdir.mkdir(parents=True, exist_ok=True)
    env = ["/usr/bin/env", "-i", *scrubbed_env(tmpdir)]
    if sys.platform == "darwin":
        return [*env, tool, "-p", darwin_profile(scratch_p, read, write), *argv]
    return [*env, tool, *_bwrap_args(scratch_p, read, write), *argv]
