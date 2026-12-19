"""sqlglot-based multi-dialect SQL parsing and predicate extraction.

sqlglot covers every dialect this service supports:
mysql, postgres, oracle, tsql, sqlite, clickhouse, hive, spark.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import sqlglot
from sqlglot import exp

DIALECTS = {
    "mysql": "mysql",
    "postgresql": "postgres",
    "postgres": "postgres",
    "oracle": "oracle",
    "mssql": "tsql",
    "sqlserver": "tsql",
    "sqlite": "sqlite",
    "clickhouse": "clickhouse",
    "hive": "hive",
    "spark": "spark",
}


class ParseError(ValueError):
    pass


@dataclass
class ParsedSQL:
    sql: str
    dialect: str
    statements: list  # list[sqlglot.Expression]
    parse_warnings: list[str] = field(default_factory=list)


def parse_sql(sql: str, db_type: str = "mysql") -> ParsedSQL:
    dialect = DIALECTS.get(db_type.lower(), "mysql")
    warnings: list[str] = []
    try:
        statements = [s for s in sqlglot.parse(sql, dialect=dialect) if s is not None]
    except sqlglot.errors.ParseError as exc:
        raise ParseError(f"SQL parse error ({dialect}): {exc}") from exc
    if not statements:
        raise ParseError("no SQL statements found")
    return ParsedSQL(sql=sql, dialect=dialect, statements=statements, parse_warnings=warnings)


def is_read_statement(stmt) -> bool:
    """True for SELECT / WITH / UNION / parenthesized selects — the only kinds
    we may hand to EXPLAIN."""
    return isinstance(stmt, (exp.Select, exp.Union, exp.Subquery, exp.Paren))


def resolve_tables(stmt) -> dict[str, str]:
    """alias_or_name -> real table name for FROM and JOIN sources."""
    mapping: dict[str, str] = {}
    for table in stmt.find_all(exp.Table):
        real = table.name
        mapping[table.alias_or_name.lower()] = real
        mapping[real.lower()] = real
    return mapping


def flatten_boolean(expr) -> list:
    """Flatten AND/OR/Paren trees into leaf predicates."""
    if expr is None:
        return []
    if isinstance(expr, (exp.And, exp.Or)):
        return flatten_boolean(expr.this) + flatten_boolean(expr.expression)
    if isinstance(expr, exp.Paren):
        return flatten_boolean(expr.this)
    return [expr]


def column_of(predicate) -> Optional[exp.Column]:
    """Left-hand column of a simple predicate, if any."""
    for candidate in (predicate.this, predicate.expression):
        if isinstance(candidate, exp.Column):
            return candidate
    return None


def literal_of(predicate):
    for candidate in (predicate.this, predicate.expression):
        if isinstance(candidate, (exp.Literal, exp.Neg)):
            return candidate
    return None


def column_key(col: exp.Column) -> tuple[Optional[str], str]:
    return (col.table.lower() if col.table else None, col.name.lower())


def get_from(stmt):
    """sqlglot renamed args['from'] -> args['from_'] in v30; accept both."""
    return stmt.args.get("from_") if "from_" in stmt.args else stmt.args.get("from")


@dataclass
class TableFootprint:
    """Index-relevant column usage for one table within a statement."""
    table: str
    eq_cols: list[str] = field(default_factory=list)      # WHERE col = / IN (list) / LIKE 'x%'
    range_cols: list[str] = field(default_factory=list)   # WHERE col > / BETWEEN / LIKE 'x%' suffix
    join_cols: list[str] = field(default_factory=list)
    order_cols: list[str] = field(default_factory=list)
    select_cols: list[str] = field(default_factory=list)


def extract_footprints(stmt) -> dict[str, TableFootprint]:
    """Aggregate per-table column usage: WHERE equality/range, JOIN keys, ORDER BY."""
    tables = resolve_tables(stmt)
    footprints: dict[str, TableFootprint] = {}
    distinct_tables = set(tables.values())

    def fp_for(alias: Optional[str]) -> Optional[TableFootprint]:
        table = tables.get(alias or "")
        if table is None:
            # no alias prefix (single-table queries): attribute to the only table
            if alias is None and len(distinct_tables) == 1:
                table = next(iter(distinct_tables))
            else:
                return None
        key = table.lower()
        if key not in footprints:
            footprints[key] = TableFootprint(table=table)
        return footprints[key]

    where = stmt.args.get("where")
    if where:
        for pred in flatten_boolean(where.this):
            col = column_of(pred)
            if col is None:
                continue
            alias, name = column_key(col)
            fp = fp_for(alias)
            if fp is None:
                continue
            if isinstance(pred, (exp.EQ,)):
                fp.eq_cols.append(name)
            elif isinstance(pred, exp.In):
                if pred.expressions and all(isinstance(e, (exp.Literal, exp.Neg, exp.Tuple)) for e in pred.expressions):
                    fp.eq_cols.append(name)
                elif pred.args.get("query") is not None:
                    fp.join_cols.append(name)  # IN (subquery) behaves like a semi-join key
            elif isinstance(pred, exp.Between):
                fp.range_cols.append(name)
            elif isinstance(pred, exp.Like):
                lit = literal_of(pred)
                pattern = lit.this if isinstance(lit, exp.Literal) else str(lit)
                if isinstance(pattern, str) and pattern.lstrip("'\"").rstrip("'\"").rstrip("%").isalnum() \
                        and str(pattern).rstrip("'\"").rstrip("%").endswith("%") is False:
                    fp.eq_cols.append(name)  # LIKE 'abc%' without leading wildcard is index-friendly
                else:
                    fp.range_cols.append(name)
            elif isinstance(pred, (exp.GT, exp.GTE, exp.LT, exp.LTE)):
                fp.range_cols.append(name)

    for join in stmt.find_all(exp.Join):
        for pred in flatten_boolean(join.args.get("on")):
            if isinstance(pred, exp.EQ):
                for col in (pred.this, pred.expression):
                    if isinstance(col, exp.Column):
                        fp = fp_for(col.table.lower() if col.table else None)
                        if fp is not None:
                            fp.join_cols.append(col.name.lower())

    order = stmt.args.get("order")
    if order:
        for ordered in order.expressions:
            if isinstance(ordered.this, exp.Column):
                alias, name = column_key(ordered.this)
                fp = fp_for(alias)
                if fp is not None:
                    fp.order_cols.append(name)

    return footprints


def statement_tables(stmt) -> list[str]:
    return sorted({t.name for t in stmt.find_all(exp.Table)})
