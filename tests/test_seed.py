"""Demo seed bootstrapping."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import DataSourceConfig
from app.seed import seed_demo_sqlite


def test_seeds_empty_sqlite(tmp_path):
    db = tmp_path / "demo.db"  # does not exist yet
    seeded = seed_demo_sqlite({"d": DataSourceConfig(name="d", db_type="sqlite", database=str(db))})
    assert seeded == [str(db)]
    import sqlite3
    conn = sqlite3.connect(db)
    n = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    m = conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
    conn.close()
    assert n > 0 and m > 0


def test_does_not_touch_real_data(tmp_path):
    import sqlite3
    db = tmp_path / "real.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY)")
    conn.execute("INSERT INTO orders VALUES (42)")
    conn.commit()
    conn.close()
    seeded = seed_demo_sqlite({"d": DataSourceConfig(name="d", db_type="sqlite", database=str(db))})
    assert seeded == []
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1
    conn.close()


def test_skips_memory_and_missing(tmp_path):
    seeded = seed_demo_sqlite({
        "m": DataSourceConfig(name="m", db_type="sqlite", database=":memory:"),
        "none": DataSourceConfig(name="none", db_type="sqlite", database=""),
        "pg": DataSourceConfig(name="pg", db_type="postgresql", host="h"),
    })
    assert seeded == []
