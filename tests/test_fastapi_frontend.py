"""Tests for the FastAPI route frontend (`APIRouter`, `@router.*`, `Depends`, `HTTPException`)."""

from __future__ import annotations

from python2rust.core import Config, translate_source


def test_fastapi_routes_emit_utoipa_paths_and_grouped_route_table():
    src = """\
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel


class ItemIn(BaseModel):
    name: str
    qty: int


class ItemOut(BaseModel):
    id: str
    name: str


router = APIRouter(prefix="/api/items", tags=["items"])


@router.get("/{item_id}", response_model=ItemOut)
async def get_item(item_id: str, include_archived: bool = Query(False, description="include archived")) -> ItemOut:
    if item_id == "":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="item not found")
    return ItemOut(id=item_id, name="widget")


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_item(body: ItemIn, caller: str = Depends(require_auth)) -> ItemOut:
    return ItemOut(id="1", name=body.name)
"""
    res = translate_source(src, "routes/items.py", Config(profile="fastapi"))
    # No unmapped-import noise for standard FastAPI symbols and no PY2RS032 for router = APIRouter(...).
    codes = [d.code for d in res.diagnostics]
    assert "PY2RS010" not in codes
    assert "PY2RS032" not in codes
    assert "PY2RS014" not in codes

    # Both handlers carry `#[utoipa::path(...)]` with prefix-joined paths and proper responses.
    assert "#[utoipa::path(" in res.rust
    assert 'path = "/api/items/{item_id}"' in res.rust
    assert 'path = "/api/items"' in res.rust
    assert 'tag = "items"' in res.rust
    assert "status = 201" in res.rust
    assert "request_body = ItemIn" in res.rust
    assert 'security(("bearerAuth" = []))' in res.rust

    # HTTPException lowers to rt::PyError::http(404, ...).
    assert "rt::PyError::http(404" in res.rust

    # Depends(require_auth) produces a PY2RS064 TODO flagged needs_review (auth-before-422).
    dep_todos = [t for t in res.todos if t.code == "PY2RS064"]
    assert len(dep_todos) == 1
    assert dep_todos[0].needs_review is True
    assert "401/403 runs before 422" in (dep_todos[0].review_reason or "")

    # GET route emits PY2RS065 reminder about Axum implicit HEAD & one routes!() per path.
    assert "PY2RS065" in codes

    # Grouped route table keeps distinct paths in separate routes!() calls.
    assert "utoipa_axum::routes!(get_item)" in res.rust
    assert "utoipa_axum::routes!(create_item)" in res.rust
    assert "routes!(get_item, create_item)" not in res.rust


def test_fastapi_same_path_methods_group_in_one_routes_call():
    src = """\
from fastapi import APIRouter

router = APIRouter(prefix="/health")


@router.get("")
def get_health() -> str:
    return "ok"


@router.post("")
def reset_health() -> str:
    return "reset"
"""
    res = translate_source(src, "health.py", Config(profile="fastapi"))
    assert "utoipa_axum::routes!(get_health, reset_health)" in res.rust


def test_fastapi_router_level_dependencies_flag_every_route():
    src = """\
from fastapi import APIRouter, Depends

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])


@router.get("/stats")
def stats() -> int:
    return 42
"""
    res = translate_source(src, "admin.py", Config(profile="fastapi"))
    dep_todos = [t for t in res.todos if t.code == "PY2RS064"]
    assert len(dep_todos) == 1
    assert dep_todos[0].needs_review is True
    assert 'security(("bearerAuth" = []))' in res.rust
