"""Oracle adapter: EXPLAIN PLAN + dbms_xplan, v$sqlarea top SQL (oracledb thin)."""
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


@register(["oracle"])
class OracleAdapter(DatabaseAdapter):
    db_type = "oracle"
    sqlglot_dialect = "oracle"
    supports_slow_queries = True
    supports_analyze = False  # EXPLAIN PLAN does not execute; no native EXPLAIN ANALYZE

    def explain(self, sql: str, analyze: bool = False) -> ExplainResult:
        warnings: list[str] = []
        if analyze:
            warnings.append("Oracle has no EXPLAIN ANALYZE; plan estimated via EXPLAIN PLAN without execution.")
        with self.engine.connect() as conn:
            conn.exec_driver_sql(f"EXPLAIN PLAN FOR {sql}")
            rows = conn.exec_driver_sql(
                "SELECT * FROM TABLE(DBMS_XPLAN.DISPLAY(NULL, NULL, 'TYPICAL'))").fetchall()
        raw = "\n".join(str(r[0]) for r in rows if r[0] is not None)
        return ExplainResult(datasource=self.config.name, db_type=self.db_type,
                             mode="explain", structured=None, raw=raw, warnings=warnings)

    def slow_queries(self, limit: int = 20, hours: int = 24) -> SlowQueriesResult:
        limit, hours = int(limit), int(hours)
        result = SlowQueriesResult(datasource=self.config.name, db_type=self.db_type,
                                   source="V$SQLAREA", window_hours=hours)
        try:
            rows = self.fetch_all(f"""
                SELECT * FROM (
                    SELECT ROUND(ELAPSED_TIME/1000000, 2) AS total_time_ms,
                           EXECUTIONS AS execution_count,
                           ROUND(ELAPSED_TIME/NULLIF(EXECUTIONS,0)/1000000, 2) AS mean_time_ms,
                           ROUND(DISK_READS/NULLIF(EXECUTIONS,0)) AS disk_reads_per_exec,
                           BUFFER_GETS, DISK_READS,
                           DBMS_LOB.SUBSTR(SQL_FULLTEXT, 2000, 1) AS query_text,
                           PARSING_SCHEMA_NAME AS schema_name
                    FROM V$SQLAREA
                    WHERE EXECUTIONS > 0 AND COMMAND_TYPE = 3
                    ORDER BY ELAPSED_TIME DESC
                ) WHERE ROWNUM <= {limit}
            """)
            result.queries = [
                SlowQuery(rank=i + 1, query_text=r.get("query_text") or "",
                          execution_count=r.get("execution_count"),
                          total_time_ms=r.get("total_time_ms"), mean_time_ms=r.get("mean_time_ms"),
                          extra={k: v for k, v in r.items() if k not in
                                 ("query_text", "execution_count", "total_time_ms", "mean_time_ms")})
                for i, r in enumerate(rows)
            ]
            result.notes.append("V$SQLAREA is cumulative in the shared pool (flushes on restart); "
                                "for historical windows use AWR/ASH if licensed.")
        except Exception as exc:
            result.notes.append(f"V$SQLAREA access failed ({exc.__class__.__name__}); "
                                "grant SELECT_CATALOG_ROLE or query from a DBA account.")
        return result

    def index_usage(self) -> list[IndexUsageEntry]:
        entries: list[IndexUsageEntry] = []
        try:
            rows = self.fetch_all("""
                SELECT i.TABLE_NAME, i.INDEX_NAME, i.UNIQUENESS,
                       LISTAGG(ic.COLUMN_NAME, ',') WITHIN GROUP (ORDER BY ic.COLUMN_POSITION) AS cols
                FROM USER_INDEXES i JOIN USER_IND_COLUMNS ic ON ic.INDEX_NAME = i.INDEX_NAME
                GROUP BY i.TABLE_NAME, i.INDEX_NAME, i.UNIQUENESS
            """)
            try:
                usage = {r["NAME"]: r for r in self.fetch_all(
                    "SELECT NAME, TOTAL_ACCESS_COUNT FROM V$INDEX_USAGE_STATISTICS")}
            except Exception:
                usage = {}
            for r in rows:
                u = usage.get(r.get("INDEX_NAME") or "")
                entries.append(IndexUsageEntry(
                    table=r.get("TABLE_NAME") or "", index_name=r.get("INDEX_NAME") or "",
                    columns=(r.get("cols") or "").split(",") if r.get("cols") else [],
                    reads=u.get("TOTAL_ACCESS_COUNT") if u else None,
                    unused=(u.get("TOTAL_ACCESS_COUNT") == 0) if u else None,
                    extra={"uniqueness": r.get("UNIQUENESS"),
                           "usage_source": "v$index_usage_statistics" if u else "not monitored"},
                ))
        except Exception as exc:
            return []
        return entries

    def table_stats(self, table: Optional[str] = None) -> list[TableStatsEntry]:
        where = "AND t.TABLE_NAME = :table" if table else ""
        rows = self.fetch_all(f"""
            SELECT t.TABLE_NAME, t.NUM_ROWS AS row_estimate,
                   (SELECT ROUND(SUM(s.BYTES)) FROM USER_SEGMENTS s
                    WHERE s.SEGMENT_NAME = t.TABLE_NAME) AS size_bytes,
                   t.LAST_ANALYZED
            FROM USER_TABLES t WHERE 1=1 {where}
            ORDER BY t.NUM_ROWS DESC NULLS LAST
        """, {"table": table.upper()} if table else None)
        return [TableStatsEntry(table=r.get("TABLE_NAME") or "", row_estimate=r.get("row_estimate"),
                                size_bytes=r.get("size_bytes"),
                                extra={"last_analyzed": str(r.get("LAST_ANALYZED"))})
                for r in rows]

    def server_version(self) -> str:
        try:
            return str(self.fetch_one("SELECT BANNER FROM V$VERSION WHERE BANNER LIKE 'Oracle%'")["BANNER"])
        except Exception:
            return super().server_version()
