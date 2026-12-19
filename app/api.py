"""REST API — mirrors the MCP tools one-to-one so the 元启 platform can use
either protocol (HTTP plugin or MCP server registration)."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Query

from .config import DataSourceConfig, load_settings
from .models import (
    ExplainResult,
    IndexSuggestion,
    OptimizeReport,
    SchemaResult,
    SlowQueriesResult,
    TableStatsEntry,
)
from .registry import Registry
from .services.optimizer import OptimizerService

router = APIRouter(prefix="/api/v1")
registry = Registry(query_timeout=load_settings().query_timeout_seconds)
service = OptimizerService(registry, load_settings())


def _err(exc: Exception) -> HTTPException:
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, KeyError):
        return HTTPException(status_code=404, detail=str(exc))
    return HTTPException(status_code=400, detail=f"{exc.__class__.__name__}: {exc}")


# ---------------- datasources ----------------

@router.get("/datasources")
def list_datasources():
    return registry.list()


@router.post("/datasources")
def register_datasource(body: dict):
    """Register a datasource at runtime; credentials persist server-side only."""
    try:
        cfg = DataSourceConfig(**body)
        return registry.register(cfg)
    except Exception as exc:
        raise _err(exc) from exc


@router.delete("/datasources/{name}")
def unregister_datasource(name: str):
    try:
        return registry.unregister(name)
    except Exception as exc:
        raise _err(exc) from exc


@router.get("/datasources/{name}/ping")
def ping(name: str):
    try:
        return registry.ping(name)
    except Exception as exc:
        raise _err(exc) from exc


# ---------------- analysis tools ----------------

@router.post("/tools/analyze_sql", response_model=OptimizeReport)
def analyze_sql(body: dict):
    """Static anti-pattern analysis. No database connection needed."""
    try:
        return service.analyze_sql(
            sql=body["sql"], db_type=body.get("db_type", "mysql"),
            include_info=body.get("include_info", True))
    except Exception as exc:
        raise _err(exc) from exc


@router.post("/tools/optimize_sql", response_model=OptimizeReport)
def optimize_sql(body: dict):
    """Full pipeline: anti-patterns + execution plan + index suggestions."""
    try:
        return service.optimize_sql(datasource=body.get("datasource"), sql=body["sql"])
    except Exception as exc:
        raise _err(exc) from exc


@router.post("/tools/explain_query", response_model=ExplainResult)
def explain_query(body: dict):
    try:
        return service.explain_query(
            datasource=body["datasource"], sql=body["sql"],
            analyze=bool(body.get("analyze", False)))
    except Exception as exc:
        raise _err(exc) from exc


@router.post("/tools/verify_rewrite")
def verify_rewrite(body: dict):
    """Prove a rewritten SQL returns the same result set (read-only execution)."""
    try:
        return service.verify_rewrite(
            datasource=body["datasource"],
            original_sql=body["original_sql"],
            rewritten_sql=body["rewritten_sql"],
            max_rows=int(body.get("max_rows", 10000)))
    except Exception as exc:
        raise _err(exc) from exc


@router.post("/tools/suggest_indexes", response_model=list[IndexSuggestion])
def suggest_indexes(body: dict):
    try:
        return service.suggest_indexes(datasource=body["datasource"], sql=body["sql"])
    except Exception as exc:
        raise _err(exc) from exc


@router.post("/tools/get_slow_queries", response_model=SlowQueriesResult)
def get_slow_queries(body: dict):
    try:
        return service.get_slow_queries(
            datasource=body["datasource"],
            limit=body.get("limit"), hours=body.get("hours"))
    except Exception as exc:
        raise _err(exc) from exc


@router.get("/datasources/{name}/index_usage")
def index_usage(name: str):
    try:
        return service.get_index_usage(name)
    except Exception as exc:
        raise _err(exc) from exc


@router.get("/datasources/{name}/table_stats", response_model=list[TableStatsEntry])
def table_stats(name: str, table: Optional[str] = Query(default=None)):
    try:
        return service.get_table_stats(name, table)
    except Exception as exc:
        raise _err(exc) from exc


@router.get("/datasources/{name}/schema", response_model=SchemaResult)
def schema(name: str, table: Optional[str] = Query(default=None)):
    try:
        return service.get_schema(name, table)
    except Exception as exc:
        raise _err(exc) from exc
