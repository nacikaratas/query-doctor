from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from query_doctor.domain.plan import Plan, parse_explain

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_plan(name: str) -> Plan:
    """A real EXPLAIN (ANALYZE, BUFFERS, VERBOSE, FORMAT JSON) captured from PostgreSQL 16."""
    return parse_explain(json.loads((FIXTURES / f"{name}.json").read_text()))


def raw_node(node_type: str, **fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "Node Type": node_type,
        "Startup Cost": 0.0,
        "Total Cost": fields.pop("cost", 100.0),
        "Plan Rows": fields.pop("rows", 10),
        "Plan Width": 8,
    }
    base.update(fields)
    return base


def raw_plan(root: dict[str, Any], analyzed: bool = True, execution: float = 10.0) -> Plan:
    entry: dict[str, Any] = {"Plan": root, "Planning Time": 0.1}
    if analyzed:
        entry["Execution Time"] = execution
    return parse_explain([entry])


def analyzed(node_type: str, actual_rows: float, **fields: Any) -> dict[str, Any]:
    """A node with ANALYZE figures. ``loops`` and ``time`` are shortcuts; the rest are raw JSON keys."""
    loops = fields.pop("loops", 1)
    time = fields.pop("time", 1.0)
    # By default the planner guessed right; tests override ``rows`` to provoke misestimates.
    fields.setdefault("rows", actual_rows)
    return raw_node(
        node_type,
        **{"Actual Rows": actual_rows, "Actual Loops": loops, "Actual Total Time": time, **fields},
    )
