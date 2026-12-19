"""MCP tool server — same toolset as the REST API, served over streamable HTTP.

Works with both mcp 1.x (FastMCP) and mcp 2.x (MCPServer) SDKs.
"""
from __future__ import annotations

import json
from typing import Any, Optional

try:  # mcp >= 2.x
    from mcp.server.mcpserver import MCPServer
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer

from .api import service, registry
from .config import DataSourceConfig

try:
    mcp = MCPServer("sql-optimizer",
                    instructions=(
                        "SQL performance optimization toolset derived from the "
                        "sql-optimization skill. Call list_datasources first, then "
                        "optimize_sql for a full diagnosis of one query, get_slow_queries "
                        "to find what to fix, and explain_query / suggest_indexes / "
                        "analyze_sql for targeted checks."))
except TypeError:  # older 1.x signature
    mcp = MCPServer("sql-optimizer")


def _j(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


@mcp.tool()
def list_datasources() -> str:
    """List available database datasources (static + runtime-registered).

    Returns name, db_type, host and description for each. Use the datasource
    name (not credentials) with every other tool."""
    return _j([d.model_dump() for d in registry.list()])


@mcp.tool()
def register_datasource(name: str, db_type: str, host: str = "",
                        port: int = 0, database: str = "", user: str = "",
                        password: str = "", description: str = "",
                        readonly: bool = True) -> str:
    """Register a real database at runtime so it can be analyzed immediately.

    The connection is test-verified before activation and persisted
    server-side (survives restarts); credentials are never echoed back.
    db_type: mysql | postgresql | oracle | mssql | sqlite | clickhouse | hive | spark.
    For sqlite, pass the file path as database. Ask the user for connection
    details in chat when they want to hook up a real database."""
    try:
        cfg = DataSourceConfig(
            name=name, db_type=db_type,
            host=host or None, port=port or None, database=database or None,
            user=user or None, password=password or None,
            description=description, readonly=readonly)
        return _j(registry.register(cfg))
    except Exception as exc:
        return _j({"ok": False, "error": str(exc)})


@mcp.tool()
def remove_datasource(name: str) -> str:
    """Unregister a previously runtime-registered datasource.

    Static datasources from the server config file are protected and will
    be refused."""
    try:
        return _j(registry.unregister(name))
    except Exception as exc:
        return _j({"ok": False, "error": str(exc)})


@mcp.tool()
def ping_datasource(name: str) -> str:
    """Test connectivity to a configured datasource and return server version."""
    try:
        return _j(registry.ping(name))
    except Exception as exc:
        return _j({"ok": False, "error": str(exc)})


@mcp.tool()
def optimize_sql(sql: str, datasource: Optional[str] = None) -> str:
    """Full SQL diagnosis: anti-pattern findings + execution plan + index suggestions.

    Pass a datasource for real plans and existing-index awareness; omit it for
    static analysis only. The single best entry point for tuning one query."""
    try:
        return _j(service.optimize_sql(datasource=datasource, sql=sql).model_dump())
    except Exception as exc:
        return _j({"error": str(exc)})


@mcp.tool()
def analyze_sql(sql: str, db_type: str = "mysql") -> str:
    """Static anti-pattern analysis without any database connection.

    Detects SELECT *, functions wrapping columns in WHERE, IN-subqueries,
    correlated subqueries, large OFFSET pagination, complex OR, LEFT JOIN
    filtered in WHERE, row-by-row INSERTs, split COUNT queries, and
    WHERE-less UPDATE/DELETE."""
    try:
        return _j(service.analyze_sql(sql=sql, db_type=db_type).model_dump())
    except Exception as exc:
        return _j({"error": str(exc)})


@mcp.tool()
def explain_query(datasource: str, sql: str, analyze: bool = False) -> str:
    """Get the execution plan for a read-only query.

    analyze=True executes the query for real timing (server must enable
    ALLOW_EXPLAIN_ANALYZE; supported on MySQL 8+/PostgreSQL)."""
    try:
        return _j(service.explain_query(datasource=datasource, sql=sql,
                                        analyze=analyze).model_dump())
    except Exception as exc:
        return _j({"error": str(exc)})


@mcp.tool()
def get_slow_queries(datasource: str, limit: int = 20, hours: int = 24) -> str:
    """Collect the heaviest queries from the engine's own store.

    MySQL: performance_schema digests; PostgreSQL: pg_stat_statements;
    Oracle: V$SQLAREA; SQL Server: DMVs; ClickHouse: system.query_log.
    Engines without a query store (SQLite/Hive/Spark) return guidance notes."""
    try:
        return _j(service.get_slow_queries(datasource=datasource,
                                           limit=limit, hours=hours).model_dump())
    except Exception as exc:
        return _j({"error": str(exc)})


@mcp.tool()
def verify_rewrite(datasource: str, original_sql: str, rewritten_sql: str,
                   max_rows: int = 10000) -> str:
    """Mandatory before delivering any rewrite: executes both SELECTs read-only
    and compares result sets (row count, columns, per-row content).

    Returns equivalent=true/false with diff samples (up to 10 rows per side).
    If equivalent is false, the rewrite silently changed semantics — fix it
    before presenting it to the user. Only SELECT/WITH statements are accepted."""
    try:
        return _j(service.verify_rewrite(datasource=datasource,
                                         original_sql=original_sql,
                                         rewritten_sql=rewritten_sql,
                                         max_rows=max_rows))
    except Exception as exc:
        return _j({"error": str(exc)})


@mcp.tool()
def suggest_indexes(datasource: str, sql: str) -> str:
    """Suggest index DDL for a query, aware of existing indexes.

    Equality columns first, then the first range column, then ORDER BY;
    skips suggestions already covered by an existing index prefix."""
    try:
        return _j([s.model_dump() for s in service.suggest_indexes(datasource, sql)])
    except Exception as exc:
        return _j({"error": str(exc)})


@mcp.tool()
def get_index_usage(datasource: str) -> str:
    """Index usage statistics with unused-index candidates for cleanup."""
    try:
        return _j(service.get_index_usage(datasource))
    except Exception as exc:
        return _j({"error": str(exc)})


@mcp.tool()
def get_table_stats(datasource: str, table: Optional[str] = None) -> str:
    """Row estimates and table sizes; pass table=None for all tables."""
    try:
        return _j([e.model_dump() for e in service.get_table_stats(datasource, table)])
    except Exception as exc:
        return _j({"error": str(exc)})


@mcp.tool()
def get_schema(datasource: str, table: Optional[str] = None) -> str:
    """Column and index metadata, needed before writing CREATE INDEX DDL."""
    try:
        return _j(service.get_schema(datasource, table).model_dump())
    except Exception as exc:
        return _j({"error": str(exc)})
