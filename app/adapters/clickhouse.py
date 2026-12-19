"""ClickHouse adapter: system.query_log + EXPLAIN PLAN."""
from __future__ import annotations

from typing import Optional

from ..models import (
    ExplainResult,
    IndexUsageEntry,
    SlowQuery,
    SlowQueriesResult,
    TableStatsEntry,
)
from . import register
from .base import DatabaseAdapter


@register(["clickhouse"])
class ClickHouseAdapter(DatabaseAdapter):
    db_type = "clickhouse"
    sqlglot_dialect = "clickhouse"
    supports_slow_queries = True
    supports_analyze = False

    def explain(self, sql: str, analyze: bool = False) -> ExplainResult:
        warnings: list[str] = []
        if analyze:
            warnings.append("ClickHouse has no EXPLAIN ANALYZE; plan is an estimate.")
        with self.engine.connect() as conn:
            rows = conn.exec_driver_sql(f"EXPLAIN PLAN {sql}").fetchall()
        raw = "\n".join(str(r[0]) for r in rows)
        return ExplainResult(datasource=self.config.name, db_type=self.db_type,
                             mode="explain", structured=None, raw=raw, warnings=warnings)

    def slow_queries(self, limit: int = 20, hours: int = 24) -> SlowQueriesResult:
        limit, hours = int(limit), int(hours)
        result = SlowQueriesResult(datasource=self.config.name, db_type=self.db_type,
                                   source="system.query_log", window_hours=hours)
        try:
            rows = self.fetch_all(f"""
                SELECT query AS query_text,
                       query_duration_ms AS total_time_ms,
                       read_rows, read_bytes, result_rows,
                       memory_usage,
                       formatDateTime(event_time, '%Y-%m-%d %H:%M:%S') AS finished_at
                FROM system.query_log
                WHERE type = 'QueryFinish'
                  AND event_time > now() - INTERVAL {hours} HOUR
                  AND query NOT LIKE '%%system.%%'
                ORDER BY query_duration_ms DESC
                LIMIT {limit}
            """)
            result.queries = [
                SlowQuery(rank=i + 1, query_text=r.get("query_text") or "",
                          execution_count=None,
                          total_time_ms=r.get("total_time_ms"),
                          rows_returned=r.get("result_rows"),
                          extra={k: v for k, v in r.items() if k not in ("query_text", "total_time_ms", "result_rows")})
                for i, r in enumerate(rows)
            ]
            result.notes.append("Requires query_log enabled on the server "
                                "(log_queries=1) with sufficient retention.")
        except Exception as exc:
            result.notes.append(f"system.query_log access failed ({exc.__class__.__name__}): {exc}")
        return result

    def index_usage(self) -> list[IndexUsageEntry]:
        rows = self.fetch_all("""
            SELECT database, table, name, type, expr_parts
            FROM system.data_skipping_indices
            WHERE database = currentDatabase()
        """)
        entries = [IndexUsageEntry(
            table=r.get("table") or "", index_name=r.get("name") or "",
            columns=str(r.get("expr_parts") or "").split(","),
            extra={"type": r.get("type")},
        ) for r in rows]
        return entries

    def table_stats(self, table: Optional[str] = None) -> list[TableStatsEntry]:
        where = "AND table = :table" if table else ""
        rows = self.fetch_all(f"""
            SELECT table,
                   sum(rows) AS row_estimate,
                   sum(bytes_on_disk) AS size_bytes,
                   count() AS parts
            FROM system.parts
            WHERE active AND database = currentDatabase() {where}
            GROUP BY table ORDER BY size_bytes DESC
        """, {"table": table} if table else None)
        return [TableStatsEntry(table=r.get("table") or "", row_estimate=r.get("row_estimate"),
                                size_bytes=r.get("size_bytes"), extra={"parts": r.get("parts")})
                for r in rows]
