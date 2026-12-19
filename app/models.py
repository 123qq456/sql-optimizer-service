"""Unified request/response models shared by REST API and MCP tools.

Every database adapter maps its native output into these shapes, so the
agent always sees one consistent format regardless of the underlying engine.
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field


class Severity(str, Enum):
    error = "error"
    warning = "warning"
    info = "info"


class DataSourceInfo(BaseModel):
    name: str
    db_type: str
    host: Optional[str] = None
    port: Optional[int] = None
    database: Optional[str] = None
    description: str = ""
    readonly: bool = True


# ---------------- antipattern findings ----------------

class Finding(BaseModel):
    rule_id: str
    severity: Severity
    title: str
    description: str
    suggestion: str
    bad_example: Optional[str] = None
    good_example: Optional[str] = None
    location: Optional[str] = None  # e.g. "statement #2"


# ---------------- index suggestions ----------------

class IndexSuggestion(BaseModel):
    table: str
    columns: list[str]
    include_columns: list[str] = Field(default_factory=list)  # SQL Server INCLUDE
    kind: str = "composite"  # composite | covering | partial
    reason: str
    ddl: str
    already_exists: bool = False


# ---------------- execution plan ----------------

class ExplainResult(BaseModel):
    datasource: Optional[str] = None
    db_type: str
    mode: str = "explain"  # explain | explain_analyze
    structured: Optional[Any] = None  # unified plan tree when the engine offers JSON
    raw: Any = None  # engine-native output (text or dict)
    warnings: list[str] = Field(default_factory=list)


# ---------------- slow queries ----------------

class SlowQuery(BaseModel):
    rank: int
    query_text: str
    execution_count: Optional[int] = None
    total_time_ms: Optional[float] = None
    mean_time_ms: Optional[float] = None
    max_time_ms: Optional[float] = None
    rows_examined: Optional[int] = None
    rows_returned: Optional[int] = None
    extra: dict[str, Any] = Field(default_factory=dict)


class SlowQueriesResult(BaseModel):
    datasource: str
    db_type: str
    source: str  # system view the data came from
    window_hours: int
    queries: list[SlowQuery] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


# ---------------- index / table stats ----------------

class IndexUsageEntry(BaseModel):
    schema_name: Optional[str] = None
    table: str
    index_name: str
    columns: list[str] = Field(default_factory=list)
    reads: Optional[int] = None
    writes: Optional[int] = None
    size_bytes: Optional[int] = None
    unused: Optional[bool] = None
    extra: dict[str, Any] = Field(default_factory=dict)


class TableStatsEntry(BaseModel):
    schema_name: Optional[str] = None
    table: str
    row_estimate: Optional[int] = None
    size_bytes: Optional[int] = None
    extra: dict[str, Any] = Field(default_factory=dict)


class SchemaEntry(BaseModel):
    column_name: str
    data_type: str
    nullable: Optional[bool] = None
    key: Optional[str] = None  # PK / FK / index member hint when available
    extra: dict[str, Any] = Field(default_factory=dict)


class SchemaResult(BaseModel):
    datasource: str
    db_type: str
    tables: dict[str, list[SchemaEntry]] = Field(default_factory=dict)
    indexes: dict[str, list[dict]] = Field(default_factory=dict)
    ddl: dict[str, str] = Field(default_factory=dict)


# ---------------- combined report ----------------

class OptimizeReport(BaseModel):
    datasource: Optional[str] = None
    db_type: Optional[str] = None
    sql: str
    statement_count: int = 1
    findings: list[Finding] = Field(default_factory=list)
    explain: Optional[ExplainResult] = None
    index_suggestions: list[IndexSuggestion] = Field(default_factory=list)
    methodology: list[str] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)
