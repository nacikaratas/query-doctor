from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from ..domain.plan import Plan

QueryOrder = Literal["total_time", "mean_time", "calls", "rows"]


@dataclass(frozen=True, slots=True)
class QueryStat:
    queryid: str
    query: str
    calls: int
    total_time_ms: float
    mean_time_ms: float
    max_time_ms: float
    rows: int
    cache_hit_ratio: float | None  # shared_blks_hit / (hit + read)

    @property
    def analyzable(self) -> bool:
        """Only reads can be explained here; writes show up in the ranking but are not executed."""
        return self.query.lstrip().split(" ", 1)[0].upper() in {"SELECT", "WITH", "TABLE", "VALUES"}


@dataclass(frozen=True, slots=True)
class IndexTrialResult:
    ddl: str
    plan_before: Plan
    plan_after: Plan
    size_bytes: int


class DatabaseError(Exception):
    """The database refused or failed the request (message is safe to show)."""


class InvalidQueryError(DatabaseError):
    """The SQL does not run: syntax error, unknown table or column."""


class AnalysisTimeoutError(DatabaseError):
    """The statement exceeded the analysis timeout and was cancelled."""


class Database(Protocol):
    def slow_queries(self, limit: int, order: QueryOrder) -> list[QueryStat]: ...

    def query_text(self, queryid: str) -> str | None: ...

    def explain(self, sql: str, *, analyze: bool, generic: bool) -> Plan: ...

    def try_index(self, sql: str, ddl: str, *, generic: bool) -> IndexTrialResult: ...


@dataclass(frozen=True, slots=True)
class Explanation:
    text: str
    source: str  # "template" or the model name


class Explainer(Protocol):
    def explain(self, sql: str, plan: Plan, findings: list[object]) -> Explanation: ...


class ChatProvider(Protocol):
    """Provider-independent chat completion: OpenAI-compatible endpoints or a test double."""

    name: str

    def complete(self, system: str, user: str) -> str: ...
