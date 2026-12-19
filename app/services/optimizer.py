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
    "4. Test — run verify_rewrite on the rewritten SQL to prove the result set is unchanged, "
    "then compare plans/exection time with realistic data volumes.",
    "5. Monitor — keep tracking; set alerts for regression.",
    "6. Iterate — review indexes and query patterns regularly.",
]


def _norm_value(v):
    """Normalize a DBAPI cell into a hashable, driver-independent key."""
    import datetime as _dt
    import decimal as _dec
    if isinstance(v, _dt.datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, _dt.date):
        return v.isoformat()
    if isinstance(v, _dec.Decimal):
        return str(v)
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).hex()
    return v


def _cap_limit(parsed: "ParsedSQL", cap: int) -> list[str]:
    """Ensure every read statement carries LIMIT <= cap (dialect-safe via sqlglot)."""
    import sqlglot
    from sqlglot import exp
    out = []
    for st in parsed.statements:
        if isinstance(st, (exp.Select, exp.Union, exp.Subquery, exp.Paren)):
            has_limit = st.args.get("limit") is not None
            sql = st.sql(dialect=parsed.dialect)
            if not has_limit:
                try:
                    st2 = sqlglot.parse_one(sql, dialect=parsed.dialect).limit(cap)
                    sql = st2.sql(dialect=parsed.dialect)
                except Exception:
                    sql = f"SELECT * FROM ({sql}) AS _verify_subq LIMIT {cap}"
            out.append(sql)
    return out


def _pad(row: list, columns: list[str]) -> list:
    """Present a differing row as column/value pairs when column names exist."""
    if columns and len(columns) == len(row):
        return [f"{c}={v}" for c, v in zip(columns, row)]
    return row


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

    # ---------- rewrite verification ----------
    def verify_rewrite(self, datasource: str, original_sql: str, rewritten_sql: str,
                       max_rows: int = 10000) -> dict:
        """Execute both queries read-only and prove the rewritten SQL returns
        the same result set. This is the mechanical guard against rewrites
        that silently change semantics (boundary shifts, NULL handling, ...).

        Comparison rules:
        - ordered comparison when BOTH sides carry ORDER BY, else multiset
        - row count, column count, and per-row content are all checked
        - up to 10 differing rows are returned per side as samples
        """
        max_rows = max(1, min(int(max_rows), 100000))
        cfg = self.registry.get(datasource)
        parsed_o = parse_sql(original_sql, cfg.db_type)
        parsed_r = parse_sql(rewritten_sql, cfg.db_type)
        self._require_read(parsed_o, "verify_rewrite")
        self._require_read(parsed_r, "verify_rewrite")
        adapter = self._adapter(datasource)

        sqls_o = _cap_limit(parsed_o, max_rows)
        sqls_r = _cap_limit(parsed_r, max_rows)
        if len(sqls_o) != 1 or len(sqls_r) != 1:
            raise ValueError("verify_rewrite accepts exactly one SELECT statement per side")

        warnings: list[str] = []
        exec_o = self._execute_verify(adapter, sqls_o[0], max_rows)
        exec_r = self._execute_verify(adapter, sqls_r[0], max_rows)

        cols_o = [c.lower() for c in exec_o["columns"]]
        cols_r = [c.lower() for c in exec_r["columns"]]
        structure_match = len(cols_o) == len(cols_r)
        if not structure_match:
            warnings.append(f"column count differs: original={len(cols_o)} rewritten={len(cols_r)}")
        elif cols_o != cols_r:
            warnings.append("column names differ (same count) — acceptable if the rewrite "
                            "renames output columns intentionally")

        ordered_o = parsed_o.statements[0].args.get("order") is not None
        ordered_r = parsed_r.statements[0].args.get("order") is not None
        ordered = ordered_o and ordered_r
        if ordered_o != ordered_r:
            warnings.append("only one side has ORDER BY; comparing as multisets")

        rows_o = [tuple(_norm_value(v) for v in row) for row in exec_o["rows"]]
        rows_r = [tuple(_norm_value(v) for v in row) for row in exec_r["rows"]]

        if ordered:
            content_match = rows_o == rows_r
            only_o: list[list] = []
            only_r: list[list] = []
            if not content_match:
                # report the first divergent position on both sides
                i = 0
                while i < min(len(rows_o), len(rows_r)) and rows_o[i] == rows_r[i]:
                    i += 1
                if i < len(rows_o):
                    only_o.append([_pad(list(rows_o[i]), cols_o)])
                if i < len(rows_r):
                    only_r.append([_pad(list(rows_r[i]), cols_r)])
        else:
            from collections import Counter
            diff_o = Counter(rows_o) - Counter(rows_r)
            diff_r = Counter(rows_r) - Counter(rows_o)
            content_match = (not diff_o) and (not diff_r)
            only_o = [list(r) for r in diff_o.elements()][:10]
            only_r = [list(r) for r in diff_r.elements()][:10]

        row_count_match = exec_o["row_count"] == exec_r["row_count"]
        equivalent = row_count_match and content_match and structure_match

        for side, info in (("original", exec_o), ("rewritten", exec_r)):
            if info["truncated"]:
                warnings.append(f"{side} result truncated at max_rows={max_rows}; "
                                "equivalence verified on the first rows only")
        warnings.append("execution time is noisy (caching/warm-up); treat it as indicative only")

        return {
            "datasource": datasource,
            "equivalent": equivalent,
            "row_count_match": row_count_match,
            "content_match": content_match,
            "structure_match": structure_match,
            "ordered_comparison": ordered,
            "original": {"row_count": exec_o["row_count"], "columns": exec_o["columns"],
                         "truncated": exec_o["truncated"], "elapsed_ms": exec_o["elapsed_ms"]},
            "rewritten": {"row_count": exec_r["row_count"], "columns": exec_r["columns"],
                          "truncated": exec_r["truncated"], "elapsed_ms": exec_r["elapsed_ms"]},
            "only_in_original": only_o,
            "only_in_rewritten": only_r,
            "warnings": warnings,
        }

    def _execute_verify(self, adapter, sql: str, max_rows: int) -> dict:
        import time as _time
        started = _time.monotonic()
        with adapter.engine.connect() as conn:
            result = conn.exec_driver_sql(sql)
            keys = result.keys() if hasattr(result, "keys") else None
            cols = list(keys) if keys is not None else []
            rows = result.fetchmany(max_rows + 1)
        elapsed_ms = round((_time.monotonic() - started) * 1000, 1)
        truncated = len(rows) > max_rows
        if truncated:
            rows = rows[:max_rows]
        return {"columns": [str(c) for c in cols],
                "rows": [list(r) for r in rows],
                "row_count": len(rows), "truncated": truncated, "elapsed_ms": elapsed_ms}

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
