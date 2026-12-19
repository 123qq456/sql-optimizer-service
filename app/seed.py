"""Bootstrap demo data at startup.

demo.db is gitignored (it is generated data), so a fresh clone/image has an
empty file; the first sqlite connection then creates a 0-byte database with
no tables. Seed it at startup so the demo datasource is actually usable.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from .config import DataSourceConfig

SEED_SQL = """
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY, name TEXT, status TEXT, email TEXT);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY, customer_id INTEGER,
    total_amount REAL, created_at TEXT, status TEXT);
"""


def seed_demo_sqlite(configs: dict[str, DataSourceConfig]) -> list[str]:
    """Seed empty sqlite demo datasources; returns the list of seeded paths."""
    seeded: list[str] = []
    for cfg in configs.values():
        if cfg.db_type != "sqlite":
            continue
        db = cfg.database or ""
        if not db or db.startswith(":memory:") or db.startswith("file:"):
            continue
        path = Path(db)
        try:
            if path.exists() and path.stat().st_size > 0:
                continue  # real data present, leave it alone
            path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(path)
            conn.executescript(SEED_SQL)
            for i in range(1, 301):
                conn.execute("INSERT OR IGNORE INTO customers VALUES (?,?,?,?)",
                             (i, f"user{i}", "active" if i % 7 else "inactive", f"u{i}@x.com"))
                conn.execute("INSERT OR IGNORE INTO orders VALUES (?,?,?,?,?)",
                             (i, i % 60 + 1, round(i * 2.5, 2),
                              f"2024-{i % 12 + 1:02d}-{i % 28 + 1:02d} 10:00:00", "ok"))
            conn.commit()
            conn.close()
            seeded.append(str(path))
        except OSError:
            continue
    return seeded
