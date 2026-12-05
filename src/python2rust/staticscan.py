"""Static facts about one Python module, from its `ast` only. Nothing here imports or runs the code."""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

DYNAMIC_CALLS = frozenset(
    {"eval", "exec", "compile", "getattr", "setattr", "delattr", "hasattr", "__import__",
     "globals", "locals", "vars"}
)  # fmt: skip
IO_ROOTS = frozenset(
    {"os", "subprocess", "socket", "requests", "httpx", "urllib", "urllib3", "shutil", "pathlib",
     "sqlite3", "http", "smtplib", "ftplib", "tempfile", "aiohttp", "websockets", "io"}
)  # fmt: skip

_AREA_ROOTS: dict[str, frozenset[str]] = {
    "auth": frozenset({"jwt", "oauthlib", "authlib", "passlib", "bcrypt", "flask_login"}),
    "crypto": frozenset({"hashlib", "hmac", "secrets", "ssl", "cryptography", "Crypto", "nacl"}),
    "network": frozenset(
        {
            "socket",
            "requests",
            "httpx",
            "urllib",
            "urllib3",
            "aiohttp",
            "http",
            "smtplib",
            "ftplib",
            "websockets",
        }
    ),
    "subprocess": frozenset({"subprocess"}),
}
_AUTH_NAME = re.compile(r"password|passwd|api_?key|secret|bearer|jwt|oauth", re.I)
_SQL_WRITE = re.compile(
    r"\b(INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|DROP\s+TABLE|CREATE\s+TABLE)\b", re.I
)
_FILE_WRITE_ATTRS = frozenset({"write_text", "write_bytes", "unlink", "rmtree", "remove", "rename"})
_OS_SHELL = re.compile(r"^(system|popen|exec\w*|spawn\w*)$")


@dataclass
class ModuleFacts:
    lines: int = 0
    functions: int = 0
    classes: int = 0
    async_functions: int = 0
    try_blocks: int = 0
    except_handlers: int = 0
    raises: int = 0
    exception_classes: list[str] = field(default_factory=list)
    dynamic: list[str] = field(default_factory=list)
    io: list[str] = field(default_factory=list)
    areas: list[str] = field(default_factory=list)
    third_party: list[str] = field(default_factory=list)
    stdlib: list[str] = field(default_factory=list)
    imports: list[tuple[str, int, tuple[str, ...]]] = field(
        default_factory=list
    )  # (module, level, names)


def walk_code(tree: ast.AST) -> Iterator[ast.AST]:
    """Like ast.walk, but skips `if TYPE_CHECKING:` bodies (they create no runtime dependency)."""
    todo = [tree]
    while todo:
        node = todo.pop()
        yield node
        if isinstance(node, ast.If) and _is_type_checking(node.test):
            todo.extend(node.orelse)
            continue
        todo.extend(ast.iter_child_nodes(node))


def _is_type_checking(test: ast.expr) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _base_name(base: ast.expr) -> str | None:
    if isinstance(base, ast.Name):
        return base.id
    return base.attr if isinstance(base, ast.Attribute) else None


def _exception_classes(classes: list[ast.ClassDef]) -> list[str]:
    """Classes deriving (transitively, within the module) from a name ending in Error/Exception."""
    found: set[str] = set()
    changed = True
    while changed:
        changed = False
        for c in classes:
            bases = {_base_name(b) for b in c.bases} - {None}
            hit = any(
                str(b).endswith(("Error", "Exception", "Warning")) or b in found for b in bases
            )
            if hit and c.name not in found:
                found.add(c.name)
                changed = True
    return sorted(found)


def _open_writes(node: ast.Call) -> bool:
    if not (isinstance(node.func, ast.Name) and node.func.id == "open"):
        return False
    mode = node.args[1] if len(node.args) > 1 else next(
        (k.value for k in node.keywords if k.arg == "mode"), None
    )  # fmt: skip
    return (
        isinstance(mode, ast.Constant)
        and isinstance(mode.value, str)
        and any(ch in mode.value for ch in "wax+")
    )


def scan(tree: ast.Module, text: str, local_roots: frozenset[str] = frozenset()) -> ModuleFacts:
    f = ModuleFacts(lines=len(text.splitlines()))
    dynamic: set[str] = set()
    io: set[str] = set()
    areas: set[str] = set()
    third: set[str] = set()
    std: set[str] = set()
    classes: list[ast.ClassDef] = []
    stdlib = sys.stdlib_module_names

    def root_seen(name: str) -> None:
        root = name.partition(".")[0]
        if root in IO_ROOTS:
            io.add(root)
        for area, roots in _AREA_ROOTS.items():
            if root in roots:
                areas.add(area)
        if root in stdlib:
            std.add(root)
        elif root not in local_roots:
            third.add(root)

    for node in walk_code(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                f.imports.append((a.name, 0, ()))
                root_seen(a.name)
        elif isinstance(node, ast.ImportFrom):
            f.imports.append((node.module or "", node.level, tuple(a.name for a in node.names)))
            if node.level == 0 and node.module:
                root_seen(node.module)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            f.functions += 1
            f.async_functions += isinstance(node, ast.AsyncFunctionDef)
            if node.args.kwarg is not None:
                dynamic.add("**kwargs")
            if node.name in ("__getattr__", "__setattr__", "__getattribute__"):
                dynamic.add(node.name)
        elif isinstance(node, ast.ClassDef):
            f.classes += 1
            classes.append(node)
            if any(k.arg == "metaclass" for k in node.keywords):
                dynamic.add("metaclass")
        elif isinstance(node, ast.Try | ast.TryStar):
            f.try_blocks += 1
            f.except_handlers += len(node.handlers)
        elif isinstance(node, ast.Raise):
            f.raises += 1
        elif isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id in DYNAMIC_CALLS:
                dynamic.add(fn.id)
            if isinstance(fn, ast.Name) and fn.id == "open":
                io.add("open")
            if _open_writes(node):
                areas.add("file-writes")
            if isinstance(fn, ast.Attribute):
                if fn.attr in _FILE_WRITE_ATTRS:
                    areas.add("file-writes")
                if (
                    isinstance(fn.value, ast.Name)
                    and fn.value.id == "os"
                    and _OS_SHELL.match(fn.attr)
                ):
                    areas.add("subprocess")
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and _SQL_WRITE.search(node.value)
        ):
            areas.add("sql-writes")
        name = node.id if isinstance(node, ast.Name) else getattr(node, "arg", None)
        if isinstance(name, str) and _AUTH_NAME.search(name):
            areas.add("auth")
    f.exception_classes = _exception_classes(classes)
    f.dynamic, f.io = sorted(dynamic), sorted(io)
    f.areas, f.third_party, f.stdlib = sorted(areas), sorted(third), sorted(std - {"__future__"})
    return f


def facts_dict(f: ModuleFacts) -> dict[str, Any]:
    return {
        "lines": f.lines, "functions": f.functions, "classes": f.classes,
        "async_functions": f.async_functions, "try_blocks": f.try_blocks,
        "except_handlers": f.except_handlers, "raises": f.raises,
        "exception_classes": f.exception_classes, "dynamic": f.dynamic, "io": f.io,
        "areas": f.areas, "third_party": f.third_party, "stdlib": f.stdlib,
    }  # fmt: skip
