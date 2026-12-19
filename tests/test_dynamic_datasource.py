"""Runtime datasource registration via tools/API (no server config edit)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi.testclient import TestClient

from app.config import DataSourceConfig


@pytest.fixture()
def client(monkeypatch, tmp_path):
    import sqlite3
    db = tmp_path / "real.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    conn.commit()
    conn.close()

    runtime_file = tmp_path / "datasources-runtime.yaml"
    monkeypatch.setenv("DATASOURCES_CONFIG", "nonexistent.yaml")
    from app import api
    api.registry._configs = {}
    api.registry._engines.clear()
    api.registry.runtime_path = str(runtime_file)
    from app.main import app
    yield TestClient(app)
    api.registry.runtime_path = str(runtime_file)  # keep for asserts


def test_register_ping_analyze_remove(client, tmp_path):
    # 1. register a real sqlite db through the API (same path as the tool)
    r = client.post("/api/v1/datasources", json={
        "name": "chat-registered", "db_type": "sqlite",
        "database": str(tmp_path / "real.db"), "description": "added via chat"})
    assert r.status_code == 200
    assert r.json()["ok"] is True

    # 2. it shows up in the list without password leakage
    names = [d["name"] for d in client.get("/api/v1/datasources").json()]
    assert "chat-registered" in names
    assert all("password" not in d for d in client.get("/api/v1/datasources").json())

    # 3. tools work against it immediately
    r = client.post("/api/v1/tools/optimize_sql", json={
        "datasource": "chat-registered", "sql": "SELECT * FROM t WHERE id = 1"})
    assert r.status_code == 200
    assert r.json()["explain"]["raw"]

    # 4. bad connections are rejected at registration time
    r = client.post("/api/v1/datasources", json={
        "name": "broken", "db_type": "sqlite", "database": "Z:/no/such/file.db"})
    assert r.status_code == 400

    # 5. the registration is persisted for restart-survival
    from app.config import load_datasources
    runtime_file = str(tmp_path / "datasources-runtime.yaml")
    assert "chat-registered" in load_datasources(None, runtime_file)

    # 6. remove it; the persisted entry disappears too
    r = client.delete("/api/v1/datasources/chat-registered")
    assert r.status_code == 200
    names = [d["name"] for d in client.get("/api/v1/datasources").json()]
    assert "chat-registered" not in names
    assert "chat-registered" not in load_datasources(None, runtime_file)


def test_remove_static_protected(client):
    from app.config import DataSourceConfig as DSC
    from app import api
    api.registry._configs["static-one"] = DSC(name="static-one", db_type="sqlite")
    r = client.delete("/api/v1/datasources/static-one")
    assert r.status_code == 403


def test_unsupported_db_type(client):
    r = client.post("/api/v1/datasources", json={"name": "x", "db_type": "redis", "host": "h"})
    assert r.status_code == 400


def test_static_config_loaded_via_env_fallback(tmp_path, monkeypatch):
    """Regression: path=None must fall back to DATASOURCES_CONFIG, not skip
    static entries entirely (this silently emptied the registry in prod)."""
    import yaml
    from app.config import load_datasources
    cfg_file = tmp_path / "datasources.yaml"
    cfg_file.write_text(yaml.safe_dump({"datasources": {
        "static-one": {"db_type": "sqlite", "database": "x.db"}}}), encoding="utf-8")
    monkeypatch.setenv("DATASOURCES_CONFIG", str(cfg_file))
    loaded = load_datasources()  # no explicit path
    assert "static-one" in loaded


def test_mcp_tool_register_remove(client, tmp_path):
    """Same flow through the MCP tool functions (not just the REST path)."""
    import json

    from app.mcp_tools import list_datasources, register_datasource, remove_datasource

    r = json.loads(register_datasource(
        name="via-mcp", db_type="sqlite",
        database=str(tmp_path / "real.db"), description="mcp path"))
    assert r["ok"] is True, r
    assert "via-mcp" in [d["name"] for d in json.loads(list_datasources())]

    r = json.loads(remove_datasource(name="via-mcp"))
    assert r["ok"] is True
    assert "via-mcp" not in [d["name"] for d in json.loads(list_datasources())]
