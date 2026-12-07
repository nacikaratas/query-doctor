"""Demo-only: check the advice against reality. For each demo query it asks hypopg what an index
would do, then creates the REAL index, re-plans and re-runs the query, and drops it again.

Never run this against a database you care about: it creates (and drops) real indexes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import psycopg

from .application.service import QueryDoctor

QUERIES: list[tuple[str, str]] = [
    ("orders by customer", "SELECT id, total, status, created_at FROM orders WHERE customer_id = 4242"),
    ("items of one order", "SELECT product_id, qty, price FROM order_items WHERE order_id = 123456"),
    ("customer by email", "SELECT id, country, city FROM customers WHERE email = 'user4242@example.com'"),
    (
        "pending in the last weeks",
        "SELECT count(*), sum(total) FROM orders WHERE status = 'pending' AND created_at >= timestamptz '2026-10-01'",
    ),
    (
        "latest orders (top-N)",
        "SELECT id, customer_id, total, created_at FROM orders ORDER BY created_at DESC LIMIT 20",
    ),
]


@dataclass(frozen=True, slots=True)
class Validation:
    name: str
    ddl: str
    cost_before: float
    cost_hypothetical: float
    cost_real: float
    ms_before: float
    ms_after: float
    node_after: str

    @property
    def prediction_ratio(self) -> float:
        hi, lo = max(self.cost_hypothetical, self.cost_real), min(self.cost_hypothetical, self.cost_real)
        return hi / max(lo, 1e-9)

    @property
    def speedup(self) -> float:
        return self.ms_before / max(self.ms_after, 1e-3)


def validate_advice(doctor: QueryDoctor, dsn: str, log: Callable[[str], None] = print) -> list[Validation]:
    out: list[Validation] = []
    with psycopg.connect(dsn, autocommit=True) as admin:
        for name, sql in QUERIES:
            before = doctor.analyze(sql)
            if not before.candidates:
                log(f"{name}: no candidate")
                continue
            candidate = before.candidates[0]
            trial = doctor.try_index(sql, candidate.ddl)
            index_name = "qd_validate_idx"
            real_ddl = candidate.ddl.replace("CREATE INDEX ON", f"CREATE INDEX {index_name} ON")
            admin.execute(real_ddl)
            admin.execute(f"ANALYZE {candidate.table}")
            try:
                after = doctor.analyze(sql)
            finally:
                admin.execute(f"DROP INDEX IF EXISTS {index_name}")
                admin.execute(f"ANALYZE {candidate.table}")
            out.append(
                Validation(
                    name,
                    candidate.ddl,
                    before.plan.total_cost,
                    trial.cost_after,
                    after.plan.total_cost,
                    before.plan.execution_time or 0.0,
                    after.plan.execution_time or 0.0,
                    after.plan.root.node_type if not after.plan.root.children else after.plan.nodes()[-1].node_type,
                )
            )
            log(f"{name}: done")
    return out


def format_table(rows: list[Validation]) -> str:
    head = (
        f"{'query':<28}{'cost before':>12}{'hypopg':>10}{'real idx':>10}{'ratio':>7}"
        f"{'ms before':>11}{'ms after':>10}{'speedup':>9}"
    )
    lines = [head, "-" * len(head)]
    for r in rows:
        lines.append(
            f"{r.name:<28}{r.cost_before:>12,.0f}{r.cost_hypothetical:>10,.1f}{r.cost_real:>10,.1f}"
            f"{r.prediction_ratio:>6.1f}x{r.ms_before:>11.2f}{r.ms_after:>10.3f}{r.speedup:>8.0f}x"
        )
        lines.append(f"    {r.ddl}  -> plan ends in {r.node_after}")
    return "\n".join(lines)
