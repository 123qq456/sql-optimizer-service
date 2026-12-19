"""Index advisor: derive suggested indexes from query predicates, then diff
against existing indexes so the agent never re-recommends what already exists.

Column-order rule (from the skill): equality columns first, then the first
range column, then ORDER BY columns when no range predicate exists.
"""
from __future__ import annotations

from typing import Optional

from sqlglot import exp

from ..models import IndexSuggestion, Severity, Finding
from .sql_parser import ParsedSQL, extract_footprints, resolve_tables


def _is_prefix(candidate: list[str], existing: list[str]) -> bool:
    """True when an existing index makes the suggestion redundant."""
    if not existing:
        return False
    existing = [c.lower() for c in existing]
    candidate = [c.lower() for c in candidate]
    return candidate == existing[:len(candidate)] if len(candidate) <= len(existing) else False


def _suggest_columns(eq: list[str], rng: list[str], order: list[str]) -> tuple[list[str], str]:
    cols = list(dict.fromkeys(eq))
    kind_note = "equality predicates"
    if cols and rng:
        cols.append(rng[0])
        kind_note += " plus a leading range column"
    elif not cols and rng:
        cols = [rng[0]]
        kind_note = "range predicate"
    if rng:
        cols += order  # ORDER BY beyond the range key cannot use the index anyway
    elif order:
        cols += order
        kind_note += " with ORDER BY alignment"
    return list(dict.fromkeys(cols)), kind_note


def _ddl(db_type: str, table: str, columns: list[str], index_name: str) -> str:
    collist = ", ".join(columns)
    if db_type in ("mssql", "sqlserver"):
        return f"CREATE NONCLUSTERED INDEX {index_name} ON [{table}] ({collist});"
    if db_type == "oracle":
        return f"CREATE INDEX {index_name} ON {table.upper()} ({', '.join(c.upper() for c in columns)});"
    if db_type == "clickhouse":
        return f"-- ClickHouse uses ORDER BY key / data-skipping indexes:\nALTER TABLE {table} ADD INDEX {index_name} ({collist}) TYPE minmax GRANULARITY 4;"
    return f"CREATE INDEX {index_name} ON {table} ({collist});"


def suggest_indexes(parsed: ParsedSQL, existing_indexes: Optional[dict[str, list[dict]]] = None,
                    db_type: str = "mysql") -> list[IndexSuggestion]:
    existing_indexes = existing_indexes or {}
    suggestions: list[IndexSuggestion] = []
    seen: set[tuple[str, tuple[str, ...]]] = set()

    for stmt in parsed.statements:
        if isinstance(stmt, exp.Insert):
            # indexing advice should target the SELECT source of INSERT INTO ... SELECT
            stmts = [s for s in stmt.find_all(exp.Select)]
        else:
            stmts = [stmt]
        for st in stmts:
            footprints = extract_footprints(st)
            for key, fp in footprints.items():
                table = fp.table
                if not table or table.startswith("<"):
                    continue
                cols, note = _suggest_columns(fp.eq_cols, fp.range_cols, fp.order_cols)
                if not cols and fp.join_cols:
                    # predicate column is only referenced via JOIN/IN-subquery keys
                    cols, note = list(dict.fromkeys(fp.join_cols)), "JOIN keys"
                if not cols:
                    continue
                dedup = (table.lower(), tuple(cols))
                if dedup in seen:
                    continue
                seen.add(dedup)
                existing = existing_indexes.get(table) or existing_indexes.get(table.lower()) or []
                already = any(_is_prefix(cols, e.get("columns", [])) for e in existing)
                name = f"idx_{table}"[:20] + "_" + "_".join(c[:20] for c in cols)
                name = name[:63].rstrip("_")
                reason = f"Columns matched {note} in the query"
                if fp.join_cols:
                    extra = [c for c in dict.fromkeys(fp.join_cols) if c not in cols]
                    if extra:
                        cols = list(dict.fromkeys(cols + extra))
                        reason += " and JOIN keys"
                        name = f"idx_{table}"[:20] + "_" + "_".join(dict.fromkeys(c[:20] for c in cols))
                        name = name[:63].rstrip("_")
                        already = already or any(_is_prefix(cols, e.get("columns", [])) for e in existing)
                suggestions.append(IndexSuggestion(
                    table=table, columns=cols, kind="composite", reason=reason,
                    ddl=_ddl(db_type, table, cols, name), already_exists=already))

    # guidance note tied to skill checklist items (covering / partial index hints)
    return suggestions


def dedupe_unused_index_report(entries) -> list[dict]:
    """Summarize index usage stats into a compact agent-friendly list."""
    unused = [e for e in entries if e.unused]
    return [
        {
            "table": e.table,
            "index": e.index_name,
            "columns": e.columns,
            "size_bytes": e.size_bytes,
            "note": "no reads recorded since stats reset — candidate for removal "
                    "(verify it is not used rarely, e.g. month-end jobs)",
        }
        for e in unused
    ]
