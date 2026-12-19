"""Anti-pattern rule unit tests — each rule maps to a skill guideline."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.analyzer.antipatterns import run_checks
from app.analyzer.index_advisor import suggest_indexes
from app.analyzer.sql_parser import parse_sql


def rules(sql, db_type="mysql"):
    return {f.rule_id for f in run_checks(parse_sql(sql, db_type))}


def test_select_star():
    assert "AP001" in rules("SELECT * FROM orders WHERE id = 1")
    assert "AP001" not in rules("SELECT id, created_at FROM orders WHERE id = 1")


def test_function_wrapped_column():
    assert "AP002" in rules("SELECT * FROM orders WHERE YEAR(created_at) = 2024")
    assert "AP002" in rules("SELECT * FROM orders WHERE UPPER(email) = 'A@B.COM'")
    assert "AP002" not in rules(
        "SELECT * FROM orders WHERE created_at >= '2024-01-01' AND created_at < '2025-01-01'")


def test_in_subquery():
    assert "AP003" in rules(
        "SELECT id FROM orders WHERE customer_id IN (SELECT id FROM customers WHERE status = 'active')")
    assert "AP003" not in rules("SELECT id FROM orders WHERE status IN ('a', 'b')")


def test_correlated_subquery():
    assert "AP004" in rules(
        "SELECT p.name FROM products p WHERE p.price > "
        "(SELECT AVG(price) FROM products p2 WHERE p2.category_id = p.category_id)")


def test_offset_pagination():
    assert "AP005" in rules("SELECT * FROM products ORDER BY created_at DESC LIMIT 20 OFFSET 10000")
    assert "AP005" not in rules("SELECT * FROM products ORDER BY created_at DESC LIMIT 20 OFFSET 10")


def test_complex_or():
    assert "AP006" in rules(
        "SELECT * FROM products WHERE (category = 'electronics' AND price < 1000) "
        "OR (category = 'books' AND price < 50)")


def test_left_join_filtered():
    assert "AP007" in rules(
        "SELECT o.*, c.name FROM orders o LEFT JOIN customers c ON o.customer_id = c.id "
        "WHERE c.status = 'active'")
    assert "AP007" not in rules(
        "SELECT o.*, c.name FROM orders o LEFT JOIN customers c ON o.customer_id = c.id "
        "WHERE o.created_at > '2024-01-01'")


def test_row_by_row_insert():
    assert "AP010" in rules(
        "INSERT INTO products (name, price) VALUES ('P1', 10);\n"
        "INSERT INTO products (name, price) VALUES ('P2', 15);")
    assert "AP010" not in rules("INSERT INTO products (name, price) VALUES ('P1', 10), ('P2', 15);")


def test_split_aggregations():
    assert "AP009" in rules(
        "SELECT COUNT(*) FROM orders WHERE status = 'pending';\n"
        "SELECT COUNT(*) FROM orders WHERE status = 'shipped';")


def test_unfiltered_delete():
    assert "AP011" in rules("DELETE FROM orders")
    assert "AP011" not in rules("DELETE FROM orders WHERE created_at < '2020-01-01'")


def test_index_advisor_suggests():
    parsed = parse_sql(
        "SELECT id, total FROM orders WHERE customer_id = 5 AND created_at > '2024-01-01'",
        "mysql")
    suggestions = suggest_indexes(parsed, existing_indexes={}, db_type="mysql")
    cols = [tuple(s.columns) for s in suggestions]
    assert ("customer_id", "created_at") in cols


def test_index_advisor_respects_existing():
    parsed = parse_sql(
        "SELECT id FROM orders WHERE customer_id = 5 AND created_at > '2024-01-01'",
        "mysql")
    existing = {"orders": [{"name": "idx_existing", "columns": ["customer_id", "created_at"]}]}
    suggestions = suggest_indexes(parsed, existing_indexes=existing, db_type="mysql")
    matched = [s for s in suggestions if tuple(s.columns) == ("customer_id", "created_at")]
    assert matched and all(s.already_exists for s in matched)


def test_dialects_parse():
    for db_type, sql in [
        ("mysql", "SELECT * FROM t WHERE YEAR(d) = 2024"),
        ("postgresql", "SELECT * FROM t WHERE d::date = '2024-01-01'"),
        ("oracle", "SELECT * FROM t WHERE TO_CHAR(d, 'YYYY') = '2024'"),
        ("mssql", "SELECT TOP 10 * FROM t WHERE YEAR(d) = 2024"),
        ("clickhouse", "SELECT * FROM t WHERE toYear(d) = 2024"),
        ("hive", "SELECT * FROM t WHERE year(d) = 2024"),
        ("spark", "SELECT * FROM t WHERE year(d) = 2024"),
        ("sqlite", "SELECT * FROM t WHERE strftime('%Y', d) = '2024'"),
    ]:
        parsed = parse_sql(sql, db_type)
        assert parsed.statements, db_type
