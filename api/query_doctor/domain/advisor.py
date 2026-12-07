from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from .plan import PlanNode

logging.getLogger("sqlglot").setLevel(logging.ERROR)

MAX_INDEX_COLUMNS = 3
_SIMPLE_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")
_RANGE = (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between)


@dataclass(frozen=True, slots=True)
class IndexCandidate:
    schema: str | None
    table: str
    columns: tuple[str, ...]  # may carry a " DESC" suffix
    reason: str
    node_id: int

    @property
    def ddl(self) -> str:
        cols = ", ".join(_column_sql(c) for c in self.columns)
        return f"CREATE INDEX ON {_ident(self.schema) + '.' if self.schema else ''}{_ident(self.table)} ({cols})"

    @property
    def key(self) -> tuple[str | None, str, tuple[str, ...]]:
        return (self.schema, self.table, self.columns)


def _ident(name: str) -> str:
    return name if _SIMPLE_IDENT.match(name) else '"' + name.replace('"', '""') + '"'


def _column_sql(column: str) -> str:
    if column.endswith(" DESC"):
        return _ident(column[: -len(" DESC")]) + " DESC"
    return _ident(column)


def _unwrap(node: Any) -> Any:
    while isinstance(node, (exp.Paren, exp.Cast)):
        node = node.this
    return node


def _conjuncts(node: Any) -> list[Any]:
    if isinstance(node, exp.Paren):
        return _conjuncts(node.this)
    if isinstance(node, exp.And):
        return _conjuncts(node.left) + _conjuncts(node.right)
    return [node]


def _own_column(node: Any, owners: set[str]) -> str | None:
    """Column name if ``node`` is a plain column of this scan (qualified with its alias or table)."""
    node = _unwrap(node)
    if isinstance(node, exp.Column) and (not node.table or node.table in owners):
        return node.name
    return None


def filter_columns(node: PlanNode, expression: str | None) -> tuple[list[str], list[str]]:
    """Split a node's filter into (equality columns, range columns) of the node's own table.

    A comparison with a column of another relation (a nested-loop join condition) counts as equality:
    the outer row supplies the value, which is exactly what an index probe needs.
    """
    if not expression:
        return [], []
    try:
        tree = sqlglot.parse_one(expression, read="postgres")
    except SqlglotError:
        return [], []
    owners = {n for n in (node.alias, node.relation) if n}
    equality: list[str] = []
    ranges: list[str] = []
    for part in _conjuncts(tree):
        if isinstance(part, (exp.EQ, exp.In)):
            left = _own_column(part.this, owners)
            right = _own_column(part.args.get("expression"), owners) if isinstance(part, exp.EQ) else None
            if left and right:  # col = col inside one table: not an index lookup
                continue
            if isinstance(part, exp.EQ) and left is None:
                left = right
            if left and left not in equality:
                equality.append(left)
        elif isinstance(part, _RANGE):
            col = _own_column(part.this, owners)
            if col is None and not isinstance(part, exp.Between):
                col = _own_column(part.args.get("expression"), owners)
            if col and col not in ranges:
                ranges.append(col)
    return equality, ranges


def candidate_for_scan(node: PlanNode, reason: str) -> IndexCandidate | None:
    """Index that would let a filtered Seq Scan become an index probe: equality columns first, then
    one range column (anything after a range column cannot narrow the scan)."""
    if not node.relation:
        return None
    equality, ranges = filter_columns(node, node.filter or node.join_filter)
    columns = equality[:MAX_INDEX_COLUMNS]
    if ranges and len(columns) < MAX_INDEX_COLUMNS:
        columns.append(ranges[0])
    if not columns:
        return None
    return IndexCandidate(node.schema, node.relation, tuple(columns), reason, node.node_id)


def candidate_for_sort(scan: PlanNode, sort: PlanNode, reason: str) -> IndexCandidate | None:
    """ORDER BY ... LIMIT over one table: an index in sort order avoids sorting the whole table."""
    if not scan.relation or scan.node_type != "Seq Scan":
        return None
    owners = {n for n in (scan.alias, scan.relation) if n}
    sort_columns: list[str] = []
    for key in sort.sort_key:
        match = re.match(r"^(?:(\w+)\.)?(\w+)(?:\s+(DESC|ASC))?(?:\s+NULLS\s+\w+)?$", key.strip(), re.I)
        if not match or (match.group(1) and match.group(1) not in owners):
            return None
        direction = (match.group(3) or "").upper()
        sort_columns.append(match.group(2) + (" DESC" if direction == "DESC" else ""))
    equality, _ = filter_columns(scan, scan.filter)
    columns = [*equality, *sort_columns][:MAX_INDEX_COLUMNS]
    if not sort_columns:
        return None
    return IndexCandidate(scan.schema, scan.relation, tuple(columns), reason, sort.node_id)
