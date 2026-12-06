"""Scaffold a clean, layered Axum + Utoipa workspace (`python2rust scaffold fastapi`).

Prevents flat-port sprawl by starting with the target structure from day one:
- Workspace `Cargo.toml` with BeautifulRust + application lint overrides (`[workspace.lints]`)
  and `clippy.toml` (tests exempt from unwrap/expect/print).
- `crates/<name>-core`: shared `ApiError` (`thiserror` + `Check` trait), `Settings::from_lookup`
  (never mutating process env in tests), HTTP-free domain logic.
- `crates/<name>-api`: thin HTTP adapter split into `main.rs` (with `--print-openapi` for `env -i`
  OpenAPI drift checks), `state.rs` (nested `FromRef` sub-states), `app.rs`, `api_docs.rs`,
  `routes/` (pure tables, one `routes!()` per distinct path), `handlers/`, `services/`, `models/`.
- Zero-debt `layers-ratchet.json` ready for `python2rust layers`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from python2rust.errors import UsageError
from python2rust.verify.lints import PROFILES, render_cargo_lints, render_clippy_toml

_NAME = re.compile(r"^[a-z][a-z0-9_-]*$")


def scaffold_fastapi(
    out_dir: Path,
    name: str,
    *,
    lint_profile: str = "application",
    force: bool = False,
) -> dict[str, Any]:
    """Write a layered Axum + Utoipa workspace skeleton into `out_dir`."""
    if not _NAME.fullmatch(name):
        raise UsageError(f"invalid crate name {name!r}: use lowercase letters, digits, '-' or '_'")
    if lint_profile not in PROFILES:
        raise UsageError(f"unknown lint profile {lint_profile!r}; allowed: {', '.join(PROFILES)}")
    out_dir = out_dir.resolve()
    if out_dir.exists() and any(out_dir.iterdir()) and not force:
        raise UsageError(f"destination {out_dir} is not empty; pass --force to overwrite")

    pkg_core = f"{name}-core"
    pkg_api = f"{name}-api"
    mod_core = pkg_core.replace("-", "_")

    files: dict[str, str] = {
        "Cargo.toml": _workspace_cargo_toml(pkg_core, lint_profile),
        "clippy.toml": render_clippy_toml(lint_profile),
        ".cargo/config.toml": '[env]\nREPO_ROOT = { value = ".", relative = true }\n',
        "layers-ratchet.json": json.dumps({"r1": {}, "r2": {}, "r4": {}}, indent=2) + "\n",
        f"crates/{pkg_core}/Cargo.toml": _core_cargo_toml(pkg_core),
        f"crates/{pkg_core}/src/lib.rs": "pub mod api_error;\npub mod settings;\n",
        f"crates/{pkg_core}/src/api_error.rs": _api_error_rs(),
        f"crates/{pkg_core}/src/settings.rs": _settings_rs(),
        f"crates/{pkg_api}/Cargo.toml": _api_cargo_toml(pkg_api, pkg_core),
        f"crates/{pkg_api}/src/main.rs": _main_rs(mod_core),
        f"crates/{pkg_api}/src/state.rs": _state_rs(mod_core),
        f"crates/{pkg_api}/src/app.rs": _app_rs(),
        f"crates/{pkg_api}/src/api_docs.rs": _api_docs_rs(name),
        f"crates/{pkg_api}/src/routes/mod.rs": _routes_mod_rs(),
        f"crates/{pkg_api}/src/handlers/mod.rs": _handlers_mod_rs(mod_core),
        f"crates/{pkg_api}/src/services/mod.rs": "// Non-HTTP domain service orchestration lives here.\n",
        f"crates/{pkg_api}/src/models/mod.rs": _models_mod_rs(),
    }

    written: list[str] = []
    for rel, content in files.items():
        dest = out_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
        written.append(rel)

    return {
        "ok": True,
        "out_dir": str(out_dir),
        "name": name,
        "lint_profile": lint_profile,
        "files": sorted(written),
    }


def _workspace_cargo_toml(pkg_core: str, lint_profile: str) -> str:
    lints = render_cargo_lints(lint_profile, workspace=True)
    return f"""[workspace]
resolver = "3"
members = ["crates/*"]

[workspace.package]
edition = "2024"
rust-version = "1.85"

[workspace.dependencies]
axum = "0.8"
{pkg_core} = {{ path = "crates/{pkg_core}" }}
serde = {{ version = "1", features = ["derive"] }}
serde_json = "1"
thiserror = "2"
tokio = {{ version = "1", features = ["macros", "net", "rt-multi-thread", "signal"] }}
tower-http = {{ version = "0.6", features = ["catch-panic", "trace"] }}
tracing = "0.1"
tracing-subscriber = {{ version = "0.3", features = ["env-filter", "fmt"] }}
utoipa = {{ version = "5", features = ["axum_extras"] }}
utoipa-axum = "0.2"

{lints}"""


def _core_cargo_toml(pkg_core: str) -> str:
    return f"""[package]
name = "{pkg_core}"
version = "0.1.0"
edition.workspace = true
rust-version.workspace = true

[lints]
workspace = true

[dependencies]
axum.workspace = true
serde.workspace = true
serde_json.workspace = true
thiserror.workspace = true
tracing.workspace = true
"""


def _api_cargo_toml(pkg_api: str, pkg_core: str) -> str:
    return f"""[package]
name = "{pkg_api}"
version = "0.1.0"
edition.workspace = true
rust-version.workspace = true

[lints]
workspace = true

[dependencies]
axum.workspace = true
{pkg_core}.workspace = true
serde.workspace = true
serde_json.workspace = true
tokio.workspace = true
tower-http.workspace = true
tracing.workspace = true
tracing-subscriber.workspace = true
utoipa.workspace = true
utoipa-axum.workspace = true
"""


def _api_error_rs() -> str:
    return """//! Unified FastAPI-compatible API error type and post-parse validation trait.

use std::{borrow::Cow, fmt::Display};

use axum::{
    Json,
    http::{HeaderValue, StatusCode, header},
    response::{IntoResponse, Response},
};
use serde::Serialize;
use serde_json::{Value, json};

/// Post-parse validation for typed request models (bounds, patterns, cross-field rules).
pub trait Check {
    fn check(&self) -> Result<(), ApiError> {
        Ok(())
    }
}

pub fn ensure(ok: bool, loc: impl Serialize, msg: impl Into<String>) -> Result<(), ApiError> {
    if ok {
        Ok(())
    } else {
        Err(ApiError::invalid(loc, msg))
    }
}

/// Unicode character-count bounds (matching Python `len(s)`).
pub fn ensure_chars(
    text: &str,
    loc: impl Serialize,
    min: usize,
    max: usize,
) -> Result<(), ApiError> {
    let count = text.chars().count();
    if count < min {
        return Err(ApiError::invalid(
            loc,
            format!("must have at least {min} characters"),
        ));
    }
    if count > max {
        return Err(ApiError::invalid(
            loc,
            format!("must have at most {max} characters"),
        ));
    }
    Ok(())
}

#[derive(Debug, thiserror::Error)]
pub enum ApiError {
    #[error("{status}: {message}")]
    Detail {
        status: StatusCode,
        message: Cow<'static, str>,
        retry_after: Option<u64>,
    },
    #[error("request validation failed")]
    Validation(Vec<Value>),
    #[error("{0}")]
    Status(StatusCode),
}

impl ApiError {
    pub fn new(status: StatusCode, message: impl Into<Cow<'static, str>>) -> Self {
        Self::Detail {
            status,
            message: message.into(),
            retry_after: None,
        }
    }

    pub fn bad_request(message: impl Into<Cow<'static, str>>) -> Self {
        Self::new(StatusCode::BAD_REQUEST, message)
    }

    pub fn unauthorized(message: impl Into<Cow<'static, str>>) -> Self {
        Self::new(StatusCode::UNAUTHORIZED, message)
    }

    pub fn forbidden(message: impl Into<Cow<'static, str>>) -> Self {
        Self::new(StatusCode::FORBIDDEN, message)
    }

    pub fn not_found(message: impl Into<Cow<'static, str>>) -> Self {
        Self::new(StatusCode::NOT_FOUND, message)
    }

    pub fn internal() -> Self {
        Self::new(StatusCode::INTERNAL_SERVER_ERROR, "internal error")
    }

    pub fn internal_logged(context: &'static str, error: impl Display) -> Self {
        tracing::error!(%error, context);
        Self::internal()
    }

    #[must_use]
    pub fn retry_after(mut self, secs: u64) -> Self {
        if let Self::Detail { retry_after, .. } = &mut self {
            *retry_after = Some(secs);
        }
        self
    }

    pub fn invalid(loc: impl Serialize, msg: impl Into<String>) -> Self {
        Self::Validation(vec![json!({
            "type": "value_error",
            "loc": loc,
            "msg": msg.into(),
        })])
    }
}

impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        match self {
            Self::Detail {
                status,
                message,
                retry_after,
            } => {
                let mut res = (status, Json(json!({ "detail": message }))).into_response();
                if let Some(secs) = retry_after {
                    res.headers_mut()
                        .insert(header::RETRY_AFTER, HeaderValue::from(secs));
                }
                res
            }
            Self::Validation(errors) => (
                StatusCode::UNPROCESSABLE_ENTITY,
                Json(json!({ "detail": errors })),
            )
                .into_response(),
            Self::Status(status) => status.into_response(),
        }
    }
}
"""


def _settings_rs() -> str:
    return """//! Typed application settings parsed once at startup via `from_lookup` (no env mutation in tests).

use std::fmt;

#[derive(Clone)]
pub struct Settings {
    pub port: u16,
    pub environment: String,
}

impl Settings {
    pub fn from_env() -> Result<Self, String> {
        Self::from_lookup(|key| std::env::var(key).ok())
    }

    pub fn from_lookup<F>(lookup: F) -> Result<Self, String>
    where
        F: Fn(&str) -> Option<String>,
    {
        let port = match lookup("PORT") {
            Some(raw) => raw
                .parse::<u16>()
                .map_err(|err| format!("invalid PORT {raw:?}: {err}"))?,
            None => 8000,
        };
        let environment = lookup("ENVIRONMENT").unwrap_or_else(|| "local".to_owned());
        Ok(Self { port, environment })
    }
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            port: 8000,
            environment: "local".to_owned(),
        }
    }
}

/// Redact any future secret fields here so debug logs can never leak credentials.
impl fmt::Debug for Settings {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Settings")
            .field("port", &self.port)
            .field("environment", &self.environment)
            .finish()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn from_lookup_uses_defaults_without_touching_process_env() {
        let s = Settings::from_lookup(|_| None).unwrap();
        assert_eq!(s.port, 8000);
        assert_eq!(s.environment, "local");
    }
}
"""


def _main_rs(mod_core: str) -> str:
    return f"""mod api_docs;
mod app;
mod handlers;
mod models;
mod routes;
mod services;
mod state;

use std::net::SocketAddr;

use {mod_core}::settings::Settings;
use state::ApiState;

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {{
    // `--print-openapi` prints the native OpenAPI spec under `env -i` so CI can diff it
    // without depending on optional services or runtime env vars.
    if std::env::args().any(|arg| arg == "--print-openapi") {{
        let (_, openapi) = app::build_router(ApiState::default());
        println!("{{}}", serde_json::to_string_pretty(&openapi)?);
        return Ok(());
    }}

    tracing_subscriber::fmt()
        .with_env_filter(tracing_subscriber::EnvFilter::from_default_env())
        .init();

    let settings = Settings::from_env().map_err(|msg| std::io::Error::other(msg))?;
    let addr = SocketAddr::from(([0, 0, 0, 0], settings.port));
    let (router, _openapi) = app::build_router(ApiState::new(settings));
    let listener = tokio::net::TcpListener::bind(addr).await?;
    tracing::info!(%addr, "listening");
    axum::serve(listener, router).await?;
    Ok(())
}}
"""


def _state_rs(mod_core: str) -> str:
    return f"""//! Shared application state with `FromRef` domain sub-states so handlers take only what they need.

use std::sync::Arc;

use axum::extract::FromRef;
use {mod_core}::settings::Settings;

#[derive(Clone, Default)]
pub struct ApiState {{
    pub settings: Arc<Settings>,
}}

impl ApiState {{
    pub fn new(settings: Settings) -> Self {{
        Self {{
            settings: Arc::new(settings),
        }}
    }}
}}

impl FromRef<ApiState> for Arc<Settings> {{
    fn from_ref(state: &ApiState) -> Self {{
        Arc::clone(&state.settings)
    }}
}}
"""


def _app_rs() -> str:
    return """use axum::Router;
use tower_http::{catch_panic::CatchPanicLayer, trace::TraceLayer};
use utoipa::OpenApi;
use utoipa_axum::router::OpenApiRouter;

use crate::{api_docs::ApiDoc, routes, state::ApiState};

pub fn build_router(state: ApiState) -> (Router, utoipa::openapi::OpenApi) {
    let (router, openapi) = OpenApiRouter::with_openapi(ApiDoc::openapi())
        .merge(routes::health_routes())
        .split_for_parts();
    let app = router
        .layer(TraceLayer::new_for_http())
        .layer(CatchPanicLayer::new())
        .with_state(state);
    (app, openapi)
}
"""


def _api_docs_rs(name: str) -> str:
    return f"""use utoipa::OpenApi;

#[derive(OpenApi)]
#[openapi(info(title = "{name}", version = "0.1.0"))]
pub struct ApiDoc;
"""


def _routes_mod_rs() -> str:
    return """//! Route tables only (enforced by `python2rust layers` R4: no `if`, `match`, or `.await`).
//! Keep one `.routes(routes!(...))` per distinct path to avoid utoipa-axum startup panics.

use utoipa_axum::{router::OpenApiRouter, routes};

use crate::{handlers, state::ApiState};

pub fn health_routes() -> OpenApiRouter<ApiState> {
    OpenApiRouter::new().routes(routes!(handlers::health))
}
"""


def _handlers_mod_rs(mod_core: str) -> str:
    return f"""//! HTTP handlers: authenticate/authorize first (401/403 before 422), validate, call services, respond.

use axum::Json;
use {mod_core}::api_error::ApiError;

use crate::models::HealthResponse;

#[utoipa::path(
    get,
    path = "/health",
    operation_id = "health",
    tag = "health",
    responses((status = 200, description = "OK", body = HealthResponse))
)]
pub async fn health() -> Result<Json<HealthResponse>, ApiError> {{
    Ok(Json(HealthResponse {{ status: "ok" }}))
}}
"""


def _models_mod_rs() -> str:
    return """use serde::Serialize;
use utoipa::ToSchema;

#[derive(Debug, Serialize, ToSchema)]
pub struct HealthResponse {
    pub status: &'static str,
}
"""
