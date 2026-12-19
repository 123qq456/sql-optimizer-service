"""End-to-end smoke test over a real SQLite database (no Docker needed).

Covers the full pipeline: registry -> adapter -> explain -> optimize_sql.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi.testclient import TestClient

from app.config import DataSourceConfig


@pytest.fixture()
def sqlite_db(tmp_path):
    import sqlite3
    path = tmp_path / "demo.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT, status TEXT);
        CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER,
                             total_amount REAL, created_at TEXT, status TEXT);
        INSERT INTO customers VALUES (1, 'alice', 'active'), (2, 'bob', 'inactive');
    """)
    for i in range(3, 200):
        conn.execute(f"INSERT INTO customers VALUES ({i}, 'user{i}', 'active')")
        conn.execute(f"INSERT INTO orders VALUES ({i}, {i % 50}, {i * 1.5}, '2024-0{i % 9 + 1}-01', 'ok')")
    conn.commit()
    conn.close()
    return str(path)


@pytest.fixture()
def client(monkeypatch, sqlite_db):
    cfg = DataSourceConfig(name="test-sqlite", db_type="sqlite", database=sqlite_db,
                           description="test db")
    monkeypatch.setenv("DATASOURCES_CONFIG", "nonexistent.yaml")
    from app import api
    api.registry._configs = {"test-sqlite": cfg}
    api.registry._engines.clear()
    from app.main import app
    return TestClient(app)


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_list_datasources(client):
    r = client.get("/api/v1/datasources")
    assert r.status_code == 200
    names = [d["name"] for d in r.json()]
    assert "test-sqlite" in names


def test_ping(client):
    r = client.get("/api/v1/datasources/test-sqlite/ping")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_explain(client):
    r = client.post("/api/v1/tools/explain_query",
                    json={"datasource": "test-sqlite",
                          "sql": "SELECT * FROM orders WHERE customer_id = 5"})
    assert r.status_code == 200
    body = r.json()
    assert body["db_type"] == "sqlite"
    assert body["raw"]  # plan text present


def test_explain_rejects_writes(client):
    r = client.post("/api/v1/tools/explain_query",
                    json={"datasource": "test-sqlite", "sql": "DELETE FROM orders"})
    assert r.status_code == 403


def test_optimize_sql(client):
    bad_sql = ("SELECT o.* FROM orders o LEFT JOIN customers c ON o.customer_id = c.id "
               "WHERE strftime('%Y', o.created_at) = '2024' AND o.customer_id IN "
               "(SELECT c2.id FROM customers c2 WHERE c2.status = 'active')")
    r = client.post("/api/v1/tools/optimize_sql",
                    json={"datasource": "test-sqlite", "sql": bad_sql})
    assert r.status_code == 200
    report = r.json()
    rule_ids = {f["rule_id"] for f in report["findings"]}
    assert {"AP001", "AP002", "AP003"} <= rule_ids
    assert report["explain"]["raw"]
    assert isinstance(report["index_suggestions"], list)
    tables_advised = {s["table"] for s in report["index_suggestions"]}
    assert "orders" in tables_advised or "customers" in tables_advised


def test_slow_queries_notes(client):
    r = client.post("/api/v1/tools/get_slow_queries",
                    json={"datasource": "test-sqlite"})
    assert r.status_code == 200
    body = r.json()
    assert body["queries"] == []
    assert body["notes"]


def test_schema_and_table_stats(client):
    r = client.get("/api/v1/datasources/test-sqlite/schema", params={"table": "orders"})
    assert r.status_code == 200
    assert "orders" in r.json()["tables"]
    r2 = client.get("/api/v1/datasources/test-sqlite/table_stats")
    assert r2.status_code == 200


def test_analyze_sql_no_datasource(client):
    r = client.post("/api/v1/tools/analyze_sql",
                    json={"sql": "SELECT * FROM orders WHERE UPPER(email) = 'X@Y.COM'",
                          "db_type": "mysql"})
    assert r.status_code == 200
    rules = {f["rule_id"] for f in r.json()["findings"]}
    assert {"AP001", "AP002"} <= rules
