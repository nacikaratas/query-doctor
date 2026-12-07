from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class PlanNodeOut(_Out):
    node_id: int
    node_type: str
    label: str
    relation: str | None
    index_name: str | None
    filter: str | None
    index_cond: str | None
    total_cost: float
    plan_rows: float
    rows_total: float | None
    loops: int
    exclusive_time: float | None
    total_time: float | None
    rows_removed_by_filter: float
    estimate_ratio: float | None
    estimate_error: str | None
    sort_method: str | None
    hash_batches: int | None
    uses_hypothetical_index: bool
    children: list[PlanNodeOut]


class PlanOut(_Out):
    root: PlanNodeOut
    planning_time: float | None
    execution_time: float | None
    analyzed: bool
    total_cost: float


class FindingOut(_Out):
    rule: str
    severity: Literal["info", "warning", "critical"]
    node_id: int
    title: str
    message: str
    recommendation: str
    details: dict[str, object]


class CandidateOut(_Out):
    table: str
    columns: tuple[str, ...]
    ddl: str
    reason: str
    node_id: int


class ExplanationOut(_Out):
    text: str
    source: str


class ReportOut(_Out):
    sql: str
    mode: Literal["analyze", "estimate", "generic"]
    plan: PlanOut
    findings: list[FindingOut]
    candidates: list[CandidateOut]
    explanation: ExplanationOut | None
    notes: list[str]
    dominant_node_id: int | None


class QueryStatOut(_Out):
    queryid: str
    query: str
    calls: int
    total_time_ms: float
    mean_time_ms: float
    max_time_ms: float
    rows: int
    cache_hit_ratio: float | None
    analyzable: bool


class IndexTrialOut(_Out):
    ddl: str
    cost_before: float
    cost_after: float
    improvement_pct: float
    size_bytes: int
    used: bool
    verdict: str
    plan_before: PlanOut
    plan_after: PlanOut


class AnalyzeIn(BaseModel):
    sql: str = Field(min_length=1, max_length=20_000)
    analyze: bool = True
    explain: bool = False


class TrialIn(BaseModel):
    sql: str = Field(min_length=1, max_length=20_000)
    ddl: str = Field(min_length=1, max_length=2_000)
