"""SQL Server adapter: DMV top SQL (sys.dm_exec_query_stats) + SHOWPLAN_XML."""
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


@register(["mssql", "sqlserver"])
class MssqlAdapter(DatabaseAdapter):
    db_type = "mssql"
    sqlglot_dialect = "tsql"
    supports_slow_queries = True
    supports_analyze = False  # SHOWPLAN_XML estimates; real execution stats need profiler/XE

    def explain(self, sql: str, analyze: bool = False) -> ExplainResult:
        warnings: list[str] = []
        if analyze:
            warnings.append("SQL Server SHOWPLAN_XML is an estimate without execution; "
                            "for actual runtime stats use SET STATISTICS TIME/PROFILE in a query window.")
        with self.engine.connect() as conn:
            conn.exec_driver_sql("SET SHOWPLAN_XML ON")
            rows = conn.exec_driver_sql(sql).fetchall()
        raw = str(rows[0][0]) if rows else None
        return ExplainResult(datasource=self.config.name, db_type=self.db_type,
                             mode="explain", structured=None, raw=raw, warnings=warnings)

    def slow_queries(self, limit: int = 20, hours: int = 24) -> SlowQueriesResult:
        limit, hours = int(limit), int(hours)
        result = SlowQueriesResult(datasource=self.config.name, db_type=self.db_type,
                                   source="sys.dm_exec_query_stats", window_hours=hours)
        try:
            rows = self.fetch_all(f"""
                SELECT TOP {limit}
                    st.text AS query_text,
                    qs.execution_count,
                    ROUND(qs.total_worker_time/1000.0, 2) AS total_time_ms,
                    ROUND(qs.total_worker_time/1000.0/NULLIF(qs.execution_count,0), 2) AS mean_time_ms,
                    ROUND(qs.max_worker_time/1000.0, 2) AS max_time_ms,
                    qs.total_logical_reads AS rows_examined,
                    qs.last_execution_time
                FROM sys.dm_exec_query_stats qs
                CROSS APPLY sys.dm_exec_sql_text(qs.sql_handle) st
                WHERE qs.last_execution_time > DATEADD(HOUR, -{hours}, GETDATE())
                  AND st.text NOT LIKE '%%sys.dm_exec_query_stats%%'
                ORDER BY qs.total_worker_time DESC
            """)
            result.queries = [
                SlowQuery(rank=i + 1, query_text=r.get("query_text") or "",
                          execution_count=r.get("execution_count"),
                          total_time_ms=r.get("total_time_ms"), mean_time_ms=r.get("mean_time_ms"),
                          max_time_ms=r.get("max_time_ms"), rows_examined=r.get("rows_examined"),
                          extra={"last_execution_time": str(r.get("last_execution_time"))})
                for i, r in enumerate(rows)
            ]
            result.notes.append("worker_time is CPU time; add total_elapsed_time for wall-clock sorting "
                                "if VIEW SERVER STATE grants allow.")
        except Exception as exc:
            result.notes.append(f"DMV access failed ({exc.__class__.__name__}); requires VIEW SERVER STATE.")
        return result

    def index_usage(self) -> list[IndexUsageEntry]:
        rows = self.fetch_all("""
            SELECT OBJECT_SCHEMA_NAME(ix.object_id) AS schema_name,
                   OBJECT_NAME(ix.object_id) AS table_name,
                   ix.name AS index_name,
                   COALESCE(us.user_seeks,0)+COALESCE(us.user_scans,0)+COALESCE(us.user_lookups,0) AS reads,
                   COALESCE(us.user_updates,0) AS writes,
                   ps.row_count, ps.reserved_page_count * 8 * 1024 AS size_bytes
            FROM sys.indexes ix
            LEFT JOIN sys.dm_db_index_usage_stats us
              ON us.object_id = ix.object_id AND us.index_id = ix.index_id
                 AND us.database_id = DB_ID()
            LEFT JOIN sys.dm_db_partition_stats ps
              ON ps.object_id = ix.object_id AND ps.index_id = ix.index_id
            WHERE ix.object_id > 100 AND ix.name IS NOT NULL
            ORDER BY reads ASC
        """)
        return [IndexUsageEntry(
            schema_name=r.get("schema_name"), table=r.get("table_name") or "",
            index_name=r.get("index_name") or "", reads=r.get("reads"), writes=r.get("writes"),
            size_bytes=r.get("size_bytes"), unused=(r.get("reads") or 0) == 0,
        ) for r in rows]

    def table_stats(self, table: Optional[str] = None) -> list[TableStatsEntry]:
        where = "AND t.name = :table" if table else ""
        rows = self.fetch_all(f"""
            SELECT SCHEMA_NAME(t.schema_id) AS schema_name, t.name AS table_name,
                   SUM(ps.row_count) AS row_estimate,
                   SUM(ps.reserved_page_count) * 8 * 1024 AS size_bytes
            FROM sys.tables t
            JOIN sys.dm_db_partition_stats ps ON ps.object_id = t.object_id AND ps.index_id IN (0, 1)
            WHERE 1=1 {where}
            GROUP BY t.name, t.schema_id
            ORDER BY SUM(ps.reserved_page_count) DESC
        """, {"table": table} if table else None)
        return [TableStatsEntry(schema_name=r.get("schema_name"), table=r.get("table_name") or "",
                                row_estimate=r.get("row_estimate"), size_bytes=r.get("size_bytes"))
                for r in rows]
