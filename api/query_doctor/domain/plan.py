from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class PlanNode:
    """One node of an EXPLAIN (FORMAT JSON) plan. Per-loop figures are kept as PostgreSQL reports
    them; the ``total_*`` helpers multiply by ``loops`` (an inner nested-loop node runs many times)."""

    node_id: int
    node_type: str
    relation: str | None = None
    schema: str | None = None
    alias: str | None = None
    index_name: str | None = None
    filter: str | None = None
    index_cond: str | None = None
    join_filter: str | None = None
    hash_cond: str | None = None
    sort_key: list[str] = field(default_factory=list)
    startup_cost: float = 0.0
    total_cost: float = 0.0
    plan_rows: float = 0.0
    plan_width: int = 0
    # ANALYZE only
    actual_rows: float | None = None
    actual_loops: int | None = None
    actual_total_time: float | None = None  # ms per loop, includes children
    rows_removed_by_filter: float = 0.0
    heap_fetches: int | None = None
    sort_method: str | None = None
    sort_space_used_kb: int | None = None
    sort_space_type: str | None = None
    hash_batches: int | None = None
    hash_peak_memory_kb: int | None = None
    shared_hit: int = 0
    shared_read: int = 0
    children: list[PlanNode] = field(default_factory=list)

    @property
    def analyzed(self) -> bool:
        return self.actual_rows is not None

    @property
    def loops(self) -> int:
        return self.actual_loops if self.actual_loops is not None else 1

    @property
    def rows_total(self) -> float | None:
        return None if self.actual_rows is None else self.actual_rows * self.loops

    @property
    def rows_scanned(self) -> float | None:
        """Rows the node looked at: those it returned plus those its filter threw away."""
        if self.actual_rows is None:
            return None
        return (self.actual_rows + self.rows_removed_by_filter) * self.loops

    @property
    def total_time(self) -> float | None:
        return None if self.actual_total_time is None else self.actual_total_time * self.loops

    @property
    def exclusive_time(self) -> float | None:
        """Time spent in this node itself: its total minus what its children took."""
        own = self.total_time
        if own is None:
            return None
        below = sum(c.total_time or 0.0 for c in self.children)
        return max(own - below, 0.0)

    @property
    def estimate_ratio(self) -> float | None:
        """How far the planner's row estimate was from reality (>=1, direction in ``estimate_error``)."""
        if self.actual_rows is None or self.loops == 0:
            return None
        hi, lo = max(self.actual_rows, self.plan_rows), min(self.actual_rows, self.plan_rows)
        return hi / max(lo, 1.0)

    @property
    def estimate_error(self) -> str | None:
        if self.actual_rows is None or self.loops == 0:
            return None
        if self.actual_rows == self.plan_rows:
            return None
        return "under" if self.actual_rows > self.plan_rows else "over"

    @property
    def uses_hypothetical_index(self) -> bool:
        return bool(self.index_name and self.index_name.startswith("<"))

    @property
    def label(self) -> str:
        if self.relation:
            return f"{self.node_type} on {self.relation}"
        return self.node_type

    def walk(self) -> Iterator[PlanNode]:
        yield self
        for child in self.children:
            yield from child.walk()


@dataclass(slots=True)
class Plan:
    root: PlanNode
    planning_time: float | None
    execution_time: float | None
    analyzed: bool

    @property
    def total_cost(self) -> float:
        return self.root.total_cost

    def nodes(self) -> list[PlanNode]:
        return list(self.root.walk())

    def by_id(self, node_id: int) -> PlanNode | None:
        return next((n for n in self.root.walk() if n.node_id == node_id), None)

    def under_limit(self, node_id: int) -> bool:
        """True if a Limit node sits above ``node_id``: it may legitimately stop early, so it can
        return far fewer rows than planned."""

        def search(node: PlanNode, limited: bool) -> bool | None:
            if node.node_id == node_id:
                return limited
            for child in node.children:
                found = search(child, limited or node.node_type == "Limit")
                if found is not None:
                    return found
            return None

        return bool(search(self.root, False))

    def uses_hypothetical_index(self) -> bool:
        return any(n.uses_hypothetical_index for n in self.root.walk())


class PlanParseError(ValueError):
    pass


def _opt_int(value: Any) -> int | None:
    return None if value is None else int(value)


def parse_explain(document: Any) -> Plan:
    """Parse the value of ``EXPLAIN (FORMAT JSON)``: a one-element list holding ``Plan``."""
    try:
        entry = document[0] if isinstance(document, list) else document
        raw_root = entry["Plan"]
    except (KeyError, IndexError, TypeError) as error:
        raise PlanParseError("not an EXPLAIN (FORMAT JSON) document") from error

    counter = 0

    def build(raw: dict[str, Any]) -> PlanNode:
        nonlocal counter
        node = PlanNode(
            node_id=counter,
            node_type=str(raw["Node Type"]),
            relation=raw.get("Relation Name"),
            schema=raw.get("Schema"),
            alias=raw.get("Alias"),
            index_name=raw.get("Index Name"),
            filter=raw.get("Filter"),
            index_cond=raw.get("Index Cond"),
            join_filter=raw.get("Join Filter"),
            hash_cond=raw.get("Hash Cond"),
            sort_key=list(raw.get("Sort Key", [])),
            startup_cost=float(raw.get("Startup Cost", 0.0)),
            total_cost=float(raw.get("Total Cost", 0.0)),
            plan_rows=float(raw.get("Plan Rows", 0.0)),
            plan_width=int(raw.get("Plan Width", 0)),
            actual_rows=raw.get("Actual Rows"),
            actual_loops=_opt_int(raw.get("Actual Loops")),
            actual_total_time=raw.get("Actual Total Time"),
            rows_removed_by_filter=float(raw.get("Rows Removed by Filter", 0.0)),
            heap_fetches=_opt_int(raw.get("Heap Fetches")),
            sort_method=raw.get("Sort Method"),
            sort_space_used_kb=_opt_int(raw.get("Sort Space Used")),
            sort_space_type=raw.get("Sort Space Type"),
            hash_batches=_opt_int(raw.get("Hash Batches")),
            hash_peak_memory_kb=_opt_int(raw.get("Peak Memory Usage")),
            shared_hit=int(raw.get("Shared Hit Blocks", 0)),
            shared_read=int(raw.get("Shared Read Blocks", 0)),
        )
        counter += 1
        node.children = [build(child) for child in raw.get("Plans", [])]
        return node

    root = build(raw_root)
    return Plan(
        root=root,
        planning_time=entry.get("Planning Time"),
        execution_time=entry.get("Execution Time"),
        analyzed="Execution Time" in entry,
    )
