"""The ONLY module that imports and runs the user's Python (`verify --level equiv --run-python`).

It is a standalone script started as `python -I runner.py` in a child process, never imported
by the CLI. The parent talks to it in JSON lines (prefix `@@P2R `) over stdin/stdout:

    {"op": "init", "path", "extra_path", "memory_mb", "sig": {fn: {"params": [Ty], "ret": Ty}}}
    {"op": "call", "fn", "args"}            -> {"ok": value} | {"err": ClassName, "mro", "msg"}
    {"op": "model", "name", "payload"}      -> {"ok": dumped} | {"err": "reject"}

Containment (best effort, documented in docs/EQUIVALENCE.md): `-I` isolation, a scrubbed
environment (set by the parent), cwd = scratch directory, `RLIMIT_AS` where the platform honours
it, no network (socket is patched), stdin replaced by /dev/null and stdout redirected to stderr so
user prints cannot corrupt the protocol. The parent enforces the per-call timeout and kills us.
Standard library only; it must not import python2rust.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import math
import os
import sys
from typing import Any

PREFIX = "@@P2R "
_USER = "__python2rust_user__"


def _deny(*_a: object, **_k: object) -> None:
    raise OSError("network access is disabled during python2rust equivalence runs")


def _block_network() -> None:
    import socket

    for name in ("connect", "connect_ex", "sendto"):
        setattr(socket.socket, name, _deny)
    for name in ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex"):
        setattr(socket, name, _deny)


def _limit_memory(megabytes: int) -> bool:
    try:
        import resource

        limit = megabytes * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        return True
    except ImportError, ValueError, OSError:
        return False  # macOS and others do not honour it; the parent watches our RSS instead


# --- wire format --------------------------------------------------------------------------------


class _Unencodable(Exception):
    pass


def enc(v: Any) -> Any:
    if v is None or isinstance(v, bool | str):
        return v
    if isinstance(v, int):
        return int(v)
    if isinstance(v, float):
        if math.isnan(v):
            return {"$f": "nan"}
        if math.isinf(v):
            return {"$f": "inf" if v > 0 else "-inf"}
        return v
    if isinstance(v, list | tuple):
        return [enc(x) for x in v]
    if isinstance(v, dict):
        if not all(isinstance(k, str) for k in v):
            raise _Unencodable("dict with non-str keys")
        return {k: enc(x) for k, x in v.items()}
    raise _Unencodable(type(v).__name__)


def _float(w: Any) -> float:
    if isinstance(w, dict):
        return float(str(w["$f"]))
    return float(w)


def dec(ty: list, w: Any) -> Any:
    k = ty[0]
    if k == "float":
        return _float(w)
    if k == "opt":
        return None if w is None else dec(ty[1], w)
    if k == "list":
        return [dec(ty[1], x) for x in w]
    if k == "tuplev":
        return tuple(dec(ty[1], x) for x in w)
    if k == "tuple":
        return tuple(dec(t, x) for t, x in zip(ty[1], w, strict=True))
    if k == "dict":
        return {a: dec(ty[1], b) for a, b in w.items()}
    return w


def _fits(ty: list, v: Any) -> bool:
    k = ty[0]
    if k == "int":
        return type(v) is int
    if k == "float":
        return type(v) in (int, float)
    if k == "str":
        return isinstance(v, str)
    if k == "bool":
        return isinstance(v, bool)
    if k == "none":
        return v is None
    if k == "opt":
        return v is None or _fits(ty[1], v)
    if k == "list":
        return isinstance(v, list) and all(_fits(ty[1], x) for x in v)
    if k == "tuplev":
        return isinstance(v, list) and all(_fits(ty[1], x) for x in v)
    if k == "tuple":
        return isinstance(v, list) and len(v) == len(ty[1]) and all(
            _fits(t, x) for t, x in zip(ty[1], v, strict=True)
        )  # fmt: skip
    if k == "dict":
        return isinstance(v, dict) and all(_fits(ty[1], x) for x in v.values())
    return True


# --- operations ---------------------------------------------------------------------------------


class Runner:
    def __init__(self) -> None:
        self.module: object = None
        self.sig: dict[str, dict] = {}
        self.models: dict[str, dict] = {}
        self.pydantic = False

    def init(self, req: dict) -> dict:
        limited = _limit_memory(int(req["memory_mb"])) if req.get("memory_mb") else False
        _block_network()
        for p in reversed(req.get("extra_path", [])):
            if p not in sys.path:
                sys.path.insert(0, p)
        self.sig = req.get("sig", {})
        self.models = req.get("models", {})
        try:
            spec = importlib.util.spec_from_file_location(_USER, req["path"])
            if spec is None or spec.loader is None:
                return {"err": "import", "msg": f"cannot load {req['path']}"}
            mod = importlib.util.module_from_spec(spec)
            sys.modules[_USER] = mod
            spec.loader.exec_module(mod)
        except BaseException as exc:
            return {"err": "import", "kind": type(exc).__name__, "msg": str(exc)[:300]}
        self.module = mod
        missing = [f for f in self.sig if not callable(getattr(mod, f, None))]
        try:
            import pydantic  # noqa: F401

            self.pydantic = True
        except ImportError:
            self.pydantic = False
        return {
            "ok": True,
            "limits": {"as": limited},
            "missing": missing,
            "pydantic": self.pydantic,
        }

    def call(self, req: dict) -> dict:
        fn = getattr(self.module, req["fn"])
        sig = self.sig[req["fn"]]
        args = []
        try:
            args = [dec(t, a) for t, a in zip(sig["params"], req["args"], strict=True)]
            result = fn(*args)
        except BaseException as exc:
            mro = [c.__name__ for c in type(exc).__mro__ if c not in (object, BaseException)]
            reply = {"err": type(exc).__name__, "mro": mro, "msg": str(exc)[:300]}
        else:
            try:
                reply = {"ok": enc(result)}
            except _Unencodable as exc:
                return {"unencodable": str(exc)}
        try:
            if (observe := req.get("observe")) and args:
                reply["args_after"] = [enc(args[i]) for i in observe]
            return reply
        except _Unencodable as exc:
            return {"unencodable": str(exc)}

    def model(self, req: dict) -> dict:
        spec = self.models[req["name"]]
        cls = getattr(self.module, req["name"], None)
        payload = req["payload"]
        if cls is None:
            return {"err": "missing"}
        try:
            if spec["kind"] == "pydantic":
                if not self.pydantic:
                    return {"err": "no-pydantic"}
                return {"ok": enc(cls.model_validate(payload).model_dump(mode="json"))}
            return self._dataclass(cls, spec, payload)
        except _Unencodable as exc:
            return {"unencodable": str(exc)}
        except Exception:
            return {"err": "reject"}

    @staticmethod
    def _dataclass(cls: type, spec: dict, payload: object) -> dict:
        if not isinstance(payload, dict):
            return {"err": "reject"}
        kwargs = {}
        for name, ty, has_default in spec["fields"]:
            if name not in payload:
                if not has_default:
                    return {"err": "reject"}
                continue
            if not _fits(ty, payload[name]):
                return {"err": "reject"}
            kwargs[name] = dec(ty, payload[name])
        obj = cls(**kwargs)
        return {"ok": {f.name: enc(getattr(obj, f.name)) for f in dataclasses.fields(obj)}}


def main() -> None:
    proto_in = os.fdopen(os.dup(0), "r", encoding="utf-8")
    proto_out = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
    os.dup2(os.open(os.devnull, os.O_RDONLY), 0)  # user code cannot read the protocol
    os.dup2(2, 1)  # user prints go to stderr
    sys.setrecursionlimit(2000)
    runner = Runner()
    handlers = {"init": runner.init, "call": runner.call, "model": runner.model}
    for line in proto_in:
        try:
            req = json.loads(line)
            reply = handlers[req["op"]](req)
        except BaseException as exc:
            reply = {"err": "runner", "msg": f"{type(exc).__name__}: {exc}"[:300]}
        proto_out.write(PREFIX + json.dumps(reply, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
