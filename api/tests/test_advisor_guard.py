from __future__ import annotations

import pytest

from query_doctor.domain.advisor import IndexCandidate, candidate_for_scan, filter_columns
from query_doctor.domain.plan import PlanNode
from query_doctor.domain.sqlguard import (
    UnsafeSqlError,
    has_parameters,
    validate_index_ddl,
    validate_readonly,
)


def scan(filter_text: str, alias: str = "o", relation: str = "orders") -> PlanNode:
    return PlanNode(
        node_id=1, node_type="Seq Scan", relation=relation, alias=alias, schema="public", filter=filter_text
    )


@pytest.mark.parametrize(
    ("expression", "equality", "ranges"),
    [
        ("(o.customer_id = 42)", ["customer_id"], []),
        ("((o.status)::text = 'pending'::text)", ["status"], []),
        ("((o.status = 'pending'::text) AND (o.created_at >= '2026-01-01'::timestamptz))", ["status"], ["created_at"]),
        ("(o.total > 10)", [], ["total"]),
        ("(o.created_at BETWEEN '2026-01-01' AND '2026-02-01')", [], ["created_at"]),
        ("(o.customer_id = c.id)", ["customer_id"], []),  # join condition: the outer row supplies c.id
        ("(c.id = o.customer_id)", ["customer_id"], []),
        ("(o.id = ANY ('{1,2}'::integer[]))", ["id"], []),  # = ANY is an index lookup too
        ("(lower(o.email) = 'x'::text)", [], []),  # expression on the column: a plain index cannot help
        ("(o.a = o.b)", [], []),
        ("((o.a = 1) OR (o.b = 2))", [], []),
        ("this is not sql )(", [], []),
        ("", [], []),
    ],
)
def test_filter_columns(expression: str, equality: list[str], ranges: list[str]) -> None:
    assert filter_columns(scan(expression), expression) == (equality, ranges)


def test_candidate_ddl_quotes_odd_identifiers_and_keeps_order() -> None:
    node = scan("((o.status = 'x'::text) AND (o.\"Created At\" > 1))", relation="Order Lines")
    candidate = candidate_for_scan(node, "r")
    assert candidate is not None
    assert candidate.columns == ("status", "Created At")
    assert candidate.ddl == 'CREATE INDEX ON public."Order Lines" (status, "Created At")'


def test_candidate_is_capped_at_three_columns_and_needs_a_usable_filter() -> None:
    wide = scan("((o.a = 1) AND (o.b = 2) AND (o.c = 3) AND (o.d = 4) AND (o.e > 5))")
    assert len((candidate_for_scan(wide, "r") or IndexCandidate(None, "", (), "", 0)).columns) == 3
    assert candidate_for_scan(scan("((o.a = 1) OR (o.b = 2))"), "r") is None


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM t WHERE a = 1",
        "WITH x AS (SELECT 1) SELECT * FROM x",
        "SELECT a FROM t WHERE b = $1 AND c = 'x;y'",
        "SELECT total FROM orders ORDER BY total OFFSET 5 LIMIT 1",
        "SELECT * FROM a UNION ALL SELECT * FROM b",
        "SELECT percentile_disc(0.5) WITHIN GROUP (ORDER BY total) FROM orders",
        "SELECT 1;",
    ],
)
def test_guard_accepts_plain_selects(sql: str) -> None:
    assert validate_readonly(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM t",
        "UPDATE t SET a = 1",
        "INSERT INTO t VALUES (1)",
        "DROP TABLE t",
        "CREATE TABLE x AS SELECT 1",
        "SELECT 1; SELECT 2",
        "SELECT 1; DROP TABLE t",
        "SELECT * INTO t2 FROM t",
        "SELECT * FROM t FOR UPDATE",
        "WITH d AS (DELETE FROM t RETURNING *) SELECT * FROM d",
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT set_config('statement_timeout', '0', false)",
        "SELECT pg_terminate_backend(1)",
        "SELECT dblink('host=evil', 'select 1')",
        "SELECT hypopg_reset()",
        "EXPLAIN SELECT 1",
        "SET ROLE postgres",
        "COPY t TO '/tmp/x'",
        "",
        " ; ",
        "SELECT (",
    ],
)
def test_guard_rejects_everything_else(sql: str) -> None:
    with pytest.raises(UnsafeSqlError):
        validate_readonly(sql)


def test_guard_rejects_oversized_statements() -> None:
    with pytest.raises(UnsafeSqlError, match="longer"):
        validate_readonly("SELECT " + "1," * 20_000 + "1")


def test_parameter_detection() -> None:
    assert has_parameters("SELECT * FROM t WHERE a = $1")
    assert not has_parameters("SELECT * FROM t WHERE a = 1")


def test_index_ddl_validation() -> None:
    assert validate_index_ddl("CREATE INDEX ON orders (customer_id);") == "CREATE INDEX ON orders (customer_id)"
    assert validate_index_ddl("create unique index i on t (a DESC, b)")
    for bad in ["DROP INDEX x", "CREATE INDEX ON t (a); DROP TABLE t", "CREATE TABLE t (a int)", "", "CREATE INDEX"]:
        with pytest.raises(UnsafeSqlError):
            validate_index_ddl(bad)
