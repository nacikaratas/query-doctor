from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from ..domain.advisor import IndexCandidate
from ..domain.plan import Plan
from ..domain.rules import Finding, RuleConfig, analyze_plan, index_candidates
from ..domain.sqlguard import has_parameters, validate_index_ddl, validate_readonly
from .ports import Database, Explainer, Explanation, QueryOrder, QueryStat

Mode = Literal["analyze", "estimate", "generic"]

WORTH_IT_PCT = 30.0
MAX_TRIALS = 5


class QueryNotFoundError(LookupError):
    pass


@dataclass(slots=True)
class Report:
    sql: str
    mode: Mode
    plan: Plan
    findings: list[Finding]
    candidates: list[IndexCandidate]
    explanation: Explanation | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def dominant_node_id(self) -> int | None:
        """The node that spent the most time itself (ANALYZE) or has the highest own cost."""
        nodes = self.plan.nodes()
        if self.plan.analyzed:
            best = max(nodes, key=lambda n: n.exclusive_time or 0.0)
        else:
            best = max(nodes, key=lambda n: n.total_cost - sum(c.total_cost for c in n.children))
        return best.node_id


@dataclass(slots=True)
class IndexTrial:
    ddl: str
    cost_before: float
    cost_after: float
    improvement_pct: float
    size_bytes: int
    used: bool
    verdict: str
    plan_before: Plan
    plan_after: Plan


class QueryDoctor:
    def __init__(self, db: Database, explainer: Explainer, rules: RuleConfig | None = None) -> None:
        self._db = db
        self._explainer = explainer
        self._rules = rules or RuleConfig()

    def slow_queries(self, limit: int = 20, order: QueryOrder = "total_time") -> list[QueryStat]:
        return self._db.slow_queries(limit, order)

    def analyze(self, sql: str, *, analyze: bool = True, explain: bool = False) -> Report:
        """Plan (and by default run) a read-only query, apply the rules, optionally explain.

        A query with ``$1`` placeholders (as pg_stat_statements stores it) cannot be executed, so it
        gets a *generic* plan: honest about cost, blind to the actual parameter values.
        """
        statement = validate_readonly(sql)
        notes: list[str] = []
        if has_parameters(statement):
            mode: Mode = "generic"
            notes.append(
                "Query contains $n placeholders: showing the generic plan. Estimates ignore parameter "
                "values and nothing was executed. Paste a concrete query for ANALYZE timings."
            )
            plan = self._db.explain(statement, analyze=False, generic=True)
        elif analyze:
            mode = "analyze"
            plan = self._db.explain(statement, analyze=True, generic=False)
        else:
            mode = "estimate"
            plan = self._db.explain(statement, analyze=False, generic=False)
        findings = analyze_plan(plan, self._rules)
        report = Report(statement, mode, plan, findings, index_candidates(plan, findings), notes=notes)
        if explain:
            report.explanation = self._explainer.explain(statement, plan, list(findings))
        return report

    def analyze_stat(self, queryid: str, *, explain: bool = False) -> Report:
        text = self._db.query_text(queryid)
        if text is None:
            raise QueryNotFoundError(queryid)
        return self.analyze(text, explain=explain)

    def try_index(self, sql: str, ddl: str) -> IndexTrial:
        """What would the planner do if this index existed? Nothing is created (hypopg)."""
        statement = validate_readonly(sql)
        definition = validate_index_ddl(ddl)
        result = self._db.try_index(statement, definition, generic=has_parameters(statement))
        before, after = result.plan_before.total_cost, result.plan_after.total_cost
        improvement = 0.0 if before <= 0 else (1 - after / before) * 100
        used = result.plan_after.uses_hypothetical_index()
        if not used:
            verdict = "The planner would not use this index for this query."
        elif improvement >= WORTH_IT_PCT:
            verdict = f"Worth creating: estimated cost drops {improvement:.0f}%."
        else:
            verdict = f"Used, but the estimated gain is only {improvement:.0f}%: probably not worth the write cost."
        return IndexTrial(
            ddl=result.ddl,
            cost_before=before,
            cost_after=after,
            improvement_pct=improvement,
            size_bytes=result.size_bytes,
            used=used,
            verdict=verdict,
            plan_before=result.plan_before,
            plan_after=result.plan_after,
        )
