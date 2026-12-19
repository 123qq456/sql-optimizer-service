"""verify_rewrite: mechanical guard against semantically-breaking rewrites."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi.testclient import TestClient

from app.config import DataSourceConfig


@pytest.fixture()
def client(monkeypatch, tmp_path):
    import sqlite3
    db = tmp_path / "sales.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE sales (id INTEGER PRIMARY KEY, region TEXT, amount REAL, created_at TEXT);
        CREATE TABLE reviews (id INTEGER PRIMARY KEY, sales_id INTEGER,
                              score REAL, status TEXT);
    """)
    # created_at spans 2024-01..2024-12, amounts vary
    for i in range(1, 121):
        conn.execute("INSERT INTO sales VALUES (?,?,?,?)",
                     (i, ["north", "south", "east"][i % 3], i * 1.5, f"2024-{i % 12 + 1:02d}-15"))
    # reviews: only some north rows have them, one pending, one approved (C7 pattern)
    conn.executescript("""
        INSERT INTO reviews VALUES (1, 1, 4.5, 'approved');
        INSERT INTO reviews VALUES (2, 4, 3.0, 'pending');
    """)
    conn.commit()
    conn.close()

    monkeypatch.setenv("DATASOURCES_CONFIG", "nonexistent.yaml")
    from app import api
    api.registry._configs = {"vdb": DataSourceConfig(name="vdb", db_type="sqlite", database=str(db))}
    api.registry._engines.clear()
    api.registry.runtime_path = str(tmp_path / "rt.yaml")
    from app.main import app
    return TestClient(app)


EQ_ORIG = "SELECT id, region, amount FROM sales WHERE strftime('%Y', created_at) = '2024'"
EQ_REWRITTEN = ("SELECT id, region, amount FROM sales "
                "WHERE created_at >= '2024-01-01' AND created_at < '2025-01-01'")


def test_equivalent_rewrite_passes(client):
    r = client.post("/api/v1/tools/verify_rewrite", json={
        "datasource": "vdb", "original_sql": EQ_ORIG, "rewritten_sql": EQ_REWRITTEN})
    assert r.status_code == 200
    body = r.json()
    assert body["equivalent"] is True
    assert body["row_count_match"] and body["content_match"] and body["structure_match"]
    assert body["original"]["row_count"] == 120


def test_boundary_shift_detected(client):
    """The C1/C8 failure mode: a rewrite that drops part of the range must fail."""
    dropped_month = ("SELECT id, region, amount FROM sales "
                     "WHERE created_at >= '2024-02-01' AND created_at < '2025-01-01'")
    r = client.post("/api/v1/tools/verify_rewrite", json={
        "datasource": "vdb", "original_sql": EQ_ORIG, "rewritten_sql": dropped_month})
    body = r.json()
    assert body["equivalent"] is False
    assert body["row_count_match"] is False
    assert body["only_in_original"], "diff samples must show rows only in original"


def test_left_join_degradation_detected(client):
    """The C7 failure mode: a WHERE predicate on the right table silently
    turns LEFT JOIN into INNER JOIN and drops rows."""
    orig = ("SELECT s.id, r.score FROM sales s "
            "LEFT JOIN reviews r ON r.sales_id = s.id WHERE s.region = 'north'")
    bad = ("SELECT s.id, r.score FROM sales s "
           "LEFT JOIN reviews r ON r.sales_id = s.id WHERE s.region = 'north' AND r.status = 'approved'")
    r = client.post("/api/v1/tools/verify_rewrite", json={
        "datasource": "vdb", "original_sql": orig, "rewritten_sql": bad})
    body = r.json()
    assert body["equivalent"] is False
    assert body["row_count_match"] is False
    assert body["only_in_original"], "must show the dropped rows"


def test_column_structure_change_detected(client):
    orig = "SELECT id, region, amount FROM sales WHERE region = 'north'"
    fewer = "SELECT id, region FROM sales WHERE region = 'north'"
    r = client.post("/api/v1/tools/verify_rewrite", json={
        "datasource": "vdb", "original_sql": orig, "rewritten_sql": fewer})
    body = r.json()
    assert body["structure_match"] is False
    assert body["equivalent"] is False


def test_ordered_comparison(client):
    orig = EQ_ORIG + " ORDER BY id"
    rew = EQ_REWRITTEN + " ORDER BY id"
    r = client.post("/api/v1/tools/verify_rewrite", json={
        "datasource": "vdb", "original_sql": orig, "rewritten_sql": rew})
    body = r.json()
    assert body["ordered_comparison"] is True
    assert body["equivalent"] is True


def test_writes_rejected(client):
    r = client.post("/api/v1/tools/verify_rewrite", json={
        "datasource": "vdb", "original_sql": "DELETE FROM sales",
        "rewritten_sql": "DELETE FROM sales WHERE id > 0"})
    assert r.status_code == 403


def test_unknown_datasource_404(client):
    r = client.post("/api/v1/tools/verify_rewrite", json={
        "datasource": "nope", "original_sql": EQ_ORIG, "rewritten_sql": EQ_REWRITTEN})
    assert r.status_code == 404
