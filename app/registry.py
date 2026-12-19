"""Datasource registry: named datasources -> cached SQLAlchemy engines."""
from __future__ import annotations

from typing import Optional
from urllib.parse import quote_plus

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, URL

from .config import DataSourceConfig, load_datasources
from .models import DataSourceInfo


def build_url(cfg: DataSourceConfig) -> URL:
    """Build a SQLAlchemy URL per db_type.

    Driver mapping:
      mysql      -> mysql+pymysql
      postgresql -> postgresql+psycopg
      oracle     -> oracle+oracledb (thin mode, no Instant Client)
      mssql      -> mssql+pymssql
      sqlite     -> sqlite:// (database field = file path)
      clickhouse -> clickhousedb (clickhouse-connect dialect)
      hive/spark -> hive (pyhive, HiveServer2; Spark ThriftServer compatible)
    """
    pw = quote_plus(cfg.password) if cfg.password else None
    user = quote_plus(cfg.user) if cfg.user else None
    db = cfg.database or ""
    t = cfg.db_type.lower()

    if cfg.url:
        return URL.create(cfg.url) if "://" in cfg.url and "+" not in cfg.url.split(":")[0] else cfg.url

    if t == "mysql":
        return URL.create("mysql+pymysql", user, pw, cfg.host, cfg.port or 3306, db, {"charset": "utf8mb4"})
    if t == "postgresql":
        return URL.create("postgresql+psycopg", user, pw, cfg.host, cfg.port or 5432, db)
    if t == "oracle":
        # service name carried via query params; SID uses ?sid=
        return URL.create("oracle+oracledb", user, pw, cfg.host, cfg.port or 1521, query={"service_name": db})
    if t == "mssql":
        return URL.create("mssql+pymssql", user, pw, cfg.host, cfg.port or 1433, db)
    if t == "sqlite":
        # build the URL as a plain string: URL.create() percent-encodes Windows
        # paths (C:\x -> C%3A%5Cx) which breaks the driver.
        # sqlite:/// + /abs/path  -> sqlite:////abs/path (posix absolute)
        # sqlite:/// + C:/x/y.db  -> windows drive path
        path = (db or ":memory:").replace("\\", "/")
        return f"sqlite:///{path}"
    if t == "clickhouse":
        return URL.create("clickhousedb", user or "default", pw, cfg.host, cfg.port or 8123, db)
    if t in ("hive", "spark"):
        return URL.create("hive", user or "", pw, cfg.host, cfg.port or 10000, db)
    raise ValueError(f"unsupported db_type: {cfg.db_type}")


class Registry:
    """Holds datasource configs and caches one engine per datasource."""

    def __init__(self, config_path: Optional[str] = None, query_timeout: int = 30):
        self._configs = load_datasources(config_path)
        self._engines: dict[str, Engine] = {}
        self.query_timeout = query_timeout

    # -- config access -------------------------------------------------
    def list(self) -> list[DataSourceInfo]:
        return [
            DataSourceInfo(
                name=c.name,
                db_type=c.db_type,
                host=c.host,
                port=c.port,
                database=c.database,
                description=c.description,
                readonly=c.readonly,
            )
            for c in self._configs.values()
        ]

    def get(self, name: str) -> DataSourceConfig:
        if name not in self._configs:
            known = ", ".join(sorted(self._configs)) or "<none configured>"
            raise KeyError(f"unknown datasource '{name}'. configured: {known}")
        return self._configs[name]

    def has(self, name: str) -> bool:
        return name in self._configs

    # -- engine access -------------------------------------------------
    def engine(self, name: str) -> Engine:
        if name in self._engines:
            return self._engines[name]
        cfg = self.get(name)
        engine = create_engine(
            build_url(cfg),
            pool_pre_ping=True,
            pool_recycle=1800,
            connect_args=self._connect_args(cfg),
            **self._engine_kwargs(cfg),
        )
        self._engines[name] = engine
        return engine

    def _connect_args(self, cfg: DataSourceConfig) -> dict:
        base = dict(cfg.options.get("connect_args", {}))
        # apply a statement timeout where the driver supports it
        if cfg.db_type == "postgresql" and "options" not in base:
            base["options"] = f"-c statement_timeout={self.query_timeout * 1000}"
        if cfg.db_type == "sqlite":
            base.setdefault("timeout", self.query_timeout)
        return base

    def _engine_kwargs(self, cfg: DataSourceConfig) -> dict:
        kwargs: dict = {}
        if cfg.db_type in ("mysql", "oracle", "mssql", "postgresql"):
            kwargs["execution_options"] = {"timeout": self.query_timeout}
        return kwargs

    def ping(self, name: str) -> dict:
        engine = self.engine(name)
        from sqlalchemy import inspect as sa_inspect
        with engine.connect() as conn:
            version = conn.execute(text("SELECT 1")).scalar()
            try:
                raw_version = conn.execute(text("SELECT VERSION()")).scalar()
            except Exception:
                raw_version = None
        return {"ok": True, "database": str(version), "version": raw_version}
