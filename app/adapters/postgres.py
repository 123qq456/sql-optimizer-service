"""PostgreSQL adapter: pg_stat_statements + EXPLAIN (FORMAT JSON)."""
from __future__ import annotations

import json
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


@register(["postgresql"])
class PostgresAdapter(DatabaseAdapter):
    db_type = "postgresql"
    sqlglot_dialect = "postgres"
    supports_slow_queries = True
    supports_analyze = True

    def explain(self, sql: str, analyze: bool = False) -> ExplainResult:
        opts = "ANALYZE, " if analyze else ""
        with self.engine.connect() as conn:
            rows = conn.exec_driver_sql(f"EXPLAIN ({opts}FORMAT JSON, VERBOSE) {sql}").fetchall()
        raw = rows[0][0] if rows else None  # single row/column containing the JSON array
        structured = None
        if isinstance(raw, (list, dict)):
            structured = raw
        elif isinstance(raw, str):
            try:
                structured = json.loads(raw)
            except json.JSONDecodeError:
                structured = None
        return ExplainResult(datasource=self.config.name, db_type=self.db_type,
                             mode="explain_analyze" if analyze else "explain",
                             structured=structured, raw=raw)

    def slow_queries(self, limit: int = 20, hours: int = 24) -> SlowQueriesResult:
        limit, hours = int(limit), int(hours)
        result = SlowQueriesResult(datasource=self.config.name, db_type=self.db_type,
                                   source="pg_stat_statements", window_hours=hours)
        ext = self.fetch_one("SELECT 1 AS ok FROM pg_extension WHERE extname = 'pg_stat_statements'")
        if not ext:
            result.notes.append("extension pg_stat_statements is not installed. Run: "
                                "CREATE EXTENSION pg_stat_statements; and preload it via shared_preload_libraries.")
            return result
        # PG13 renamed total_time -> total_exec_time
        cols = {r["column_name"] for r in self.fetch_all(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'pg_stat_statements'")}
        total = "total_exec_time" if "total_exec_time" in cols else "total_time"
        mean = "mean_exec_time" if "mean_exec_time" in cols else "mean_time"
        maxc = "max_exec_time" if "max_exec_time" in cols else "max_time"
        try:
            rows = self.fetch_all(f"""
                SELECT query AS query_text, calls AS execution_count,
                       ROUND({total}::numeric, 2) AS total_time_ms,
                       ROUND({mean}::numeric, 2) AS mean_time_ms,
                       ROUND({maxc}::numeric, 2) AS max_time_ms,
                       rows AS rows_returned,
                       shared_blks_read + shared_blks_hit AS blocks_touched
                FROM pg_stat_statements
                WHERE query ILIKE 'select%%'
                ORDER BY {total} DESC
                LIMIT {limit}
            """)
        except Exception as exc:
            result.notes.append(f"pg_stat_statements query failed ({exc}); grant EXECUTE or adjust privileges.")
            return result
        result.queries = [
            SlowQuery(rank=i + 1, query_text=r.get("query_text") or "",
                      execution_count=r.get("execution_count"),
                      total_time_ms=r.get("total_time_ms"), mean_time_ms=r.get("mean_time_ms"),
                      max_time_ms=r.get("max_time_ms"), rows_returned=r.get("rows_returned"),
                      extra={"blocks_touched": r.get("blocks_touched")})
            for i, r in enumerate(rows)
        ]
        result.notes.append("pg_stat_statements is cumulative since last reset (pg_stat_statements_reset()); "
                            "no time window applied.")
        return result

    def index_usage(self) -> list[IndexUsageEntry]:
        rows = self.fetch_all("""
            SELECT n.nspname AS schema_name, c.relname AS table_name, i.relname AS index_name,
                   s.idx_scan AS reads,
                   pg_relation_size(i.oid) AS size_bytes,
                   COALESCE(t.n_tup_ins,0)+COALESCE(t.n_tup_upd,0)+COALESCE(t.n_tup_del,0) AS writes,
                   pg_get_indexdef(i.oid) AS index_def
            FROM pg_stat_user_indexes s
            JOIN pg_class i ON i.oid = s.indexrelid
            JOIN pg_class c ON c.oid = s.relid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            LEFT JOIN pg_stat_user_tables t ON t.relid = s.relid
            ORDER BY s.idx_scan ASC, size_bytes DESC
        """)
        return [IndexUsageEntry(
            schema_name=r.get("schema_name"), table=r.get("table_name") or "",
            index_name=r.get("index_name") or "", reads=r.get("reads"), writes=r.get("writes"),
            size_bytes=r.get("size_bytes"), unused=(r.get("reads") or 0) == 0,
            extra={"index_def": r.get("index_def")},
        ) for r in rows]

    def table_stats(self, table: Optional[str] = None) -> list[TableStatsEntry]:
        where = "AND c.relname = :table" if table else ""
        rows = self.fetch_all(f"""
            SELECT n.nspname AS schema_name, c.relname AS table_name,
                   GREATEST(c.reltuples, 0)::bigint AS row_estimate,
                   pg_total_relation_size(c.oid) AS size_bytes
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind = 'r' AND n.nspname = current_schema() {where}
            ORDER BY pg_total_relation_size(c.oid) DESC
        """, {"table": table} if table else None)
        return [TableStatsEntry(schema_name=r.get("schema_name"), table=r.get("table_name") or "",
                                row_estimate=r.get("row_estimate"), size_bytes=r.get("size_bytes"))
                for r in rows]
