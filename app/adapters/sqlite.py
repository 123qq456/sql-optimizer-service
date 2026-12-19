"""SQLite adapter: EXPLAIN QUERY PLAN (embedded, no server-side slow query store)."""
from __future__ import annotations

from ..models import ExplainResult, IndexUsageEntry, SlowQueriesResult, TableStatsEntry
from . import register
from .base import DatabaseAdapter


@register(["sqlite"])
class SQLiteAdapter(DatabaseAdapter):
    db_type = "sqlite"
    sqlglot_dialect = "sqlite"
    supports_slow_queries = False
    supports_analyze = False  # EXPLAIN QUERY PLAN is an estimate

    def explain(self, sql: str, analyze: bool = False) -> ExplainResult:
        warnings: list[str] = []
        if analyze:
            warnings.append("SQLite has no EXPLAIN ANALYZE; EXPLAIN QUERY PLAN is a static estimate. "
                            "For runtime timing wrap the query with .timer on in sqlite3 CLI.")
        with self.engine.connect() as conn:
            rows = conn.exec_driver_sql(f"EXPLAIN QUERY PLAN {sql}").fetchall()
        # sqlite >=3.24 returns (id, parent, notused, detail); older (id, parent,
        # detail) — detail is always the last column
        nodes = [{"id": r[0], "parent": r[1], "detail": str(r[-1])} for r in rows]
        tree = self._build_tree(nodes)
        raw = "\n".join(n["detail"] for n in nodes)
        return ExplainResult(datasource=self.config.name, db_type=self.db_type,
                             mode="explain", structured=tree, raw=raw, warnings=warnings)

    @staticmethod
    def _build_tree(nodes: list[dict]) -> list[dict]:
        by_id = {n["id"]: {**n, "children": []} for n in nodes}
        roots = []
        for n in nodes:
            node = by_id[n["id"]]
            parent = by_id.get(n["parent"])
            if parent and node["id"] != n["parent"]:
                parent["children"].append(node)
            else:
                roots.append(node)
        return roots

    def slow_queries(self, limit: int = 20, hours: int = 24) -> SlowQueriesResult:
        return SlowQueriesResult(
            datasource=self.config.name, db_type=self.db_type, source="n/a",
            window_hours=hours,
            notes=["SQLite is an embedded database without a server-side slow query store. "
                   "Use EXPLAIN QUERY PLAN via optimize_sql, and sqlite3 .timer for wall-clock timing."],
        )

    def index_usage(self) -> list[IndexUsageEntry]:
        return []
