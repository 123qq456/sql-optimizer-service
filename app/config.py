"""Configuration loading: datasources.yaml + environment variable expansion.

Credentials never leave the service: the agent only refers to datasources by
name. Secrets may reference environment variables via ${ENV_VAR} syntax.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Optional

import yaml
from pydantic import BaseModel

_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand(value: Any) -> Any:
    """Recursively expand ${ENV_VAR} references in strings."""
    if isinstance(value, str):
        return _ENV_REF.sub(lambda m: os.environ.get(m.group(1), ""), value)
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v) for v in value]
    return value


class DataSourceConfig(BaseModel):
    name: str
    db_type: str  # mysql | postgresql | oracle | mssql | sqlite | clickhouse | hive | spark
    host: Optional[str] = None
    port: Optional[int] = None
    database: Optional[str] = None
    user: Optional[str] = None
    password: Optional[str] = None
    url: Optional[str] = None  # full SQLAlchemy URL, overrides individual fields
    options: dict[str, Any] = {}  # driver-specific connect args
    description: str = ""
    readonly: bool = True


class ServiceSettings(BaseModel):
    allow_explain_analyze: bool = False  # EXPLAIN ANALYZE actually executes the query
    query_timeout_seconds: int = 30
    default_slow_query_limit: int = 20
    default_window_hours: int = 24


def load_settings() -> ServiceSettings:
    return ServiceSettings(
        allow_explain_analyze=os.environ.get("ALLOW_EXPLAIN_ANALYZE", "false").lower()
        in ("1", "true", "yes"),
        query_timeout_seconds=int(os.environ.get("QUERY_TIMEOUT_SECONDS", "30")),
        default_slow_query_limit=int(os.environ.get("DEFAULT_SLOW_QUERY_LIMIT", "20")),
        default_window_hours=int(os.environ.get("DEFAULT_WINDOW_HOURS", "24")),
    )


def load_datasources(path: str | Path | None = None) -> dict[str, DataSourceConfig]:
    path = Path(path or os.environ.get("DATASOURCES_CONFIG", "config/datasources.yaml"))
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    datasources: dict[str, DataSourceConfig] = {}
    for name, spec in (raw.get("datasources") or {}).items():
        spec = _expand(dict(spec or {}))
        spec["name"] = name
        datasources[name] = DataSourceConfig(**spec)
    return datasources
