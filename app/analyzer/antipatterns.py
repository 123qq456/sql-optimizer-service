"""Anti-pattern rule engine.

Each rule maps 1:1 to a guideline in the upstream sql-optimization skill
(github/awesome-copilot): SELECT *, functions wrapping indexed columns,
IN-subqueries, correlated subqueries vs window functions, OFFSET pagination,
OR vs UNION ALL, LEFT JOIN filtered in WHERE, batch inserts, conditional
aggregation, missing WHERE on UPDATE/DELETE.
"""
from __future__ import annotations

from typing import Optional

from sqlglot import exp

from ..models import Finding, Severity
from .sql_parser import ParsedSQL, column_key, flatten_boolean, get_from, literal_of, resolve_tables

# functions that, when wrapped around an indexed column in WHERE, defeat the index
INDEX_KILLING_FUNCS = {
    "YEAR", "MONTH", "DAY", "HOUR", "DATE", "DATETIME", "TIMESTAMP",
    "TO_CHAR", "TO_DATE", "TO_TIMESTAMP", "TRUNC", "DATE_TRUNC", "DATE_FORMAT",
    "STRFTIME", "EXTRACT", "UPPER", "LOWER", "SUBSTR", "SUBSTRING", "LTRIM",
    "RTRIM", "TRIM", "REPLACE", "CONCAT", "CAST", "CONVERT", "INITCAP", "ABS", "ROUND",
}


def _finding(rule_id: str, severity: Severity, title: str, description: str,
             suggestion: str, location: str,
             bad: Optional[str] = None, good: Optional[str] = None) -> Finding:
    return Finding(rule_id=rule_id, severity=severity, title=title, description=description,
                   suggestion=suggestion, location=location, bad_example=bad, good_example=good)


def check_select_star(stmt, location: str) -> list[Finding]:
    findings = []
    for select in stmt.find_all(exp.Select):
        has_star = any(isinstance(e, exp.Star) for e in select.expressions) or \
            any(isinstance(e, exp.Column) and isinstance(e.this, exp.Star) for e in select.expressions)
        join_count = len(list(select.find_all(exp.Join)))
        if has_star:
            findings.append(_finding(
                "AP001", Severity.warning,
                "SELECT * used" + (" in a JOIN query" if join_count else ""),
                "SELECT * fetches every column, breaks covering indexes, inflates network and memory "
                "usage, and makes the consumer depend on schema details it should not see.",
                "List the columns you actually need explicitly.",
                location,
                bad="SELECT * FROM large_table lt JOIN another_table at ON lt.id = at.ref_id;",
                good="SELECT lt.id, lt.name, at.value FROM large_table lt "
                     "JOIN another_table at ON lt.id = at.ref_id;"))
    return findings


def _func_label(side) -> str:
    """Best-effort function name for display."""
    if isinstance(side, exp.Anonymous):
        return str(side.this).upper()
    if isinstance(side, exp.Func):
        try:
            return side.sql_name().upper()
        except Exception:
            pass
    inner = side.find(exp.Anonymous)
    if inner is not None:
        return str(inner.this).upper()
    return side.sql()[:40]


def check_function_wrapped_columns(stmt, location: str) -> list[Finding]:
    """Any function wrapping a column on one side of a WHERE predicate.

    Detects by structure, not by function-name list, so dialect-specific
    nodes (e.g. sqlite strftime -> TimeToStr) are covered too.
    """
    findings = []
    where = stmt.args.get("where")
    if where is None:
        return findings
    for pred in flatten_boolean(where.this):
        for side in (pred.this, pred.expression):
            if side is None or isinstance(side, exp.Column):
                continue
            if isinstance(side, (exp.Literal, exp.Neg, exp.Subquery)):
                continue  # subqueries are handled by AP003/AP004
            if isinstance(side, (exp.Func, exp.Anonymous)) or \
                    (side.find(exp.Anonymous) is not None) or \
                    (side.find(exp.Func) is not None):
                has_column = side.find(exp.Column) is not None
                if has_column:
                    findings.append(_finding(
                        "AP002", Severity.error,
                        "Function wraps a column in WHERE",
                        f"'{side.sql()[:60]}' applies a function to the column, so the optimizer "
                        "cannot use a regular index on it and will scan the table.",
                        "Rewrite as a range predicate on the bare column "
                        "(e.g. date range instead of YEAR(col) = 2024), or create a "
                        "function-based / expression index if the pattern is unavoidable.",
                        location,
                        bad="SELECT * FROM orders WHERE YEAR(created_at) = 2024;",
                        good="SELECT * FROM orders "
                             "WHERE created_at >= '2024-01-01' AND created_at < '2025-01-01';\n"
                             "-- or: CREATE INDEX idx ON orders((LOWER(email)));"))
    return findings


def check_in_subquery(stmt, location: str) -> list[Finding]:
    findings = []
    where = stmt.args.get("where")
    if where is None:
        return findings
    for pred in flatten_boolean(where.this):
        if isinstance(pred, exp.In) and pred.args.get("query") is not None:
            findings.append(_finding(
                "AP003", Severity.warning,
                "IN (SELECT ...) subquery",
                "The optimizer may materialize the subquery or pick a poor plan; most engines "
                "handle a join or EXISTS better, especially when the inner table is indexed "
                "on the join column.",
                "Rewrite as an INNER JOIN (when rows are distinct) or EXISTS "
                "(when you only test membership).",
                location,
                bad="SELECT * FROM orders o WHERE o.customer_id IN "
                    "(SELECT c.id FROM customers c WHERE c.status = 'active');",
                good="SELECT o.id FROM orders o INNER JOIN customers c "
                     "ON o.customer_id = c.id WHERE c.status = 'active';\n"
                     "-- or: WHERE EXISTS (SELECT 1 FROM customers c "
                     "WHERE c.id = o.customer_id AND c.status = 'active')"))
    return findings


def check_correlated_subquery(stmt, location: str) -> list[Finding]:
    findings = []
    outer_aliases = set(resolve_tables(stmt))
    for sub in stmt.find_all(exp.Select):
        if sub.parent is None or sub is stmt:
            continue
        # aliases defined by this subquery's own FROM/JOIN scope
        own: set[str] = set()
        source = get_from(sub)
        if source:
            for t in source.find_all(exp.Table):
                own.add(t.alias_or_name.lower())
                own.add(t.name.lower())
        for j in sub.args.get("joins", []) or []:
            for t in j.find_all(exp.Table):
                own.add(t.alias_or_name.lower())
                own.add(t.name.lower())
        for col in sub.find_all(exp.Column):
            ref = col.table.lower() if col.table else None
            if ref and ref in outer_aliases and ref not in own:
                findings.append(_finding(
                    "AP004", Severity.error,
                    "Correlated subquery executes once per outer row",
                    "The subquery references the outer query's alias, so it may run N times "
                    "(once per outer row) instead of once.",
                    "Rewrite with a window function (AVG(...) OVER (PARTITION BY ...)) or a "
                    "pre-aggregated derived table / CTE joined back to the outer query.",
                    location,
                    bad="SELECT p.product_name, p.price FROM products p WHERE p.price > "
                        "(SELECT AVG(price) FROM products p2 WHERE p2.category_id = p.category_id);",
                    good="SELECT product_name, price FROM (SELECT product_name, price, "
                         "AVG(price) OVER (PARTITION BY category_id) AS avg_cat FROM products) ranked "
                         "WHERE price > avg_cat;"))
                break
    return findings


def check_offset_pagination(stmt, location: str) -> list[Finding]:
    findings = []
    offset = stmt.args.get("offset")
    if isinstance(offset, exp.Offset):
        lit = offset.expression
        value = None
        if isinstance(lit, exp.Literal):
            try:
                value = int(lit.this)
            except (TypeError, ValueError):
                value = None
        if value is not None and value >= 1000:
            findings.append(_finding(
                "AP005", Severity.warning,
                f"OFFSET pagination with large offset ({value})",
                "OFFSET N makes the engine read and discard N rows; the deeper the page, "
                "the slower the query.",
                "Use cursor (keyset) pagination: remember the last row's sort key and filter "
                "with WHERE created_at < :last OR WHERE id > :last, then LIMIT.",
                location,
                bad="SELECT * FROM products ORDER BY created_at DESC LIMIT 20 OFFSET 10000;",
                good="SELECT * FROM products WHERE created_at < :last_seen_created_at "
                     "ORDER BY created_at DESC LIMIT 20;"))
    return findings


def check_complex_or(stmt, location: str) -> list[Finding]:
    findings = []
    where = stmt.args.get("where")
    if where is None:
        return findings
    top = where.this
    if isinstance(top, exp.Or):
        def branch_complexity(e):
            preds = flatten_boolean(e)
            return len([p for p in preds if not isinstance(p, exp.Boolean)])
        if branch_complexity(top) + branch_complexity(top.expression) >= 4:
            findings.append(_finding(
                "AP006", Severity.info,
                "Complex OR across different column groups",
                "Multi-branch OR conditions often prevent a single index from serving the whole "
                "predicate, degrading to a scan.",
                "Split into UNION ALL branches, each filterable by its own index "
                "(use UNION (dedup) only when duplicates must be removed).",
                location,
                bad="SELECT * FROM products WHERE (category = 'electronics' AND price < 1000) "
                    "OR (category = 'books' AND price < 50);",
                good="SELECT * FROM products WHERE category = 'electronics' AND price < 1000\n"
                     "UNION ALL\n"
                     "SELECT * FROM products WHERE category = 'books' AND price < 50;"))
    return findings


def check_left_join_filtered(stmt, location: str) -> list[Finding]:
    findings = []
    joins = {j.alias_or_name.lower(): j for j in stmt.find_all(exp.Join) if j.side == "LEFT"}
    where = stmt.args.get("where")
    if where is None or not joins:
        return findings
    for pred in flatten_boolean(where.this):
        col = pred.this if isinstance(pred.this, exp.Column) else None
        if col is None and isinstance(pred, exp.Is):
            continue
        if isinstance(pred, exp.Is):
            continue
        if col is not None and col.table.lower() in joins:
            findings.append(_finding(
                "AP007", Severity.warning,
                "LEFT JOIN filtered in WHERE behaves as INNER JOIN",
                f"A WHERE predicate on the right table's alias '{col.table}' discards NULL rows, "
                "so the LEFT JOIN degenerates into an INNER JOIN while keeping the costlier plan.",
                "Use INNER JOIN and push non-key filters into the JOIN's ON clause "
                "(filter-then-join), or keep LEFT JOIN only when NULL rows are genuinely wanted.",
                location,
                bad="SELECT o.*, c.name FROM orders o LEFT JOIN customers c "
                    "ON o.customer_id = c.id WHERE c.status = 'active';",
                good="SELECT o.id, o.total_amount, c.name FROM orders o INNER JOIN customers c "
                     "ON o.customer_id = c.id AND c.status = 'active' "
                     "WHERE o.created_at > '2024-01-01';"))
            break
    return findings


def check_missing_limit(stmt, location: str, dialect: str) -> list[Finding]:
    if stmt.args.get("limit") is not None or stmt.args.get("offset") is not None:
        return []
    if list(stmt.find_all(exp.Union)):
        return []
    if not any(isinstance(e, exp.AggFunc) for e in stmt.find_all(exp.Expression)):
        return [_finding(
            "AP008", Severity.info,
            "Unbounded SELECT without LIMIT",
            "Interactive queries without LIMIT can return arbitrarily large result sets under "
            "growth; add an explicit cap.",
            "Add LIMIT/TOP/FETCH FIRST during development so unbounded scans surface early.",
            location)]
    return []


def check_unfiltered_dml(stmt, location: str) -> list[Finding]:
    findings = []
    if isinstance(stmt, (exp.Update, exp.Delete)):
        has_from = ("from_" in stmt.args) or ("from" in stmt.args)
        if stmt.args.get("where") is None and not has_from:
            kind = "UPDATE" if isinstance(stmt, exp.Update) else "DELETE"
            findings.append(_finding(
                "AP011", Severity.error,
                f"{kind} without WHERE touches every row",
                "A WHERE-less DML statement locks and rewrites the entire table — usually an "
                "accident, always a performance incident.",
                "Add a WHERE clause, or confirm the full-table intent with a LIMIT batch strategy "
                "for large tables.",
                location))
    return findings


# ---------- cross-statement checks ----------

def check_row_by_row_inserts(parsed: ParsedSQL) -> list[Finding]:
    per_table: dict[str, int] = {}
    for stmt in parsed.statements:
        if isinstance(stmt, exp.Insert):
            table = next((t.name for t in stmt.find_all(exp.Table)), None)
            if table:
                per_table[table] = per_table.get(table, 0) + 1
    findings = []
    for table, n in per_table.items():
        if n > 1:
            findings.append(_finding(
                "AP010", Severity.warning,
                f"{n} single-row INSERTs into '{table}'",
                "Row-by-row INSERTs pay transaction/round-trip cost per statement.",
                "Combine into one multi-row INSERT statement (batch of 500-5000 rows works well).",
                "whole script",
                bad="INSERT INTO products (name, price) VALUES ('P1', 10);\n"
                    "INSERT INTO products (name, price) VALUES ('P2', 15);",
                good="INSERT INTO products (name, price) VALUES ('P1', 10), ('P2', 15);"))
    return findings


def check_split_aggregations(parsed: ParsedSQL) -> list[Finding]:
    """Multiple single-COUNT SELECTs against the same table -> conditional aggregation."""
    count_tables: dict[str, int] = {}
    for stmt in parsed.statements:
        if not isinstance(stmt, (exp.Select, exp.Union)):
            continue
        aggs = [e for e in stmt.find_all(exp.AggFunc)]
        has_group_by = stmt.args.get("group") is not None
        tables = resolve_tables(stmt)
        if len(aggs) <= 2 and not has_group_by and len(tables) == 1 and \
                any(isinstance(a, exp.Count) for a in aggs):
            table = next(iter(tables.values()))
            count_tables[table] = count_tables.get(table, 0) + 1
    findings = []
    for table, n in count_tables.items():
        if n > 1:
            findings.append(_finding(
                "AP009", Severity.warning,
                f"{n} separate COUNT queries against '{table}'",
                "Running one aggregate query per status scans the table multiple times.",
                "Merge into a single conditional aggregation: "
                "COUNT(CASE WHEN status = 'x' THEN 1 END) per status in one pass.",
                "whole script",
                bad="SELECT COUNT(*) FROM orders WHERE status = 'pending';\n"
                    "SELECT COUNT(*) FROM orders WHERE status = 'shipped';",
                good="SELECT COUNT(CASE WHEN status='pending' THEN 1 END) AS pending_count, "
                     "COUNT(CASE WHEN status='shipped' THEN 1 END) AS shipped_count "
                     "FROM orders;"))
    return findings


_ALL_STMT_CHECKS = [
    check_select_star,
    check_function_wrapped_columns,
    check_in_subquery,
    check_correlated_subquery,
    check_offset_pagination,
    check_complex_or,
    check_left_join_filtered,
    check_unfiltered_dml,
]


def run_checks(parsed: ParsedSQL, include_info: bool = True) -> list[Finding]:
    findings: list[Finding] = []
    for i, stmt in enumerate(parsed.statements, start=1):
        location = f"statement #{i}" if len(parsed.statements) > 1 else "statement #1"
        for check in _ALL_STMT_CHECKS:
            findings.extend(check(stmt, location))
        if include_info and isinstance(stmt, exp.Select):
            findings.extend(check_missing_limit(stmt, location, parsed.dialect))
    findings.extend(check_row_by_row_inserts(parsed))
    findings.extend(check_split_aggregations(parsed))
    return findings
