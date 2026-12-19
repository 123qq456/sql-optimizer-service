"""Orchestration: one entry point per tool, shared by REST and MCP."""
from __future__ import annotations

from typing import Optional

from sqlglot import exp

from ..adapters import get_adapter
from ..analyzer.antipatterns import run_checks
from ..analyzer.index_advisor import dedupe_unused_index_report, suggest_indexes
from ..analyzer.sql_parser import ParsedSQL, ParseError, is_read_statement, parse_sql
from ..config import ServiceSettings
from ..models import (
    ExplainResult,
    IndexSuggestion,
    OptimizeReport,
    SchemaResult,
    Severity,
    SlowQueriesResult,
    TableStatsEntry,
)
from ..registry import Registry

METHODOLOGY = [
    "1. Identify — collect slow queries via get_slow_queries (or your APM).",
    "2. Analyze — inspect the execution plan via explain_query; find full scans / wrong join order.",
    "3. Optimize — apply anti-pattern fixes and index suggestions from this report.",
    "4. Test — verify improvements with realistic data volumes, compare before/after plans.",
    "5. Monitor — keep tracking; set alerts for regression.",
    "6. Iterate — review indexes and query patterns regularly.",
]


class OptimizerService:
    def __init__(self, registry: Registry, settings: ServiceSettings):
        self.registry = registry
        self.settings = settings

    # ---------- helpers ----------
    def _dialect_for(self, datasource: Optional[str]) -> str:
        if datasource and self.registry.has(datasource):
            cfg = self.registry.get(datasource)
            from ..analyzer.sql_parser import DIALECTS
            return DIALECTS.get(cfg.db_type.lower(), "mysql")
        return "mysql"

    def _adapter(self, datasource: str):
        cfg = self.registry.get(datasource)
        engine = self.registry.engine(datasource)
        return get_adapter(cfg.db_type, engine, cfg)

    @staticmethod
    def _require_read(parsed: ParsedSQL, action: str) -> None:
        for stmt in parsed.statements:
            if not is_read_statement(stmt):
                raise PermissionError(f"{action} only accepts read-only statements "
                                      "(SELECT / WITH / UNION); write or DDL detected.")

    # ---------- tools ----------
    def analyze_sql(self, sql: str, db_type: str = "mysql",
                    include_info: bool = True) -> OptimizeReport:
        parsed = parse_sql(sql, db_type)
        findings = run_checks(parsed, include_info=include_info)
        severity_counts = {}
        for f in findings:
            severity_counts[f.severity.value] = severity_counts.get(f.severity.value, 0) + 1
        return OptimizeReport(
            db_type=db_type, sql=sql, statement_count=len(parsed.statements),
            findings=findings,
            summary={"severity_counts": severity_counts,
                     "dialect": parsed.dialect,
                     "note": "static analysis only — no database connection was used"},
            methodology=METHODOLOGY,
        )

    def suggest_indexes(self, datasource: str, sql: str) -> list[IndexSuggestion]:
        cfg = self.registry.get(datasource)
        parsed = parse_sql(sql, cfg.db_type)
        adapter = self._adapter(datasource)
        tables: set[str] = set()
        from ..analyzer.sql_parser import statement_tables
        for stmt in parsed.statements:
            tables.update(statement_tables(stmt))
        existing = adapter.indexes_for_tables(sorted(tables))
        return suggest_indexes(parsed, existing, db_type=cfg.db_type)

    def explain_query(self, datasource: str, sql: str, analyze: bool = False) -> ExplainResult:
        cfg = self.registry.get(datasource)
        parsed = parse_sql(sql, cfg.db_type)
        self._require_read(parsed, "explain_query")
        if analyze:
            if not self.settings.allow_explain_analyze:
                raise PermissionError(
                    "EXPLAIN ANALYZE actually executes the query; it is disabled. "
                    "Set ALLOW_EXPLAIN_ANALYZE=true on the service to enable it.")
            from ..adapters import ADAPTERS
            adapter_cls = ADAPTERS[cfg.db_type.lower()]
            if not getattr(adapter_cls, "supports_analyze", False):
                pass  # adapter adds its own warning and falls back to estimate
        adapter = self._adapter(datasource)
        return adapter.explain(sql, analyze=analyze)

    def get_slow_queries(self, datasource: str, limit: Optional[int] = None,
                         hours: Optional[int] = None) -> SlowQueriesResult:
        cfg = self.registry.get(datasource)
        adapter = self._adapter(datasource)
        return adapter.slow_queries(
            limit or self.settings.default_slow_query_limit,
            hours or self.settings.default_window_hours,
        )

    def get_index_usage(self, datasource: str) -> dict:
        adapter = self._adapter(datasource)
        entries = adapter.index_usage()
        return {
            "datasource": datasource,
            "db_type": adapter.db_type,
            "entries": [e.model_dump() for e in entries],
            "unused_candidates": dedupe_unused_index_report(entries),
            "note": "reads/writes are cumulative since the engine's statistics reset",
        }

    def get_table_stats(self, datasource: str, table: Optional[str] = None) -> list[TableStatsEntry]:
        adapter = self._adapter(datasource)
        return adapter.table_stats(table)

    def get_schema(self, datasource: str, table: Optional[str] = None) -> SchemaResult:
        adapter = self._adapter(datasource)
        return adapter.schema(table)

    def optimize_sql(self, datasource: Optional[str], sql: str) -> OptimizeReport:
        """Full pipeline: parse -> anti-patterns -> explain -> index suggestions."""
        db_type = "mysql"
        adapter = None
        if datasource:
            cfg = self.registry.get(datasource)
            db_type = cfg.db_type
            adapter = self._adapter(datasource)
        parsed = parse_sql(sql, db_type)
        findings = run_checks(parsed)

        explain_result = None
        suggestions: list[IndexSuggestion] = []
        read_sqls: list[str] = []
        for stmt in parsed.statements:
            if is_read_statement(stmt):
                read_sqls.append(stmt.sql(dialect=parsed.dialect))

        if adapter and read_sqls:
            # explain the largest statement (rough heuristic: the longest SQL text)
            target = max(read_sqls, key=len)
            try:
                explain_result = adapter.explain(target, analyze=False)
            except Exception as exc:
                explain_result = ExplainResult(
                    datasource=datasource, db_type=db_type, mode="explain",
                    raw=None, warnings=[f"explain failed: {exc.__class__.__name__}: {exc}"])

            try:
                tables: set[str] = set()
                from ..analyzer.sql_parser import statement_tables
                for stmt in parsed.statements:
                    if isinstance(stmt, (exp.Select, exp.Union, exp.Insert)):
                        tables.update(statement_tables(stmt))
                existing = adapter.indexes_for_tables(sorted(tables))
                suggestions = suggest_indexes(parsed, existing, db_type=db_type)
            except Exception as exc:
                findings.append(type(findings[0])(
                    rule_id="ADV999", severity=Severity.info,
                    title="index advisor skipped",
                    description=f"advisor could not read metadata: {exc}",
                    suggestion="grant metadata access or run analyze_sql without a datasource",
                    location="whole script"))
        elif not adapter:
            findings.append(type(findings[0])(
                rule_id="ADV998", severity=Severity.info,
                title="no datasource given — static analysis only",
                description="Without a datasource the tool cannot fetch the real execution plan "
                            "or existing index metadata.",
                suggestion="Re-run optimize_sql with a datasource name for plan + index advice.",
                location="whole script"))

        severity_counts = {}
        for f in findings:
            severity_counts[f.severity.value] = severity_counts.get(f.severity.value, 0) + 1
        unresolved = [s for s in suggestions if not s.already_exists]

        return OptimizeReport(
            datasource=datasource, db_type=db_type, sql=sql,
            statement_count=len(parsed.statements),
            findings=findings, explain=explain_result, index_suggestions=suggestions,
            methodology=METHODOLOGY,
            summary={
                "severity_counts": severity_counts,
                "dialect": parsed.dialect,
                "index_suggestions_new": len(unresolved),
                "index_suggestions_existing": len(suggestions) - len(unresolved),
            })
