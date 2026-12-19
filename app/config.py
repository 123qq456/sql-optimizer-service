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


def load_datasources(path: str | Path | None = None,
                     runtime_path: str | Path | None = None) -> dict[str, DataSourceConfig]:
    """Merge the static config with runtime-registered datasources.

    Runtime entries (registered via tools) override static ones with the
    same name, so an agent can replace a placeholder entry live.
    path=None falls back to DATASOURCES_CONFIG (or config/datasources.yaml).
    """
    if path is None:
        path = os.environ.get("DATASOURCES_CONFIG", "config/datasources.yaml")
    datasources: dict[str, DataSourceConfig] = {}
    for p in (path, runtime_path):
        if p is None:
            continue
        p = Path(p)
        if not p.exists():
            continue
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        for name, spec in (raw.get("datasources") or {}).items():
            spec = _expand(dict(spec or {}))
            spec["name"] = name
            datasources[name] = DataSourceConfig(**spec)
    return datasources


def runtime_config_path(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path)
    base = os.environ.get("DATASOURCES_CONFIG", "config/datasources.yaml")
    return Path(base).parent / "datasources-runtime.yaml"


def save_runtime_datasource(cfg: DataSourceConfig,
                            runtime_path: str | Path | None = None) -> None:
    """Persist a runtime-registered datasource (survives container restarts)."""
    rp = runtime_config_path(runtime_path)
    rp.parent.mkdir(parents=True, exist_ok=True)
    raw: dict = {}
    if rp.exists():
        raw = yaml.safe_load(rp.read_text(encoding="utf-8")) or {}
    entries = raw.get("datasources") or {}
    entries[cfg.name] = {k: v for k, v in cfg.model_dump().items()
                         if k != "name" and v not in (None, {})}
    raw["datasources"] = entries
    rp.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")


def delete_runtime_datasource(name: str, runtime_path: str | Path | None = None) -> bool:
    rp = runtime_config_path(runtime_path)
    if not rp.exists():
        return False
    raw = yaml.safe_load(rp.read_text(encoding="utf-8")) or {}
    entries = raw.get("datasources") or {}
    if name not in entries:
        return False
    del entries[name]
    raw["datasources"] = entries
    rp.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return True
