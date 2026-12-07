from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from .advisor import candidate_for_scan, candidate_for_sort, filter_columns
from .plan import Plan, PlanNode


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


@dataclass(frozen=True, slots=True)
class RuleConfig:
    seq_scan_min_rows: int = 10_000
    seq_scan_min_discard: float = 0.90
    seq_scan_critical_rows: int = 100_000
    seq_scan_critical_discard: float = 0.99
    seq_scan_min_cost: float = 1_000.0  # used when the plan was not executed
    misestimate_factor: float = 10.0
    misestimate_min_rows: int = 100
    heap_fetch_min: int = 1_000
    heap_fetch_ratio: float = 0.5
    sort_limit_min_rows: int = 10_000
    cold_read_blocks: int = 1_000


@dataclass(slots=True)
class Finding:
    rule: str
    severity: Severity
    node_id: int
    title: str
    message: str
    recommendation: str
    details: dict[str, Any] = field(default_factory=dict)


def _pct(part: float, whole: float) -> float:
    return 0.0 if whole <= 0 else 100.0 * part / whole


def _n(value: float) -> str:
    return f"{value:,.0f}"


def seq_scan_filter(plan: Plan, node: PlanNode, cfg: RuleConfig) -> Finding | None:
    if node.node_type != "Seq Scan" or not (node.filter or node.join_filter) or not node.relation:
        return None
    if node.analyzed:
        scanned = node.rows_scanned or 0.0
        discard = _pct(node.rows_removed_by_filter * node.loops, scanned) / 100
        if scanned < cfg.seq_scan_min_rows or discard < cfg.seq_scan_min_discard or node.loops == 0:
            return None
        critical = scanned >= cfg.seq_scan_critical_rows and discard >= cfg.seq_scan_critical_discard
        repeats = f", executed {node.loops:,} times" if node.loops > 1 else ""
        message = (
            f"Seq Scan on {node.relation} read {_n(scanned)} rows and kept {_n(node.rows_total or 0)} "
            f"({discard:.2%} thrown away by the filter){repeats}."
        )
        details: dict[str, Any] = {"rows_scanned": scanned, "discard_ratio": round(discard, 4)}
    else:
        if node.total_cost < cfg.seq_scan_min_cost:
            return None
        critical = False
        message = (
            f"Seq Scan on {node.relation} with a filter has an estimated cost of "
            f"{node.total_cost:,.0f} (plan not executed, so the discard ratio is unknown)."
        )
        details = {"estimated_cost": node.total_cost}
    candidate = candidate_for_scan(node, "filter on a sequentially scanned table")
    recommendation = (
        f"Create an index so the filter becomes an index probe: {candidate.ddl}."
        if candidate
        else "The filter cannot use a plain btree index (function, OR or pattern); rewrite it."
    )
    if candidate:
        details["index_ddl"] = candidate.ddl
    return Finding(
        "SEQ_SCAN_FILTER",
        Severity.CRITICAL if critical else Severity.WARNING,
        node.node_id,
        f"Missing index on {node.relation}",
        message,
        recommendation,
        details,
    )


def misestimate(plan: Plan, node: PlanNode, cfg: RuleConfig) -> Finding | None:
    ratio = node.estimate_ratio
    if ratio is None or ratio < cfg.misestimate_factor or node.actual_rows is None:
        return None
    if max(node.actual_rows, node.plan_rows) < cfg.misestimate_min_rows:
        return None
    if node.estimate_error == "over" and plan.under_limit(node.node_id):
        return None  # a Limit above stops the node early; fewer rows than planned is expected
    columns = filter_columns(node, node.filter)
    own = [*columns[0], *columns[1]]
    details: dict[str, Any] = {
        "estimated_rows": node.plan_rows,
        "actual_rows": node.actual_rows,
        "factor": round(ratio, 1),
        "direction": node.estimate_error,
    }
    if node.relation and len(own) >= 2:
        # `dependencies` only: with the default kinds the MCV list (100 entries) is consulted first and
        # silently wins whenever there are more distinct value pairs than that.
        details["statistics_ddl"] = f"CREATE STATISTICS (dependencies) ON {', '.join(own[:4])} FROM {node.relation}"
        recommendation = (
            f"The filter combines {', '.join(own[:4])}; the planner assumes they are independent. "
            f"If one column determines the other, tell it: {details['statistics_ddl']}; then ANALYZE {node.relation}."
        )
    elif node.relation:
        recommendation = f"Refresh statistics with ANALYZE {node.relation}, or raise the column's statistics target."
    else:
        recommendation = "Check the estimates of the nodes below; a wrong row count here comes from there."
    where = f" on {node.relation}" if node.relation else ""
    return Finding(
        "MISESTIMATE",
        Severity.WARNING if ratio < 100 else Severity.CRITICAL,
        node.node_id,
        "Row estimate is far off",
        f"{node.node_type}{where}: the planner expected {_n(node.plan_rows)} rows per loop but got "
        f"{_n(node.actual_rows)} ({ratio:.0f}x {node.estimate_error}estimate). Bad estimates "
        f"lead to bad join and scan choices.",
        recommendation,
        details,
    )


def sort_spill(plan: Plan, node: PlanNode, cfg: RuleConfig) -> Finding | None:
    if not node.sort_method or not node.sort_method.lower().startswith("external"):
        return None
    kb = node.sort_space_used_kb or 0
    suggestion = max(math.ceil(kb / 1024 * 1.5), 8)
    return Finding(
        "SORT_SPILL",
        Severity.WARNING,
        node.node_id,
        "Sort spilled to disk",
        f"Sort used '{node.sort_method}' and wrote {kb / 1024:,.1f} MB of temporary data to disk.",
        f"Give this query more sort memory, e.g. SET LOCAL work_mem = '{suggestion}MB' for it "
        f"(measure: work_mem is per sort node per connection), or add an index in sort order.",
        {"disk_kb": kb, "suggested_work_mem_mb": suggestion},
    )


def hash_spill(plan: Plan, node: PlanNode, cfg: RuleConfig) -> Finding | None:
    if node.node_type != "Hash" or (node.hash_batches or 1) <= 1:
        return None
    batches = node.hash_batches or 1
    peak_mb = (node.hash_peak_memory_kb or 0) / 1024
    suggestion = max(math.ceil(peak_mb * batches), 8)
    return Finding(
        "HASH_SPILL",
        Severity.WARNING,
        node.node_id,
        "Hash table did not fit in memory",
        f"The hash was split into {batches} batches (peak memory {peak_mb:,.1f} MB), so rows were written "
        f"to temporary files and re-read.",
        f"Raise work_mem for this query (about {suggestion}MB would fit it in one batch), or reduce "
        f"the rows entering the hash with a more selective filter.",
        {"batches": batches, "suggested_work_mem_mb": suggestion},
    )


def index_only_heap_fetches(plan: Plan, node: PlanNode, cfg: RuleConfig) -> Finding | None:
    if node.node_type != "Index Only Scan" or not node.heap_fetches or not node.relation:
        return None
    rows = node.rows_total or 0
    if node.heap_fetches < cfg.heap_fetch_min or node.heap_fetches < cfg.heap_fetch_ratio * rows:
        return None
    return Finding(
        "INDEX_ONLY_HEAP_FETCHES",
        Severity.INFO,
        node.node_id,
        "Index-only scan still visits the table",
        f"{node.node_type} on {node.relation} made {node.heap_fetches:,} heap fetches for {_n(rows)} rows: "
        f"the visibility map is out of date.",
        f"Run VACUUM {node.relation} (and check autovacuum settings) so index-only scans can skip the heap.",
        {"heap_fetches": node.heap_fetches},
    )


def sort_for_limit(plan: Plan, node: PlanNode, cfg: RuleConfig) -> Finding | None:
    if node.node_type != "Limit" or not node.children:
        return None
    sort = node.children[0]
    if sort.node_type != "Sort" or not sort.children:
        return None
    scan = sort.children[0]
    rows = scan.rows_total if scan.rows_total is not None else scan.plan_rows
    if rows < cfg.sort_limit_min_rows:
        return None
    candidate = candidate_for_sort(scan, sort, "ORDER BY ... LIMIT over a sequentially scanned table")
    details: dict[str, Any] = {"rows_sorted": rows}
    if candidate:
        details["index_ddl"] = candidate.ddl
        recommendation = f"An index in sort order lets PostgreSQL read just the first rows: {candidate.ddl}."
    else:
        recommendation = "Add an index matching the ORDER BY so the sort can be skipped."
    return Finding(
        "SORT_FOR_LIMIT",
        Severity.WARNING,
        sort.node_id,
        "Sorting a whole table to return a few rows",
        f"{_n(rows)} rows are sorted ({sort.sort_method or 'sort'}) only for the Limit above to keep the first ones.",
        recommendation,
        details,
    )


def cold_cache(plan: Plan, cfg: RuleConfig) -> Finding | None:
    root = plan.root
    if root.shared_read < cfg.cold_read_blocks or root.shared_read <= root.shared_hit:
        return None
    mb = root.shared_read * 8 / 1024
    return Finding(
        "LOW_CACHE_HIT",
        Severity.INFO,
        root.node_id,
        "Mostly read from disk",
        f"{root.shared_read:,} blocks ({mb:,.0f} MB) were read from outside shared_buffers vs "
        f"{root.shared_hit:,} hits. A second run may be much faster (warm cache).",
        "Re-run to compare warm timings; if it stays cold, the working set exceeds shared_buffers / RAM.",
        {"shared_read": root.shared_read, "shared_hit": root.shared_hit},
    )


_NODE_RULES = (
    seq_scan_filter,
    misestimate,
    sort_spill,
    hash_spill,
    index_only_heap_fetches,
    sort_for_limit,
)
_SEVERITY_ORDER = {Severity.CRITICAL: 0, Severity.WARNING: 1, Severity.INFO: 2}


def analyze_plan(plan: Plan, config: RuleConfig | None = None) -> list[Finding]:
    """Run every rule over every node. Most severe first, then plan order."""
    cfg = config or RuleConfig()
    findings: list[Finding] = []
    for node in plan.nodes():
        for rule in _NODE_RULES:
            finding = rule(plan, node, cfg)
            if finding:
                findings.append(finding)
    cold = cold_cache(plan, cfg) if plan.analyzed else None
    if cold:
        findings.append(cold)
    findings.sort(key=lambda f: (_SEVERITY_ORDER[f.severity], f.node_id))
    return findings


def index_candidates(plan: Plan, findings: list[Finding]) -> list[Any]:
    """The distinct index candidates behind the findings, in finding order."""
    seen: set[Any] = set()
    out: list[Any] = []
    for finding in findings:
        node = plan.by_id(finding.node_id)
        if node is None:
            continue
        candidate = None
        if finding.rule == "SEQ_SCAN_FILTER":
            candidate = candidate_for_scan(node, "filter on a sequentially scanned table")
        elif finding.rule == "SORT_FOR_LIMIT" and node.children:
            candidate = candidate_for_sort(node.children[0], node, finding.title)
        if candidate and candidate.key not in seen:
            seen.add(candidate.key)
            out.append(candidate)
    return out
