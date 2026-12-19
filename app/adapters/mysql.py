"""MySQL adapter: performance_schema digests + EXPLAIN FORMAT=JSON."""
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


@register(["mysql"])
class MySQLAdapter(DatabaseAdapter):
    db_type = "mysql"
    sqlglot_dialect = "mysql"
    supports_slow_queries = True
    supports_analyze = True

    def explain(self, sql: str, analyze: bool = False) -> ExplainResult:
        warnings: list[str] = []
        if analyze:
            # MySQL 8.0.18+: EXPLAIN ANALYZE actually executes; output is a tree string.
            with self.engine.connect() as conn:
                rows = conn.exec_driver_sql(f"EXPLAIN ANALYZE {sql}").fetchall()
            raw = "\n".join(str(r[0]) for r in rows)
            return ExplainResult(datasource=self.config.name, db_type=self.db_type,
                                 mode="explain_analyze", structured=None, raw=raw, warnings=warnings)
        with self.engine.connect() as conn:
            raw = conn.exec_driver_sql(f"EXPLAIN FORMAT=JSON {sql}").scalar()
        structured = None
        if isinstance(raw, str):
            try:
                structured = json.loads(raw)
            except json.JSONDecodeError:
                warnings.append("could not parse EXPLAIN JSON output")
        return ExplainResult(datasource=self.config.name, db_type=self.db_type,
                             mode="explain", structured=structured, raw=raw, warnings=warnings)

    def slow_queries(self, limit: int = 20, hours: int = 24) -> SlowQueriesResult:
        limit = int(limit)
        hours = int(hours)
        result = SlowQueriesResult(datasource=self.config.name, db_type=self.db_type,
                                   source="performance_schema.events_statements_summary_by_digest",
                                   window_hours=hours)
        try:
            rows = self.fetch_all(f"""
                SELECT DIGEST_TEXT AS query_text,
                       COUNT_STAR AS execution_count,
                       ROUND(SUM_TIMER_WAIT/1e12, 2)  AS total_time_ms,
                       ROUND(AVG_TIMER_WAIT/1e12, 2)  AS mean_time_ms,
                       ROUND(MAX_TIMER_WAIT/1e12, 2)  AS max_time_ms,
                       SUM_ROWS_EXAMINED AS rows_examined,
                       SUM_ROWS_SENT AS rows_returned,
                       ROUND(SUM_ROWS_EXAMINED/NULLIF(COUNT_STAR,0)) AS avg_rows_examined
                FROM performance_schema.events_statements_summary_by_digest
                WHERE DIGEST_TEXT LIKE 'SELECT%%'
                ORDER BY SUM_TIMER_WAIT DESC
                LIMIT {limit}
            """)
            result.queries = [
                SlowQuery(rank=i + 1, query_text=r.get("query_text") or "",
                          execution_count=r.get("execution_count"),
                          total_time_ms=r.get("total_time_ms"),
                          mean_time_ms=r.get("mean_time_ms"),
                          max_time_ms=r.get("max_time_ms"),
                          rows_examined=r.get("rows_examined"),
                          rows_returned=r.get("rows_returned"),
                          extra={"avg_rows_examined": r.get("avg_rows_examined")})
                for i, r in enumerate(rows)
            ]
            result.notes.append("Digest table is cumulative since server restart; "
                                "enable slow_query_log for time-windowed capture.")
            return result
        except Exception as exc:
            result.notes.append(f"performance_schema unavailable ({exc.__class__.__name__}: {exc}); "
                                "trying mysql.slow_log")
        try:
            rows = self.fetch_all(f"""
                SELECT CAST(sql_text AS CHAR) AS query_text,
                       query_time AS query_time, rows_examined, rows_sent
                FROM mysql.slow_log ORDER BY query_time DESC LIMIT {limit}
            """)
            result.source = "mysql.slow_log"
            result.queries = [
                SlowQuery(rank=i + 1, query_text=r.get("query_text") or "",
                          rows_examined=r.get("rows_examined"), rows_returned=r.get("rows_sent"),
                          extra={"query_time": str(r.get("query_time"))})
                for i, r in enumerate(rows)
            ]
            return result
        except Exception as exc:
            result.notes.append(f"mysql.slow_log unavailable ({exc}); enable slow_query_log=ON "
                                "and log_output=TABLE, or grant access to performance_schema.")
        return result

    def index_usage(self) -> list[IndexUsageEntry]:
        rows = self.fetch_all("""
            SELECT OBJECT_SCHEMA AS schema_name, OBJECT_NAME AS table_name,
                   INDEX_NAME, COUNT_STAR AS total_access, COUNT_READ, COUNT_WRITE
            FROM performance_schema.table_io_waits_summary_by_index_usage
            WHERE INDEX_NAME IS NOT NULL AND OBJECT_SCHEMA = DATABASE()
            ORDER BY COUNT_STAR ASC
        """)
        columns_map = self._index_columns()
        out: list[IndexUsageEntry] = []
        for r in rows:
            idx = r.get("INDEX_NAME") or ""
            out.append(IndexUsageEntry(
                schema_name=r.get("schema_name"), table=r.get("table_name") or "",
                index_name=idx,
                columns=columns_map.get((r.get("table_name") or "", idx), []),
                reads=r.get("COUNT_READ"), writes=r.get("COUNT_WRITE"),
                size_bytes=None, unused=(r.get("total_access") or 0) == 0,
                extra={k: v for k, v in r.items() if k not in
                       ("schema_name", "table_name", "INDEX_NAME", "COUNT_READ", "COUNT_WRITE", "total_access")},
            ))
        return out

    def _index_columns(self) -> dict[tuple[str, str], list[str]]:
        rows = self.fetch_all("""
            SELECT TABLE_NAME, INDEX_NAME, GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX) AS cols
            FROM information_schema.statistics
            WHERE TABLE_SCHEMA = DATABASE()
            GROUP BY TABLE_NAME, INDEX_NAME
        """)
        return {(r["TABLE_NAME"], r["INDEX_NAME"]): (r.get("cols") or "").split(",") for r in rows}

    def table_stats(self, table: Optional[str] = None) -> list[TableStatsEntry]:
        where = f"AND TABLE_NAME = '{table.replace(chr(39), '')}'" if table else ""
        rows = self.fetch_all(f"""
            SELECT TABLE_NAME, TABLE_ROWS, ROUND((DATA_LENGTH+INDEX_LENGTH)) AS size_bytes,
                   ROUND(DATA_LENGTH/1024/1024, 1) AS data_mb, ROUND(INDEX_LENGTH/1024/1024, 1) AS index_mb
            FROM information_schema.tables
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE='BASE TABLE' {where}
            ORDER BY (DATA_LENGTH+INDEX_LENGTH) DESC
        """)
        return [TableStatsEntry(table=r["TABLE_NAME"], row_estimate=r.get("TABLE_ROWS"),
                                size_bytes=r.get("size_bytes"),
                                extra={"data_mb": r.get("data_mb"), "index_mb": r.get("index_mb")})
                for r in rows]
