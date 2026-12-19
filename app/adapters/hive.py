"""Hive / Spark SQL adapter (HiveServer2 protocol; Spark ThriftServer compatible).

Uses pyhive for connectivity (installed via requirements-hive.txt, Linux only).
"""
from __future__ import annotations

from typing import Optional

from ..models import (
    ExplainResult,
    SchemaResult,
    SlowQueriesResult,
    TableStatsEntry,
)
from . import register
from .base import DatabaseAdapter


@register(["hive", "spark"])
class HiveAdapter(DatabaseAdapter):
    db_type = "hive"
    sqlglot_dialect = "hive"
    supports_slow_queries = False
    supports_analyze = False

    def __init__(self, engine, config):
        super().__init__(engine, config)
        if config.db_type == "spark":
            self.sqlglot_dialect = "spark"

    def explain(self, sql: str, analyze: bool = False) -> ExplainResult:
        warnings: list[str] = []
        if analyze:
            warnings.append("Hive/Spark have no EXPLAIN ANALYZE over HiveServer2; plan is an estimate.")
        with self.engine.connect() as conn:
            rows = conn.exec_driver_sql(f"EXPLAIN {sql}").fetchall()
        raw = "\n".join(str(r[0]) for r in rows)
        return ExplainResult(datasource=self.config.name, db_type=self.db_type,
                             mode="explain", structured=None, raw=raw, warnings=warnings)

    def slow_queries(self, limit: int = 20, hours: int = 24) -> SlowQueriesResult:
        return SlowQueriesResult(
            datasource=self.config.name, db_type=self.db_type, source="n/a",
            window_hours=hours,
            notes=["HiveServer2 does not expose a slow query store. For Spark, inspect the "
                   "Spark UI SQL tab or query the event log; for Hive, check YARN logs."],
        )

    def table_stats(self, table: Optional[str] = None) -> list[TableStatsEntry]:
        tables = [table] if table else [r["table"] for r in self._list_tables()]
        entries: list[TableStatsEntry] = []
        for t in tables[:100]:
            try:
                rows = self.fetch_all(f"DESCRIBE FORMATTED {t}")
                kv = {}
                for r in rows:
                    key = str(r.get("col_name") or "").strip().lower()
                    value = str(r.get("data_type") or r.get("comment") or "").strip()
                    if key.startswith("#") or not key:
                        continue
                    kv[key] = value
                entries.append(TableStatsEntry(
                    table=t,
                    row_estimate=int(kv["numrows"].split()[0]) if kv.get("numrows") else None,
                    size_bytes=int(kv["totalsize"].split()[0]) if kv.get("totalsize") else None,
                    extra={"location": kv.get("location"), "inputformat": kv.get("inputformat")},
                ))
            except Exception as exc:
                entries.append(TableStatsEntry(table=t, extra={"error": str(exc)}))
        return entries

    def _list_tables(self) -> list[dict]:
        return [{"table": r[0] if isinstance(r, (list, tuple)) else r.get("tab_name", "")}
                for r in self.fetch_all("SHOW TABLES")]

    def schema(self, table: Optional[str] = None) -> SchemaResult:
        """Inspector support on Hive is spotty; use SHOW TABLES / DESCRIBE."""
        result = SchemaResult(datasource=self.config.name, db_type=self.db_type)
        tables = [table] if table else [t["table"] for t in self._list_tables()]
        for t in tables[:50]:
            try:
                rows = self.fetch_all(f"DESCRIBE {t}")
                cols = []
                for r in rows:
                    name = str(r.get("col_name") or "").strip()
                    if not name or name.startswith("#"):
                        continue
                    cols.append({"column_name": name,
                                 "data_type": str(r.get("data_type") or "").strip()})
                result.tables[t] = cols
            except Exception as exc:
                result.tables[t] = [{"column_name": "<error>", "data_type": str(exc)}]
        return result
