"""Confine the cargo run that compiles Rust a model submitted (MCP): no network, reads limited.

Scanning submitted Rust for `include_str!` and friends (`agent.patches.host_access_violations`) is a
deny-list and keeps leaking: aliases, macros and attributes find ways around it. This module is the
boundary that does not depend on what the Rust says. The compile (rustc, and the build scripts and
proc-macros of vetted dependencies) runs under an OS sandbox that

* has no network,
* may read only the scratch crate, cargo's download caches (`registry/`, `git/`), the toolchain
  (rustup `toolchains/`, the rustc sysroot), the target dir, vetted path dependencies and system
  libraries; never the rest of the cargo home (`credentials.toml`, `config.toml`), host
  configuration (`/etc`) or the server root,
* may write only the scratch crate and the target dir (and the temp dirs the linker needs),
* sees a scrubbed environment and a private, empty CARGO_HOME.

macOS uses `sandbox-exec` with a generated profile; Linux uses `bwrap` (bubblewrap). `unshare -n`
alone is not enough (it has no file confinement), so it does not count. Without a tool nothing
runs unless the caller opts out explicitly (`--allow-unsandboxed-compile`).
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import hashlib
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Generator, Iterable
from pathlib import Path

from python2rust.errors import UsageError

MISSING = (
    "no compile sandbox is available on this machine (needs `sandbox-exec` on macOS or `bwrap` on "
    "Linux), so Rust submitted through MCP is NOT compiled: cargo would run it unconfined, and a "
    "compile can read host files. Install bubblewrap, or start the server with "
    "--allow-unsandboxed-compile to accept that risk"
)

MISSING_CLI = (
    "no compile sandbox is available on this machine (needs `sandbox-exec` on macOS or `bwrap` on "
    "Linux), so the Rust this command compiles would run unconfined: cargo, build scripts and "
    "proc-macros can read host files and use the network. Install bubblewrap, or pass "
    "--allow-unsandboxed-compile (or set PYTHON2RUST_ALLOW_UNSANDBOXED_COMPILE=1) to accept that risk"
)
UNSANDBOXED_ENV = "PYTHON2RUST_ALLOW_UNSANDBOXED_COMPILE"

_ENV_KEEP = re.compile(
    r"(?:PATH|HOME|USER|LOGNAME|LANG|LC_[A-Z]+|TMPDIR|TEMP|TMP|SDKROOT|DEVELOPER_DIR|"
    r"MACOSX_DEPLOYMENT_TARGET|CC|CXX|AR|CFLAGS|LDFLAGS|XDG_CACHE_HOME|XDG_CONFIG_HOME|"
    r"CARGO_[A-Z_]+|RUST[A-Z_]*)"
)
# never forward a credential even when its name matches a keep rule
_ENV_DROP = re.compile(r"TOKEN|SECRET|PASSWORD|CREDENTIAL|_KEY|REGISTRY|PROXY|_AUTH", re.I)

_active: contextvars.ContextVar[bool] = contextvars.ContextVar("p2r_compile_sandbox", default=False)
# The CLI's switch: None = not configured (library use), False = every compile is sandboxed,
# True = sandbox when a tool exists, otherwise compile unconfined after a loud warning.
_cli_unsandboxed_ok: bool | None = None
_warned = False


@functools.lru_cache(maxsize=8)
def _works(tool: str) -> bool:
    """Whether `tool` can actually confine a process here. Present is not enough: bwrap fails
    where unprivileged user namespaces are off (some CI images, containers), and sandbox-exec
    fails when already running inside a sandbox. One probe per process."""
    true = shutil.which("true") or "/usr/bin/true"
    if sys.platform == "darwin":
        argv = [tool, "-p", "(version 1)(allow default)", true]
    else:
        argv = [tool, "--unshare-net", "--ro-bind", "/", "/", "--dev", "/dev", true]
    try:
        return subprocess.run(argv, capture_output=True, timeout=30).returncode == 0
    except OSError, subprocess.SubprocessError:
        return False


def find() -> str | None:
    """Path of the sandbox tool for this OS if it exists and works, else None."""
    if sys.platform == "darwin":
        tool = shutil.which("sandbox-exec")
    else:
        tool = shutil.which("bwrap") if sys.platform.startswith("linux") else None
    return tool if tool and _works(tool) else None


def confined() -> bool:
    """True inside `confine()`: cargo runs started by this thread must be sandboxed."""
    return _active.get()


def configure_cli(allow_unsandboxed: bool = False) -> None:
    """Make every cargo run of this process sandboxed (`check.run_cargo`, `run_in_crate`, and so
    the ladder, apply, port and done which call them). Without a sandbox tool a run refuses, unless
    `allow_unsandboxed` (`--allow-unsandboxed-compile`, or PYTHON2RUST_ALLOW_UNSANDBOXED_COMPILE=1),
    which warns loudly and compiles unconfined. Nothing is checked until cargo is about to start,
    so commands that do not compile are unaffected."""
    global _cli_unsandboxed_ok, _warned
    _cli_unsandboxed_ok = allow_unsandboxed or os.environ.get(UNSANDBOXED_ENV) == "1"
    _warned = False


def reset_cli() -> None:
    """Forget `configure_cli` (tests)."""
    global _cli_unsandboxed_ok
    _cli_unsandboxed_ok = None


def resolve(explicit: bool = False) -> bool:
    """True when the cargo run about to start must run in the sandbox (the caller wraps it).

    `explicit` or `confine()` demand it and refuse without a tool (UsageError); the CLI policy
    (`configure_cli`) demands it too but may be told to compile unconfined, with a warning."""
    global _warned
    demanded = explicit or confined()
    if not demanded and _cli_unsandboxed_ok is None:
        return False
    if find() is not None:
        return True
    if demanded:
        raise UsageError(MISSING)
    if not _cli_unsandboxed_ok:
        raise UsageError(MISSING_CLI)
    if not _warned:
        _warned = True
        print(
            "WARNING: compiling WITHOUT an OS sandbox (--allow-unsandboxed-compile): the Rust, its "
            "build scripts and proc-macros run with your full file and network access.",
            file=sys.stderr,
        )
    return False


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


def scrubbed_env(
    tmpdir: str | Path | None = None, cargo_home_dir: str | Path | None = None
) -> list[str]:
    """`NAME=value` pairs of the environment the sandboxed cargo may see (no credentials).

    `tmpdir` replaces TMPDIR so temp files land in the scratch dir, the only writable place;
    `cargo_home_dir` replaces CARGO_HOME (see `private_cargo_home`)."""
    env = {
        k: v for k, v in os.environ.items() if _ENV_KEEP.fullmatch(k) and not _ENV_DROP.search(k)
    }
    if tmpdir is not None:
        env["TMPDIR"] = str(tmpdir)
    if cargo_home_dir is not None:
        env["CARGO_HOME"] = str(cargo_home_dir)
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


# What a compile needs to read, as narrowly as it can be listed: system libraries and linkers, the
# dynamic loader cache, the C toolchain (Command Line Tools / Xcode, Homebrew prefixes). Not the
# whole of /Library, /private/etc, /opt/homebrew or /private/var/db, which hold keychains, host
# configuration and credentials.
_SYSTEM_READ = (
    "/usr", "/System", "/bin", "/sbin", "/dev",
    "/Library/Developer", "/Library/Frameworks", "/Library/Apple",
    "/private/var/db/dyld", "/private/var/db/timezone", "/private/var/db/xcode_select_link",
    "/private/etc/ssl",
    "/opt/homebrew/bin", "/opt/homebrew/sbin", "/opt/homebrew/lib", "/opt/homebrew/opt",
    "/opt/homebrew/Cellar", "/opt/homebrew/include", "/opt/homebrew/share",
)  # fmt: skip
_XCODE_APPS = r"^/Applications/Xcode[^/]*\.app(/|$)"


@functools.lru_cache(maxsize=4)
def _sysroot(rustc: str) -> str | None:
    try:
        out = subprocess.run(
            [rustc, "--print", "sysroot"], capture_output=True, text=True, timeout=30
        ).stdout.strip()
    except OSError, subprocess.SubprocessError:
        return None
    return out or None


def toolchain_dirs() -> list[Path]:
    """Directories holding the Rust toolchain: rustup's `toolchains/` and the active rustc's sysroot
    (which is elsewhere for a distro or Homebrew install)."""
    dirs = [rustup_home() / "toolchains"]
    if (rustc := shutil.which("rustc")) and (root := _sysroot(rustc)):
        dirs.append(Path(root))
    return dirs


def cargo_reads() -> list[Path]:
    """What the sandbox may read of the real cargo home: downloaded sources (`registry/`, `git/`)
    and the rustup proxies in `bin/`. Not `credentials.toml`, `config.toml`, tokens or the rest."""
    home = cargo_home()
    return [home / "registry", home / "git", home / "bin"]


_LOCK_FILES = (".package-cache", ".package-cache-mutate", ".global-cache")


def private_cargo_home() -> Path:
    """The CARGO_HOME the sandboxed cargo sees: a small per-user directory (so no host
    `config.toml` or `credentials.toml` is loaded) whose `registry` and `git` are links to the real,
    read-only download caches, plus cargo's three lock/cache files (the only writable things in it).

    The path is stable on purpose: cargo hashes the path of registry sources into its fingerprints,
    so a fresh directory per run would recompile every dependency every time. Created and repaired
    here, outside the sandbox, which cannot change the links."""
    real = cargo_home()
    root = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "python2rust"
    home = root / "sandbox-cargo-home" / hashlib.sha256(str(real).encode()).hexdigest()[:12]
    home.mkdir(parents=True, exist_ok=True)
    for name in ("registry", "git"):
        link = home / name
        if link.is_symlink() and Path(os.readlink(link)) != real / name:
            link.unlink()
        if not link.is_symlink() and (real / name).is_dir():
            link.symlink_to(real / name, target_is_directory=True)
    for name in _LOCK_FILES:
        (home / name).touch(exist_ok=True)
    return home


def _read_files() -> list[Path]:
    """Single files that are readable although their directory is not: the rustup proxy's
    settings (which toolchain is the default)."""
    return [rustup_home() / "settings.toml"]


def _write_files(home: Path) -> list[Path]:
    return [home / name for name in _LOCK_FILES]


def darwin_profile(scratch: Path, allow_read: Iterable[Path], allow_write: Iterable[Path]) -> str:
    """The sandbox-exec profile: everything allowed, then network, reads and writes taken away.

    Later rules win in SBPL, so each `deny` is followed by the few `allow`s that restore access.
    Metadata (stat) stays readable so path lookups work; file contents and directory listings do not.
    """
    home = private_cargo_home()
    reads = [*_SYSTEM_READ, scratch, home, *cargo_reads(), *toolchain_dirs()]
    reads += [*allow_read, *allow_write, *_darwin_dirs()]
    writes = [scratch, *allow_write, *_darwin_dirs()]
    lines = [
        "(version 1)",
        "(allow default)",
        "(deny network*)",
        '(deny file-read-data (subpath "/"))',
        *(f"(allow file-read-data (subpath {_sbpl(p)}))" for p in reads),
        f'(allow file-read-data (regex #"{_XCODE_APPS}"))',
        *(f"(allow file-read-data (literal {_sbpl(p)}))" for p in _read_files()),
        '(allow file-read-data (literal "/"))',
        '(deny file-write* (subpath "/"))',
        *(f"(allow file-write* (subpath {_sbpl(p)}))" for p in writes),
        '(allow file-write* (subpath "/dev"))',
        *(f"(allow file-write* (literal {_sbpl(p)}))" for p in _write_files(home)),
    ]
    return "\n".join(lines) + "\n"


def _bwrap_args(
    scratch: Path, allow_read: Iterable[Path], allow_write: Iterable[Path], env: Iterable[str]
) -> list[str]:
    """bubblewrap arguments: no network, own pid/ipc/uts namespaces and session (no TIOCSTI into
    the caller's terminal), an empty environment plus `env`, and read-only binds of only the
    system libraries, the toolchain and the cargo download caches."""
    args = ["--die-with-parent", "--new-session", "--unshare-net", "--unshare-pid"]
    args += ["--unshare-ipc", "--unshare-uts", "--clearenv"]
    for pair in env:
        name, _, value = pair.partition("=")
        args += ["--setenv", name, value]
    for p in ("/usr", "/lib", "/lib64", "/bin", "/sbin", "/etc/alternatives", "/etc/ld.so.cache"):
        args += ["--ro-bind-try", p, p]
    args += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    home = private_cargo_home()
    for p in (home, *cargo_reads(), *toolchain_dirs(), *_read_files(), *allow_read):
        args += ["--ro-bind-try", str(p), str(p)]
    for p in (scratch, *allow_write, *_write_files(home)):
        args += ["--bind", str(p), str(p)]
    # The namespace root and /tmp provide mount points, while the explicit child binds remain writable.
    return [*args, "--remount-ro", "/tmp", "--remount-ro", "/", "--chdir", str(scratch)]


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
    env = scrubbed_env(tmpdir, private_cargo_home())
    if sys.platform == "darwin":
        return [
            "/usr/bin/env",
            "-i",
            *env,
            tool,
            "-p",
            darwin_profile(scratch_p, read, write),
            *argv,
        ]
    # The rustup shim may initialize state even when the toolchain is already installed.
    # Enter through that toolchain's real binaries, keeping rustup's host state read-only.
    if (
        Path(argv[0]).name == "cargo"
        and (rustc := shutil.which("rustc"))
        and (root := _sysroot(rustc))
    ):
        bin_dir = Path(root) / "bin"
        cargo = bin_dir / "cargo"
        if cargo.is_file():
            argv = [str(cargo), *argv[1:]]
            read.append(bin_dir.parent)
            path = os.defpath
            for entry in env:
                if entry.startswith("PATH="):
                    path = entry.removeprefix("PATH=")
                    break
            env = [entry for entry in env if not entry.startswith("PATH=")]
            env.append(f"PATH={bin_dir}{os.pathsep}{path}")
    # The tool executables can live outside the cargo home used for registry storage.
    for name in (argv[0], "rustc", "rustdoc", "cargo-clippy", "clippy-driver"):
        if executable := shutil.which(name):
            read.append(Path(executable))
    return ["/usr/bin/env", "-i", tool, *_bwrap_args(scratch_p, read, write, env), *argv]
