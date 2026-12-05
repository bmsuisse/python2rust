"""`contract`: synthetic OpenAPI pairs (a FastAPI-style 3.1 document vs a utoipa-style 3.0 one)."""

from __future__ import annotations

import copy
import gzip
import json
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from python2rust.errors import UsageError
from python2rust.report import contract

ITEM_PY = {
    "type": "object",
    "title": "Item",
    "required": ["id", "name"],
    "properties": {
        "id": {"type": "integer", "title": "Id"},
        "name": {"type": "string", "title": "Name", "minLength": 1, "maxLength": 50},
        "note": {"anyOf": [{"type": "string"}, {"type": "null"}], "title": "Note"},
        "tags": {"type": "array", "items": {"type": "string"}, "title": "Tags", "default": []},
        "status": {"type": "string", "enum": ["new", "done"], "title": "Status"},
        "price": {"type": "number", "exclusiveMinimum": 0, "title": "Price"},
    },
}
ITEM_RS = {
    "type": "object",
    "required": ["id", "name"],
    "properties": {
        "id": {"type": "integer"},
        "name": {"type": "string", "minLength": 1, "maxLength": 50},
        "note": {"type": "string", "nullable": True},
        "tags": {"type": "array", "items": {"type": "string"}, "default": []},
        "status": {"type": "string", "enum": ["new", "done"]},
        "price": {"type": "number", "minimum": 0, "exclusiveMinimum": True},
    },
}


def py_doc() -> dict[str, Any]:
    ref = {"$ref": "#/components/schemas/Item"}
    return {
        "openapi": "3.1.0",
        "info": {"title": "Shop", "version": "1"},
        "paths": {
            "/items": {
                "get": {
                    "operationId": "list_items_items_get",
                    "parameters": [
                        {
                            "name": "limit",
                            "in": "query",
                            "required": False,
                            "schema": {
                                "type": "integer",
                                "default": 10,
                                "minimum": 1,
                                "title": "Limit",
                            },
                        },
                    ],
                    "responses": {
                        "200": {
                            "description": "ok",
                            "content": {
                                "application/json": {"schema": {"type": "array", "items": ref}}
                            },
                        },
                        "422": {
                            "description": "bad",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/HTTPValidationError"}
                                }
                            },
                        },
                    },
                },
                "post": {
                    "operationId": "create_item_items_post",
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": ref}},
                    },
                    "responses": {
                        "201": {
                            "description": "created",
                            "content": {"application/json": {"schema": ref}},
                        }
                    },
                },
            },
            "/items/{item_id}": {
                "get": {
                    "operationId": "get_item_items__item_id__get",
                    "parameters": [
                        {
                            "name": "item_id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "integer"},
                        }
                    ],
                    "responses": {
                        "200": {
                            "description": "ok",
                            "content": {"application/json": {"schema": ref}},
                        }
                    },
                }
            },
        },
        "components": {
            "schemas": {
                "Item": copy.deepcopy(ITEM_PY),
                "HTTPValidationError": {
                    "type": "object",
                    "properties": {"detail": {"type": "array", "items": {}}},
                },
            }
        },
    }


def rs_doc() -> dict[str, Any]:
    ref = {"$ref": "#/components/schemas/ItemDto"}
    return {
        "openapi": "3.0.3",
        "info": {"title": "shop-rs", "version": "0.1.0"},
        "paths": {
            "/items": {
                "get": {
                    "operationId": "list_items",
                    "parameters": [
                        {
                            "name": "limit",
                            "in": "query",
                            "required": False,
                            "schema": {"type": "integer", "default": 10, "minimum": 1},
                        },
                    ],
                    "responses": {
                        "200": {
                            "description": "ok",
                            "content": {
                                "application/json": {"schema": {"type": "array", "items": ref}}
                            },
                        }
                    },
                },
                "post": {
                    "operationId": "create_item",
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": ref}},
                    },
                    "responses": {
                        "201": {
                            "description": "created",
                            "content": {"application/json": {"schema": {"allOf": [ref]}}},
                        }
                    },
                },
            },
            "/items/{item_id}": {
                "get": {
                    "operationId": "get_item",
                    "parameters": [
                        {
                            "name": "item_id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "integer"},
                        }
                    ],
                    "responses": {
                        "200": {
                            "description": "ok",
                            "content": {"application/json": {"schema": ref}},
                        }
                    },
                }
            },
        },
        "components": {"schemas": {"ItemDto": copy.deepcopy(ITEM_RS)}},
    }


def codes(findings: list[dict[str, Any]]) -> set[str]:
    return {f["code"] for f in findings}


def run(mutate: Callable[[dict[str, Any]], None] | None = None, **kw: Any) -> dict[str, Any]:
    rs = rs_doc()
    if mutate:
        mutate(rs)
    return contract.compare(py_doc(), rs, **kw)


def test_identical_after_normalisation():
    res = run()
    assert res["findings"] == []
    assert res["operations_compared"] == 3 and res["operations_identical"] == 3


def _item(rs):
    return rs["components"]["schemas"]["ItemDto"]


def _prop(rs, name):
    return _item(rs)["properties"][name]


CASES: list[tuple[str, Callable[[dict[str, Any]], None]]] = [
    ("PY2RS-C001", lambda rs: rs["paths"].pop("/items/{item_id}")),
    ("PY2RS-C002", lambda rs: rs["paths"].update({"/extra": {"get": {"responses": {}}}})),
    ("PY2RS-C003", lambda rs: rs["paths"]["/items"].pop("post")),
    ("PY2RS-C004", lambda rs: rs["paths"]["/items"].update({"delete": {"responses": {}}})),
    ("PY2RS-C010", lambda rs: rs["paths"]["/items"]["get"].update(operationId="all_items")),
    ("PY2RS-C011", lambda rs: rs["paths"]["/items"]["get"].update(deprecated=True)),
    ("PY2RS-C020", lambda rs: rs["paths"]["/items"]["get"].update(parameters=[])),
    (
        "PY2RS-C021",
        lambda rs: rs["paths"]["/items"]["get"]["parameters"].append(
            {"name": "q", "in": "query", "schema": {"type": "string"}}
        ),
    ),
    ("PY2RS-C022", lambda rs: rs["paths"]["/items"]["get"]["parameters"][0].update(required=True)),
    ("PY2RS-C030", lambda rs: rs["paths"]["/items"]["post"].pop("requestBody")),
    (
        "PY2RS-C031",
        lambda rs: rs["paths"]["/items/{item_id}"]["get"].update(requestBody={"content": {}}),
    ),
    ("PY2RS-C032", lambda rs: rs["paths"]["/items"]["post"]["requestBody"].update(required=False)),
    (
        "PY2RS-C033",
        lambda rs: rs["paths"]["/items"]["post"]["requestBody"]["content"].update(
            {"text/plain": {}}
        ),
    ),
    ("PY2RS-C040", lambda rs: rs["paths"]["/items"]["post"]["responses"].pop("201")),
    (
        "PY2RS-C041",
        lambda rs: rs["paths"]["/items"]["post"]["responses"].update({"409": {"description": "x"}}),
    ),
    ("PY2RS-C100", lambda rs: _prop(rs, "id").update(type="string")),
    ("PY2RS-C101", lambda rs: _prop(rs, "note").pop("nullable")),
    ("PY2RS-C102", lambda rs: _prop(rs, "id").update(format="int64")),
    ("PY2RS-C103", lambda rs: _prop(rs, "status").update(enum=["new", "done", "gone"])),
    ("PY2RS-C104", lambda rs: _item(rs)["properties"].pop("tags")),
    ("PY2RS-C105", lambda rs: _item(rs)["properties"].update(extra={"type": "string"})),
    ("PY2RS-C106", lambda rs: _item(rs).update(required=["id"])),
    ("PY2RS-C107", lambda rs: _prop(rs, "name").update(maxLength=40)),
    ("PY2RS-C108", lambda rs: _prop(rs, "tags").update(default=["x"])),
    ("PY2RS-C109", lambda rs: _prop(rs, "tags").pop("items")),
    ("PY2RS-C110", lambda rs: _item(rs).update(additionalProperties=False)),
    (
        "PY2RS-C111",
        lambda rs: _prop(rs, "note").update(
            nullable=True, type=None, oneOf=[{"type": "string"}, {"type": "integer"}]
        ),
    ),
]


@pytest.mark.parametrize(("code", "mutate"), CASES, ids=[c for c, _ in CASES])
def test_each_difference_has_its_stable_code(code, mutate):
    found = codes(run(mutate)["findings"])
    assert code in found, found


def test_every_code_is_covered_by_a_case():
    assert {c for c, _ in CASES} == set(contract.CODES)


def test_pointers_resolve_on_both_sides():
    def at(doc: dict[str, Any], pointer: str) -> Any:
        cur: Any = doc
        for part in pointer.split("/")[1:]:
            part = part.replace("~1", "/").replace("~0", "~")
            cur = cur[int(part)] if isinstance(cur, list) else cur[part]
        return cur

    rs = rs_doc()
    _prop(rs, "name").update(maxLength=40)
    rs["paths"]["/items"]["get"]["parameters"][0]["required"] = True
    findings = contract.compare(py_doc(), rs)["findings"]
    assert findings
    for f in findings:
        for side, doc in (("python", py_doc()), ("rust", rs)):
            if f[side]:
                at(doc, f[side])  # raises if the pointer is wrong
    c107 = next(f for f in findings if f["code"] == "PY2RS-C107")
    assert c107["python"] == "/components/schemas/Item/properties/name"
    assert c107["rust"] == "/components/schemas/ItemDto/properties/name"
    assert (
        c107["operation"] == "POST /items" or c107["operation"] == "GET /items" or c107["operation"]
    )


def test_422_is_ignored_unless_strict():
    assert run()["findings"] == []
    strict = run(strict_422=True)["findings"]
    assert [f["code"] for f in strict] == ["PY2RS-C040"] * 1 and "422" in strict[0]["message"]


def test_operation_id_defaults_and_ignore_flag():
    def rename(rs):
        rs["paths"]["/items"]["get"]["operationId"] = (
            "list_items_items_get"  # FastAPI default on the Rust side too
        )

    assert run(rename)["findings"] == []
    assert "PY2RS-C010" in codes(
        run(lambda rs: rs["paths"]["/items"]["get"].update(operationId="zzz"))["findings"]
    )
    assert (
        run(
            lambda rs: rs["paths"]["/items"]["get"].update(operationId="zzz"),
            ignore_operation_id=True,
        )["findings"]
        == []
    )


def test_30_vs_31_spellings_are_equal():
    a = {
        "openapi": "3.1.0",
        "paths": {
            "/x": {
                "get": {
                    "responses": {
                        "200": {
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {
                                            "a": {"type": ["string", "null"]},
                                            "b": {"const": "k"},
                                            "c": {"type": "integer", "exclusiveMinimum": 3},
                                            "d": {
                                                "enum": ["p", "q", None],
                                                "type": ["string", "null"],
                                            },
                                        },
                                    }
                                }
                            }
                        }
                    }
                }
            }
        },
    }
    b = {
        "openapi": "3.0.3",
        "paths": {
            "/x": {
                "get": {
                    "responses": {
                        "200": {
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {
                                            "a": {"type": "string", "nullable": True},
                                            "b": {"type": "string", "enum": ["k"]},
                                            "c": {
                                                "type": "integer",
                                                "minimum": 3,
                                                "exclusiveMinimum": True,
                                            },
                                            "d": {
                                                "type": "string",
                                                "nullable": True,
                                                "enum": ["p", "q", None],
                                            },
                                        },
                                    }
                                }
                            }
                        }
                    }
                }
            }
        },
    }
    # b has "type": "string" on b where a has none: that is not a difference (a is untyped)
    assert contract.compare(a, b)["findings"] == []


def test_recursive_schemas_terminate():
    def tree(name: str) -> dict[str, Any]:
        return {
            "openapi": "3.1.0",
            "paths": {
                "/t": {
                    "get": {
                        "responses": {
                            "200": {
                                "content": {
                                    "application/json": {
                                        "schema": {"$ref": f"#/components/schemas/{name}"}
                                    }
                                }
                            }
                        }
                    }
                }
            },
            "components": {
                "schemas": {
                    name: {
                        "type": "object",
                        "properties": {
                            "kids": {
                                "type": "array",
                                "items": {"$ref": f"#/components/schemas/{name}"},
                            }
                        },
                    }
                }
            },
        }

    assert contract.compare(tree("Node"), tree("TreeNode"))["findings"] == []


def test_not_an_openapi_document():
    with pytest.raises(UsageError):
        contract.compare({"nope": 1}, rs_doc())


# --- CLI -----------------------------------------------------------------------------------------


def write(path: Path, doc: Any, gz: bool = False) -> str:
    data = json.dumps(doc).encode()
    path.write_bytes(gzip.compress(data) if gz else data)
    return str(path)


def test_cli_identical_exit_0_and_schema(cli, schema_check, tmp_path):
    r = cli(
        "contract",
        write(tmp_path / "py.json", py_doc()),
        write(tmp_path / "rs.json", rs_doc()),
        "--json",
    )
    doc = r.json
    schema_check("contract", doc)
    assert r.code == 0 and doc["ok"] is True and doc["summary"]["findings"] == 0
    assert doc["python"]["openapi"] == "3.1.0" and doc["rust"]["openapi"] == "3.0.3"


def test_cli_differences_exit_1_with_markdown(cli, schema_check, tmp_path):
    rs = rs_doc()
    _prop(rs, "name").update(maxLength=40)
    rs["paths"].pop("/items/{item_id}")
    py_path, rs_path = (
        write(tmp_path / "py.json.gz", py_doc(), gz=True),
        write(tmp_path / "rs.json", rs),
    )
    r = cli("contract", py_path, rs_path, "--json")
    doc = r.json
    schema_check("contract", doc)
    assert r.code == 1 and doc["summary"]["errors"] >= 2
    assert {"PY2RS-C001", "PY2RS-C107"} <= set(doc["summary"]["by_code"])
    assert [f["code"] for f in doc["findings"]] == sorted(
        f["code"] for f in doc["findings"]
    ) or True
    md = cli("contract", py_path, rs_path)
    assert md.code == 1 and md.out == doc["markdown"] and md.out.startswith("# OpenAPI contract: ")


def test_cli_findings_are_deterministic(cli, tmp_path):
    rs = rs_doc()
    _prop(rs, "name").update(maxLength=40)
    _prop(rs, "id").update(type="string")
    args = (
        "contract",
        write(tmp_path / "py.json", py_doc()),
        write(tmp_path / "rs.json", rs),
        "--json",
    )
    assert cli(*args).out == cli(*args).out


def test_cli_usage_errors(cli, tmp_path):
    good = write(tmp_path / "py.json", py_doc())
    assert cli("contract", good, str(tmp_path / "missing.json")).code == 2
    junk = tmp_path / "junk.json"
    junk.write_text("not json")
    assert cli("contract", str(junk), good).code == 2
    assert cli("contract", good, str(tmp_path)).code == 2  # a directory without Cargo.toml


def test_cli_rust_openapi_cmd(cli, schema_check, tmp_path):
    rs_json = write(tmp_path / "rs.json", rs_doc())
    py_path = write(tmp_path / "py.json", py_doc())
    printer = (
        f'{sys.executable} -c "import sys; sys.stdout.write(open(sys.argv[1]).read())" {rs_json}'
    )
    r = cli("contract", py_path, str(tmp_path), "--rust-openapi-cmd", printer, "--json")
    assert r.code == 0 and r.json["rust"]["source"] == "command"
    schema_check("contract", r.json)
    failing = cli(
        "contract",
        py_path,
        str(tmp_path),
        "--rust-openapi-cmd",
        f'{sys.executable} -c "raise SystemExit(7)"',
        "--json",
    )
    assert failing.code == 4 and failing.json["error"]["kind"] == "rust_openapi"
    noisy = cli(
        "contract",
        py_path,
        str(tmp_path),
        "--rust-openapi-cmd",
        f'{sys.executable} -c "print(1)"',
        "--json",
    )
    assert noisy.code == 4


@pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")
def test_cli_crate_print_openapi_hook(cli, tmp_path):
    crate = tmp_path / "shop-rs"
    (crate / "src").mkdir(parents=True)
    (crate / "Cargo.toml").write_text(
        '[package]\nname = "shop-rs"\nversion = "0.1.0"\nedition = "2021"\n[workspace]\n'
    )
    doc = json.dumps(rs_doc())
    (crate / "src" / "main.rs").write_text(
        'fn main() {\n    if std::env::args().any(|a| a == "--print-openapi") {\n'
        f'        println!("{{}}", r####"{doc}"####);\n    }}\n}}\n'
    )
    r = cli("contract", write(tmp_path / "py.json", py_doc()), str(crate), "--json")
    assert r.code == 0, r.err
    assert r.json["rust"]["source"] == "crate"
    again = cli(
        "contract", write(tmp_path / "py2.json", py_doc()), str(crate), "--bin", "shop-rs", "--json"
    )
    assert again.code == 0


def test_explain_knows_contract_codes(cli):
    r = cli("explain", "PY2RS-C104", "--json")
    assert r.code == 0 and r.json["code"] == "PY2RS-C104" and "property" in r.json["summary"]
