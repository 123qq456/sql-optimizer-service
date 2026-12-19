"""Database adapter registry keyed by db_type."""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine

    from .base import DatabaseAdapter
    from .clickhouse import ClickHouseAdapter
    from .hive import HiveAdapter
    from .mssql import MssqlAdapter
    from .mysql import MySQLAdapter
    from .oracle import OracleAdapter
    from .postgres import PostgresAdapter
    from .sqlite import SQLiteAdapter

ADAPTERS: dict[str, type["DatabaseAdapter"]] = {}


def register(db_types: list[str]):
    def deco(cls):
        for t in db_types:
            ADAPTERS[t] = cls
        return cls

    return deco


def get_adapter(db_type: str, engine: "Engine", config) -> "DatabaseAdapter":
    cls = ADAPTERS.get(db_type.lower())
    if cls is None:
        raise ValueError(f"no adapter for db_type '{db_type}'")
    return cls(engine, config)


# imports at bottom to resolve circulars
from .clickhouse import ClickHouseAdapter  # noqa: E402
from .hive import HiveAdapter  # noqa: E402
from .mssql import MssqlAdapter  # noqa: E402
from .mysql import MySQLAdapter  # noqa: E402
from .oracle import OracleAdapter  # noqa: E402
from .postgres import PostgresAdapter  # noqa: E402
from .sqlite import SQLiteAdapter  # noqa: E402
