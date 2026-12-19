"""Abstract adapter interface.

Each concrete adapter translates one database family into the unified
models: explain / slow_queries / index_usage / table_stats / schema.

The base class provides SQLAlchemy-inspector based generic implementations
for schema and index metadata so concrete adapters stay small.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.engine import Engine

from ..config import DataSourceConfig
from ..models import (
    ExplainResult,
    IndexUsageEntry,
    SchemaResult,
    SlowQueriesResult,
    TableStatsEntry,
)


class DatabaseAdapter(ABC):
    db_type: str = "unknown"
    sqlglot_dialect: str = "mysql"  # dialect name used by sqlglot for parsing
    supports_slow_queries: bool = False

    def __init__(self, engine: Engine, config: DataSourceConfig):
        self.engine = engine
        self.config = config

    # ---------------- helpers ----------------
    def fetch_all(self, sql: str, params: Optional[dict] = None) -> list[dict]:
        with self.engine.connect() as conn:
            result = conn.execute(text(sql), params or {})
            keys = result.keys()
            return [dict(zip(keys, row)) for row in result.fetchall()]

    def fetch_one(self, sql: str, params: Optional[dict] = None) -> Optional[dict]:
        rows = self.fetch_all(sql, params)
        return rows[0] if rows else None

    # ---------------- interface ----------------
    @abstractmethod
    def explain(self, sql: str, analyze: bool = False) -> ExplainResult: ...

    def slow_queries(self, limit: int = 20, hours: int = 24) -> SlowQueriesResult:
        return SlowQueriesResult(
            datasource=self.config.name,
            db_type=self.db_type,
            source="n/a",
            window_hours=hours,
            notes=[f"{self.db_type} does not expose a server-side slow query store; "
                   "run the SQL through optimize_sql/analyze_sql for static and plan analysis."],
        )

    def index_usage(self) -> list[IndexUsageEntry]:
        return []

    def table_stats(self, table: Optional[str] = None) -> list[TableStatsEntry]:
        return self._generic_table_stats(table)

    # ---------------- generic schema via SQLAlchemy inspector ----------------
    def schema(self, table: Optional[str] = None) -> SchemaResult:
        from sqlalchemy import inspect as sa_inspect
        insp = sa_inspect(self.engine)
        tables = insp.get_table_names()
        if table:
            wanted = table.lower()
            tables = [t for t in tables if t.lower() == wanted]
        result = SchemaResult(datasource=self.config.name, db_type=self.db_type)
        for t in tables[:50]:
            try:
                cols = [
                    {
                        "column_name": c["name"],
                        "data_type": str(c.get("type")),
                        "nullable": c.get("nullable"),
                        "key": "PK" if c.get("primary_key") else None,
                    }
                    for c in insp.get_columns(t)
                ]
                result.tables[t] = cols
                idxs = insp.get_indexes(t)
                pk = insp.get_pk_constraint(t)
                index_list = [{"name": i["name"], "columns": i.get("column_names", []), "unique": i.get("unique")} for i in idxs]
                if pk and pk.get("constrained_columns"):
                    index_list.append({"name": "PRIMARY KEY", "columns": pk["constrained_columns"], "unique": True})
                result.indexes[t] = index_list
            except Exception as exc:  # dialects without full inspector support
                result.tables[t] = [{"column_name": "<error>", "data_type": str(exc)}]
        return result

    def indexes_for_tables(self, tables: list[str]) -> dict[str, list[dict]]:
        """Existing index metadata used by the advisor to avoid duplicate advice."""
        from sqlalchemy import inspect as sa_inspect
        insp = sa_inspect(self.engine)
        available = {t.lower(): t for t in insp.get_table_names()}
        out: dict[str, list[dict]] = {}
        for table in tables:
            real = available.get(table.lower())
            if not real:
                continue
            entries: list[dict] = []
            try:
                pk = insp.get_pk_constraint(real)
                if pk and pk.get("constrained_columns"):
                    entries.append({"name": "PK", "columns": pk["constrained_columns"], "unique": True})
                for i in insp.get_indexes(real):
                    entries.append({"name": i.get("name"), "columns": i.get("column_names", []), "unique": i.get("unique")})
            except Exception:
                pass
            out[table] = entries
        return out

    # ---------------- generic table stats (row counts are expensive; use estimates) ----
    def _generic_table_stats(self, table: Optional[str] = None) -> list[TableStatsEntry]:
        result: list[TableStatsEntry] = []
        schema = self.schema(table)
        for t in schema.tables:
            entry = TableStatsEntry(table=t)
            try:
                with self.engine.connect() as conn:
                    count = conn.execute(text(f'SELECT COUNT(*) FROM "{t}"')).scalar()
                    entry.row_estimate = int(count)
            except Exception as exc:
                entry.extra["error"] = str(exc)
            result.append(entry)
        return result

    def server_version(self) -> str:
        try:
            with self.engine.connect() as conn:
                return str(conn.execute(text("SELECT VERSION()")).scalar())
        except Exception:
            return "unknown"

    def quote_ident(self, name: str) -> str:
        return '"' + name.replace('"', '""') + '"'
