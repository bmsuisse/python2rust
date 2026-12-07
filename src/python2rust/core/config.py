"""User configuration (TOML): import/library/type maps and review patterns."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_REVIEW_PATTERNS: tuple[str, ...] = (
    r"(?i)(auth|token|password|secret|credential)",
    r"(?i)\b(insert|update|delete)\b.*\b(into|from|set)\b",
    r"(?i)\b(requests|httpx|urllib|aiohttp)\b",
)

# Name as written in Python source -> template. `{0}`, `{1}` are lowered positional arguments.
DEFAULT_LIBRARY_MAP: dict[str, dict[str, str]] = {
    "json.loads": {
        "rust": "rt::json_loads({0}.as_str())",
        "returns": "value",
        "raises": "JSONDecodeError",
    },
    "json.dumps": {"rust": "rt::json_dumps(&{0})", "returns": "str", "coerce": "value"},
    "uuid.uuid4": {"rust": "uuid::Uuid::new_v4()", "returns": "type:uuid::Uuid"},
    "time.time": {
        "rust": "std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_secs_f64()",
        "returns": "float",
    },
    "time.monotonic": {"rust": "rt::monotonic()", "returns": "float"},
    "time.perf_counter": {"rust": "rt::monotonic()", "returns": "float"},
    "time.sleep": {
        "rust": "std::thread::sleep(std::time::Duration::from_secs_f64({0} as f64))",
        "returns": "unit",
    },
    "html.escape": {"rust": "rt::html_escape({0}.as_str())", "returns": "str", "params": "s"},
    "html.unescape": {"rust": "rt::html_unescape({0}.as_str())", "returns": "str", "params": "s"},
    "orjson.loads": {
        "rust": "rt::orjson_loads({0})",
        "returns": "value",
        "raises": "JSONDecodeError",
    },
    "orjson.dumps": {
        "rust": "rt::json_dumps(&{0}).into_bytes()",
        "returns": "bytes",
        "coerce": "value",
    },
    "urllib.parse.quote": {
        "rust": "rt::url_quote({0}.as_str(), {1}.as_str())",
        "returns": "str",
        "params": "string, safe='/'",
    },
    "urllib.parse.quote_plus": {
        "rust": "rt::url_quote_plus({0}.as_str(), {1}.as_str())",
        "returns": "str",
        "params": "string, safe=''",
    },
    "urllib.parse.unquote": {
        "rust": "rt::url_unquote({0}.as_str())",
        "returns": "str",
        "params": "string",
    },
    "urllib.parse.unquote_plus": {
        "rust": "rt::url_unquote_plus({0}.as_str())",
        "returns": "str",
        "params": "string",
    },
    "urllib.parse.urlparse": {
        "rust": "rt::urlparse({0}.as_str())",
        "returns": "type:rt::ParsedUrl",
        "params": "urlstring",
    },
    "urllib.parse.urlsplit": {
        "rust": "rt::urlsplit({0}.as_str())",
        "returns": "type:rt::ParsedUrl",
        "params": "urlstring",
    },
    "urllib.parse.urljoin": {
        "rust": "rt::urljoin({0}.as_str(), {1}.as_str())",
        "returns": "str",
        "params": "base, url",
    },
    "urllib.parse.urlunparse": {
        "rust": "rt::urlunparse({0}.as_slice())",
        "returns": "str",
        "params": "components",
    },
    "urllib.parse.parse_qsl": {
        "rust": "rt::parse_qsl({0}.as_str())",
        "returns": "vec:tuple:str:str",
        "params": "qs",
    },
    "urllib.parse.parse_qs": {
        "rust": "rt::parse_qs({0}.as_str()).into_iter().collect::<IndexMap<String, Vec<String>>>()",
        "returns": "map:str:vec:str",
        "params": "qs",
    },
    "urllib.parse.urlencode": {
        "rust": "rt::urlencode({0}.iter())",
        "returns": "str",
        "params": "query",
    },
    "math.isfinite": {"rust": "({0} as f64).is_finite()", "returns": "bool"},
    "math.isnan": {"rust": "({0} as f64).is_nan()", "returns": "bool"},
    "math.isinf": {"rust": "({0} as f64).is_infinite()", "returns": "bool"},
    "math.log": {"rust": "({0} as f64).ln()", "returns": "float"},
    "math.log2": {"rust": "({0} as f64).log2()", "returns": "float"},
    "math.log10": {"rust": "({0} as f64).log10()", "returns": "float"},
    "math.exp": {"rust": "({0} as f64).exp()", "returns": "float"},
    "math.pow": {"rust": "({0} as f64).powf({1} as f64)", "returns": "float"},
    "math.fabs": {"rust": "({0} as f64).abs()", "returns": "float"},
    "math.sin": {"rust": "({0} as f64).sin()", "returns": "float"},
    "math.cos": {"rust": "({0} as f64).cos()", "returns": "float"},
    "math.tan": {"rust": "({0} as f64).tan()", "returns": "float"},
    "math.radians": {"rust": "({0} as f64).to_radians()", "returns": "float"},
    "math.degrees": {"rust": "({0} as f64).to_degrees()", "returns": "float"},
    "math.gcd": {"rust": "rt::gcd({0}, {1})", "returns": "int"},
    "math.lcm": {"rust": "rt::lcm({0}, {1})", "returns": "int"},
    "math.isclose": {
        "rust": "rt::isclose({0}, {1}, {2}, {3})",
        "returns": "bool",
        "params": "a, b, rel_tol=1e-9, abs_tol=0.0",
    },
    "math.inf": {"rust": "f64::INFINITY", "returns": "float"},
    "math.nan": {"rust": "f64::NAN", "returns": "float"},
    "math.tau": {"rust": "std::f64::consts::TAU", "returns": "float"},
    "re.compile": {
        "rust": "rt::re::Pattern::new({0}.as_str(), {1})",
        "returns": "type:rt::re::Pattern",
        "params": "pattern, flags=0",
        "feature": "regex",
    },
    "re.IGNORECASE": {"rust": "2", "returns": "int"},
    "re.I": {"rust": "2", "returns": "int"},
    "re.MULTILINE": {"rust": "8", "returns": "int"},
    "re.M": {"rust": "8", "returns": "int"},
    "re.DOTALL": {"rust": "16", "returns": "int"},
    "re.S": {"rust": "16", "returns": "int"},
    "re.VERBOSE": {"rust": "64", "returns": "int"},
    "re.X": {"rust": "64", "returns": "int"},
    "re.search": {
        "rust": "rt::re::search({0}.as_str(), {1}.as_str())",
        "returns": "option:type:rt::re::Match",
        "raises": "error",
        "feature": "regex",
    },
    "re.match": {
        "rust": "rt::re::match_({0}.as_str(), {1}.as_str())",
        "returns": "option:type:rt::re::Match",
        "raises": "error",
        "feature": "regex",
    },
    "re.fullmatch": {
        "rust": "rt::re::fullmatch({0}.as_str(), {1}.as_str())",
        "returns": "option:type:rt::re::Match",
        "raises": "error",
        "feature": "regex",
    },
    "re.sub": {
        "rust": "rt::re::sub({0}.as_str(), {1}.as_str(), {2}.as_str())",
        "returns": "str",
        "raises": "error",
        "feature": "regex",
    },
    "re.findall": {
        "rust": "rt::re::findall({0}.as_str(), {1}.as_str())",
        "returns": "vec:str",
        "raises": "error",
        "feature": "regex",
    },
    "re.split": {
        "rust": "rt::re::split({0}.as_str(), {1}.as_str())",
        "returns": "vec:str",
        "raises": "error",
        "feature": "regex",
    },
    "hashlib.sha256": {
        "rust": "rt::sha256({0}.as_slice())",
        "returns": "type:rt::Digest",
        "feature": "hash",
    },
    "hashlib.sha384": {
        "rust": "rt::sha384({0}.as_slice())",
        "returns": "type:rt::Digest",
        "feature": "hash",
    },
    "hashlib.sha512": {
        "rust": "rt::sha512({0}.as_slice())",
        "returns": "type:rt::Digest",
        "feature": "hash",
    },
    "hashlib.md5": {
        "rust": "rt::md5({0}.as_slice())",
        "returns": "type:rt::Digest",
        "feature": "hash",
    },
    "hmac.compare_digest": {
        "rust": "rt::compare_digest(&{0}, &{1})",
        "returns": "bool",
    },
    "secrets.compare_digest": {
        "rust": "rt::compare_digest(&{0}, &{1})",
        "returns": "bool",
    },
    "base64.b64encode": {
        "rust": "rt::b64::encode({0}.as_slice())",
        "returns": "bytes",
        "coerce": "bytes",
        "feature": "base64",
    },
    "base64.urlsafe_b64encode": {
        "rust": "rt::b64::urlsafe_encode({0}.as_slice())",
        "returns": "bytes",
        "coerce": "bytes",
        "feature": "base64",
    },
    "base64.b64decode": {
        "rust": "rt::b64::decode({0}.as_slice())",
        "returns": "bytes",
        "coerce": "bytes",
        "raises": "ValueError",
        "feature": "base64",
    },
    "base64.urlsafe_b64decode": {
        "rust": "rt::b64::urlsafe_decode({0}.as_slice())",
        "returns": "bytes",
        "coerce": "bytes",
        "raises": "ValueError",
        "feature": "base64",
    },
    "asyncio.sleep": {
        "rust": "tokio::time::sleep(std::time::Duration::from_secs_f64({0} as f64))",
        "returns": "future",
    },
    "asyncio.Lock": {
        "rust": "std::sync::Arc::new(tokio::sync::Mutex::new(()))",
        "returns": "type:std::sync::Arc<tokio::sync::Mutex<()>>",
    },
    "asyncio.Semaphore": {
        "rust": "std::sync::Arc::new(tokio::sync::Semaphore::new({0} as usize))",
        "returns": "type:std::sync::Arc<tokio::sync::Semaphore>",
        "params": "value=1",
    },
    "asyncio.Event": {
        "rust": "std::sync::Arc::new(tokio::sync::Notify::new())",
        "returns": "type:std::sync::Arc<tokio::sync::Notify>",
    },
    "asyncio.gather": {"rust": "tokio::join!({0})", "returns": "future"},
    "asyncio.wait_for": {
        "rust": "tokio::time::timeout(std::time::Duration::from_secs_f64({1} as f64), {0})",
        "returns": "future",
    },
    "asyncio.create_task": {
        "rust": "tokio::spawn({0})",
        "returns": "type:tokio::task::JoinHandle<()>",
    },
    "asyncio.to_thread": {"rust": "tokio::task::spawn_blocking(move || {0})", "returns": "future"},
    "math.sqrt": {"rust": "({0} as f64).sqrt()", "returns": "float"},
    "math.floor": {"rust": "rt::float_to_int(({0} as f64).floor())", "returns": "int"},
    "math.ceil": {"rust": "rt::float_to_int(({0} as f64).ceil())", "returns": "int"},
    "math.trunc": {"rust": "rt::float_to_int(({0} as f64).trunc())", "returns": "int"},
    "math.pi": {"rust": "std::f64::consts::PI", "returns": "float"},
    "math.e": {"rust": "std::f64::consts::E", "returns": "float"},
    "pathlib.Path": {"rust": "std::path::PathBuf::from({0})", "returns": "type:std::path::PathBuf"},
    "os.getenv": {
        "rust": "std::env::var({0}.as_str()).ok()",
        "returns": "option:str",
        "params": "key",
    },
    "itertools.chain": {"rust": "{0}.chain({1})", "returns": "type:Iter"},
    "functools.reduce": {"rust": "{1}.fold({2}, {0})", "returns": "value"},
    "os.getcwd": {
        "rust": "std::env::current_dir().map(|p| p.to_string_lossy().into_owned()).unwrap_or_default()",
        "returns": "str",
    },
    "os.cpu_count": {
        "rust": "std::thread::available_parallelism().ok().map(|n| n.get() as i64)",
        "returns": "option:int",
    },
    "os.remove": {
        "rust": "rt::fs_remove({0}.as_str())",
        "returns": "unit",
        "raises": "OSError",
    },
    "os.makedirs": {
        "rust": "rt::fs_makedirs({0}.as_str(), true, {1})",
        "returns": "unit",
        "params": "name, exist_ok=False",
        "raises": "OSError",
    },
    "os.path.join": {
        "rust": "std::path::Path::new({0}.as_str()).join({1}.as_str()).to_string_lossy().into_owned()",
        "returns": "str",
    },
    "os.path.exists": {"rust": "std::path::Path::new({0}.as_str()).exists()", "returns": "bool"},
    "os.path.isfile": {"rust": "std::path::Path::new({0}.as_str()).is_file()", "returns": "bool"},
    "os.path.isdir": {"rust": "std::path::Path::new({0}.as_str()).is_dir()", "returns": "bool"},
    "os.path.basename": {"rust": "rt::os_path_basename({0}.as_str())", "returns": "str"},
    "os.path.dirname": {"rust": "rt::os_path_dirname({0}.as_str())", "returns": "str"},
    "os.path.splitext": {"rust": "rt::os_path_splitext({0}.as_str())", "returns": "tuple:str:str"},
    "datetime.UTC": {"rust": "chrono::Utc", "returns": "type:chrono::Utc"},
    "datetime.timezone.utc": {"rust": "chrono::Utc", "returns": "type:chrono::Utc"},
    "datetime.datetime.now": {
        "rust": "chrono::Utc::now()",
        "returns": "type:chrono::DateTime<chrono::Utc>",
        "params": "tz=None",
    },
    "datetime.datetime.fromisoformat": {
        "rust": "chrono::DateTime::parse_from_rfc3339({0}.as_str()).map(|d| d.with_timezone(&chrono::Utc)).map_err(|e| rt::PyError::new(&rt::kinds::VALUE_ERROR, e.to_string()))",
        "returns": "type:chrono::DateTime<chrono::Utc>",
        "raises": "ValueError",
    },
    "datetime.date.fromisoformat": {
        "rust": 'chrono::NaiveDate::parse_from_str({0}.as_str(), "%Y-%m-%d").map_err(|e| rt::PyError::new(&rt::kinds::VALUE_ERROR, e.to_string()))',
        "returns": "type:chrono::NaiveDate",
        "raises": "ValueError",
    },
    "datetime.timedelta": {
        "rust": "chrono::Duration::seconds({0})",
        "returns": "type:chrono::Duration",
    },
    "itertools.islice": {"rust": "{0}.take({1} as usize)", "returns": "type:Iter"},
    "collections.Counter": {
        "rust": "rt::counter({0})",
        "returns": "map:str:int",
    },
    "tomllib.loads": {
        "rust": "toml::from_str::<serde_json::Value>({0}.as_str()).map_err(|e| rt::PyError::new(&rt::kinds::VALUE_ERROR, e.to_string()))",
        "returns": "value",
        "raises": "ValueError",
    },
    "yaml.safe_load": {
        "rust": "serde_yml::from_str::<serde_json::Value>({0}.as_str()).map_err(|e| rt::PyError::new(&rt::kinds::VALUE_ERROR, e.to_string()))",
        "returns": "value",
        "raises": "ValueError",
    },
    "yaml.safe_dump": {
        "rust": "serde_yml::to_string(&{0}).map_err(|e| rt::PyError::new(&rt::kinds::VALUE_ERROR, e.to_string()))",
        "returns": "str",
        "coerce": "value",
        "raises": "ValueError",
    },
    "aiohttp.ClientSession": {
        "rust": "reqwest::Client::new()",
        "returns": "type:reqwest::Client",
    },
    "aiopath.AsyncPath": {
        "rust": "std::path::PathBuf::from({0})",
        "returns": "type:std::path::PathBuf",
    },
    "aiofiles.os.remove": {
        "rust": "tokio::fs::remove_file({0}.as_str())",
        "returns": "future",
    },
    "httpx.Client": {
        "rust": "reqwest::blocking::Client::new()",
        "returns": "type:reqwest::blocking::Client",
    },
    "httpx.AsyncClient": {
        "rust": "reqwest::Client::new()",
        "returns": "type:reqwest::Client",
    },
    "httpx.get": {
        "rust": "reqwest::blocking::get({0}.as_str()).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
        "returns": "type:reqwest::blocking::Response",
        "raises": "RuntimeError",
    },
    "requests.Session": {
        "rust": "reqwest::blocking::Client::new()",
        "returns": "type:reqwest::blocking::Client",
    },
    "requests.get": {
        "rust": "reqwest::blocking::get({0}.as_str()).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
        "returns": "type:reqwest::blocking::Response",
        "raises": "RuntimeError",
    },
    "pandas.read_csv": {
        "rust": "polars::prelude::CsvReadOptions::default().try_into_reader_with_file_path(Some(std::path::PathBuf::from({0}))).and_then(|r| r.finish()).map_err(|e| rt::PyError::new(&rt::kinds::OS_ERROR, e.to_string()))",
        "returns": "type:polars::prelude::DataFrame",
        "raises": "OSError",
    },
    "pandas.read_parquet": {
        "rust": "std::fs::File::open({0}.as_str()).map_err(|e| rt::PyError::new(&rt::kinds::OS_ERROR, e.to_string())).and_then(|f| polars::prelude::ParquetReader::new(f).finish().map_err(|e| rt::PyError::new(&rt::kinds::VALUE_ERROR, e.to_string())))",
        "returns": "type:polars::prelude::DataFrame",
        "raises": "OSError",
    },
    "numpy.sqrt": {"rust": "({0} as f64).sqrt()", "returns": "float"},
    "numpy.abs": {"rust": "({0} as f64).abs()", "returns": "float"},
    "numpy.isnan": {"rust": "({0} as f64).is_nan()", "returns": "bool"},
    "numpy.isfinite": {"rust": "({0} as f64).is_finite()", "returns": "bool"},
    "numpy.isinf": {"rust": "({0} as f64).is_infinite()", "returns": "bool"},
    "numpy.pi": {"rust": "std::f64::consts::PI", "returns": "float"},
    "numpy.nan": {"rust": "f64::NAN", "returns": "float"},
    "numpy.inf": {"rust": "f64::INFINITY", "returns": "float"},
    # Database & SQL drivers (v0.9.0)
    "asyncpg.connect": {
        "rust": "async { <sqlx::PgConnection as sqlx::Connection>::connect({0}.as_str()).await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string())) }",
        "returns": "future:type:sqlx::PgConnection",
        "raises": "RuntimeError",
    },
    "asyncpg.create_pool": {
        "rust": "async { sqlx::PgPool::connect({0}.as_str()).await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string())) }",
        "returns": "future:type:sqlx::PgPool",
        "raises": "RuntimeError",
    },
    "psycopg.connect": {
        "rust": "postgres::Client::connect({0}.as_str(), postgres::NoTls).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
        "returns": "type:postgres::Client",
        "raises": "RuntimeError",
    },
    "psycopg2.connect": {
        "rust": "postgres::Client::connect({0}.as_str(), postgres::NoTls).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
        "returns": "type:postgres::Client",
        "raises": "RuntimeError",
    },
    "psycopg.AsyncConnection.connect": {
        "rust": "async { <sqlx::PgConnection as sqlx::Connection>::connect({0}.as_str()).await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string())) }",
        "returns": "future:type:sqlx::PgConnection",
        "raises": "RuntimeError",
    },
    "psycopg.types.json.Jsonb": {
        "rust": "sqlx::types::Json({0})",
        "returns": "type:sqlx::types::Json<serde_json::Value>",
        "coerce": "value",
    },
    "psycopg.types.json.Json": {
        "rust": "sqlx::types::Json({0})",
        "returns": "type:sqlx::types::Json<serde_json::Value>",
        "coerce": "value",
    },
    "psycopg.sql.SQL": {"rust": "{0}.to_string()", "returns": "str"},
    "psycopg.sql.Identifier": {
        "rust": 'format!("\\"{}\\"", {0}.replace(\'"\', "\\"\\""))',
        "returns": "str",
    },
    "psycopg.sql.Literal": {"rust": "format!(\"'{}'\", {0})", "returns": "str"},
    "psycopg_pool.AsyncConnectionPool": {
        "rust": "sqlx::PgPool::connect_lazy({0}.as_str()).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
        "returns": "type:sqlx::PgPool",
        "raises": "RuntimeError",
    },
    "psycopg_pool.ConnectionPool": {
        "rust": "sqlx::PgPool::connect_lazy({0}.as_str()).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
        "returns": "type:sqlx::PgPool",
        "raises": "RuntimeError",
    },
    "sqlalchemy.text": {"rust": "{0}.to_string()", "returns": "str"},
    "sqlalchemy.create_engine": {
        "rust": "sqlx::PgPool::connect_lazy({0}.as_str()).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
        "returns": "type:sqlx::PgPool",
        "raises": "RuntimeError",
    },
    "sqlalchemy.ext.asyncio.create_async_engine": {
        "rust": "sqlx::PgPool::connect_lazy({0}.as_str()).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
        "returns": "type:sqlx::PgPool",
        "raises": "RuntimeError",
    },
    "sqlmodel.create_engine": {
        "rust": "sqlx::PgPool::connect_lazy({0}.as_str()).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
        "returns": "type:sqlx::PgPool",
        "raises": "RuntimeError",
    },
    "duckdb.connect": {
        "rust": "duckdb::Connection::open({0}.as_str()).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
        "returns": "type:duckdb::Connection",
        "raises": "RuntimeError",
    },
    "sqlite3.connect": {
        "rust": "rusqlite::Connection::open({0}.as_str()).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
        "returns": "type:rusqlite::Connection",
        "raises": "RuntimeError",
    },
}


# Rust types for common stdlib and ecosystem types (qualified keys avoid cross-package collisions).
DEFAULT_TYPE_MAP: dict[str, str] = {
    "datetime": "chrono::DateTime<chrono::Utc>",
    "date": "chrono::NaiveDate",
    "timedelta": "chrono::Duration",
    "UUID": "uuid::Uuid",
    "Decimal": "String",
    "SecretStr": "String",
    "Path": "std::path::PathBuf",
    "PurePosixPath": "std::path::PathBuf",
    "pathlib.Path": "std::path::PathBuf",
    "aiopath.AsyncPath": "std::path::PathBuf",
    "AsyncPath": "std::path::PathBuf",
    "aiohttp.ClientSession": "reqwest::Client",
    "aiohttp.ClientResponse": "reqwest::Response",
    "httpx.Client": "reqwest::blocking::Client",
    "httpx.AsyncClient": "reqwest::Client",
    "httpx.Response": "reqwest::Response",
    "requests.Session": "reqwest::blocking::Client",
    "requests.Response": "reqwest::blocking::Response",
    "pandas.DataFrame": "polars::prelude::DataFrame",
    "pandas.Series": "polars::prelude::Series",
    "numpy.ndarray": "ndarray::Array1<f64>",
    "asyncio.Lock": "std::sync::Arc<tokio::sync::Mutex<()>>",
    "asyncio.Semaphore": "std::sync::Arc<tokio::sync::Semaphore>",
    "asyncio.Event": "std::sync::Arc<tokio::sync::Notify>",
    "asyncio.Task": "tokio::task::JoinHandle<()>",
    "asyncio.Future": "tokio::task::JoinHandle<()>",
    "duckdb.DuckDBPyConnection": "duckdb::Connection",
    "DuckDBPyConnection": "duckdb::Connection",
    "sqlite3.Connection": "rusqlite::Connection",
    "asyncpg.Connection": "sqlx::PgConnection",
    "asyncpg.Pool": "sqlx::PgPool",
    "psycopg.Connection": "postgres::Client",
    "psycopg.AsyncConnection": "sqlx::PgConnection",
    "AsyncConnection": "sqlx::PgConnection",
    "psycopg_pool.AsyncConnectionPool": "sqlx::PgPool",
    "AsyncConnectionPool": "sqlx::PgPool",
    "psycopg_pool.ConnectionPool": "sqlx::PgPool",
    "ConnectionPool": "sqlx::PgPool",
    "psycopg.types.json.Jsonb": "sqlx::types::Json<serde_json::Value>",
    "Jsonb": "sqlx::types::Json<serde_json::Value>",
    "psycopg.sql.SQL": "String",
    "psycopg.sql.Composed": "String",
    "psycopg2.extensions.connection": "postgres::Client",
    "sqlalchemy.Engine": "sqlx::PgPool",
    "sqlalchemy.engine.Engine": "sqlx::PgPool",
    "sqlalchemy.ext.asyncio.AsyncEngine": "sqlx::PgPool",
    "sqlalchemy.ext.asyncio.AsyncSession": "sqlx::PgPool",
    "sqlalchemy.orm.Session": "sqlx::PgPool",
    "sqlmodel.Session": "sqlx::PgPool",
}


@dataclass(frozen=True)
class Config:
    """Translation settings. Every field has a safe default.

    Build one programmatically (`Config(format=False, int_overflow="wrapping")`) or load a TOML
    file with `load_config(path)`. `format` is the one switch for rustfmt: when false the Rust text
    is returned as emitted (`PY2RS031` is only reported when formatting was requested and failed).
    """

    import_map: dict[str, str] = field(default_factory=dict)
    library_map: dict[str, dict[str, str]] = field(
        default_factory=lambda: dict(DEFAULT_LIBRARY_MAP)
    )
    type_map: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_TYPE_MAP))
    review_patterns: tuple[str, ...] = DEFAULT_REVIEW_PATTERNS
    profile: str | None = None  # "fastapi" turns schema generation on by default
    schema: str | None = None  # "utoipa" | "none"; None = by profile
    query_models: tuple[
        str, ...
    ] = ()  # models used as query parameters: IntoParams instead of ToSchema
    format: bool = True
    vendor_runtime: bool = False
    tests: bool = True  # lower pytest/unittest tests and doctests to #[test] functions
    exception_map: dict[str, str] = field(
        default_factory=dict
    )  # exception class -> Rust ExcKind path
    omit_none: bool = False  # skip None fields when serialising (Pydantic itself writes null)
    shared: str = (
        "rc"  # rc | arc | off: Python objects are Shared<T> handles (rc/arc) or plain values
    )
    devirtualize: bool = True  # plain owned values for locals that are provably not aliased
    assume_module_init: bool = False  # import-time code is run by py2rs_main(): items stay clean
    builtin_errors: str = "reachable"  # reachable | always: which built-in errors are Results
    i64_models: bool = False  # accept that model ints are limited to i64 (otherwise: not clean)
    # external model base classes: dotted name -> its model_config keys (e.g. {"extra": "forbid"})
    model_bases: dict[str, dict] = field(default_factory=dict)
    set_type: str = "indexset"  # "indexset" | "btreeset" | "hashset" (Python sets are unordered)
    int_overflow: str = (
        "checked"  # "checked" (panic on overflow) | "wrapping" | "native" (plain Rust operators)
    )
    max_source_bytes: int = 4_000_000
    max_depth: int = 250  # AST nesting depth per top-level statement

    @property
    def schema_enabled(self) -> bool:
        return (self.schema or ("utoipa" if self.profile == "fastapi" else "none")) == "utoipa"


def _library_entry(value: object) -> dict[str, str]:
    if isinstance(value, str):
        return {"rust": value}
    if isinstance(value, dict):
        return {str(k): str(v) for k, v in value.items()}
    raise ValueError(f"library_map entries must be a string or a table, got {value!r}")


def load_config(path: str | None) -> Config:
    """Load a TOML config; `None` gives the defaults. Maps extend the built-in ones.

    The file is shared with the CLI. The core reads the top-level keys listed in `Config` (profile,
    schema, import_map, library_map, type_map, exception_map, model_bases, review_patterns, ...)
    and the same keys inside an optional `[core]` table. Every other table (`[agent]`, `[judge]`,
    the equivalence profile, `[patch_gate]`, ...) belongs to the CLI and is ignored here.
    """
    if path is None:
        return Config()
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    data = {**data, **data.get("core", {})}  # keys of an explicit [core] table win
    library = dict(DEFAULT_LIBRARY_MAP)
    library.update({k: _library_entry(v) for k, v in data.get("library_map", {}).items()})
    patterns = tuple(data.get("review_patterns", DEFAULT_REVIEW_PATTERNS))
    return Config(
        import_map={str(k): str(v) for k, v in data.get("import_map", {}).items()},
        library_map=library,
        type_map={
            **DEFAULT_TYPE_MAP,
            **{str(k): str(v) for k, v in data.get("type_map", {}).items()},
        },
        review_patterns=patterns,
        profile=data.get("profile"),
        schema=data.get("schema"),
        query_models=tuple(data.get("query_models", ())),
        format=bool(data.get("format", True)),
        vendor_runtime=bool(data.get("vendor_runtime", False)),
        tests=bool(data.get("tests", True)),
        exception_map={str(k): str(v) for k, v in data.get("exception_map", {}).items()},
        omit_none=bool(data.get("omit_none", False)),
        shared=str(data.get("shared", "rc")),
        devirtualize=bool(data.get("devirtualize", True)),
        assume_module_init=bool(data.get("assume_module_init", False)),
        builtin_errors=str(data.get("builtin_errors", "reachable")),
        i64_models=bool(data.get("i64_models", False)),
        model_bases={str(k): dict(v) for k, v in data.get("model_bases", {}).items()},
        set_type=str(data.get("set_type", "indexset")),
        int_overflow=str(data.get("int_overflow", "checked")),
        max_source_bytes=int(data.get("max_source_bytes", 4_000_000)),
        max_depth=int(data.get("max_depth", 250)),
    )
