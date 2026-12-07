from __future__ import annotations

import psycopg
import pytest
from fastapi.testclient import TestClient

from query_doctor.application.ports import AnalysisTimeoutError, InvalidQueryError
from query_doctor.application.service import QueryDoctor
from query_doctor.domain.rules import analyze_plan
from query_doctor.domain.sqlguard import UnsafeSqlError
from query_doctor.infrastructure.explainer import TemplateExplainer
from query_doctor.infrastructure.pg import PgDatabase
from query_doctor.interface.api import create_app

pytestmark = pytest.mark.integration

BY_CUSTOMER = "SELECT id, total FROM orders WHERE customer_id = 4242"


@pytest.fixture
def db(shop: str) -> PgDatabase:
    return PgDatabase(shop, statement_timeout_ms=20_000)


@pytest.fixture
def doctor(db: PgDatabase) -> QueryDoctor:
    return QueryDoctor(db, TemplateExplainer())


def row_count(conn: psycopg.Connection[tuple[object, ...]], table: str = "orders") -> int:
    row = conn.execute(f"SELECT count(*) FROM {table}").fetchone()
    assert row is not None
    return int(str(row[0]))


# ---- pg_stat_statements ------------------------------------------------------------------------
def test_slow_queries_ranks_the_workload_and_hides_housekeeping(doctor: QueryDoctor) -> None:
    stats = doctor.slow_queries(20, "total_time")
    texts = [s.query for s in stats]
    assert any("customer_id = $1" in t for t in texts)
    assert not any(t.upper().startswith(("EXPLAIN", "SELECT PG_", "SET ")) or "hypopg" in t for t in texts)
    totals = [s.total_time_ms for s in stats]
    assert totals == sorted(totals, reverse=True)
    pk = next(s for s in stats if "WHERE id = $1" in s.query)
    assert pk.calls >= 10 and pk.mean_time_ms < 5
    by_calls = doctor.slow_queries(3, "calls")
    assert [s.calls for s in by_calls] == sorted((s.calls for s in by_calls), reverse=True)


def test_statement_from_pg_stat_statements_gets_a_generic_plan(doctor: QueryDoctor) -> None:
    stat = next(s for s in doctor.slow_queries(30) if "customer_id = $1" in s.query)
    report = doctor.analyze_stat(stat.queryid, explain=True)
    assert report.mode == "generic" and not report.plan.analyzed
    assert [f.rule for f in report.findings] == ["SEQ_SCAN_FILTER"]  # found from estimated cost alone
    assert report.explanation is not None


# ---- real plans, real rules --------------------------------------------------------------------
def test_missing_index_is_found_with_ddl_and_timings(doctor: QueryDoctor) -> None:
    report = doctor.analyze(BY_CUSTOMER)
    assert report.mode == "analyze" and report.plan.analyzed and (report.plan.execution_time or 0) > 0
    finding = report.findings[0]
    assert finding.rule == "SEQ_SCAN_FILTER" and finding.severity.value == "critical"
    assert report.candidates[0].ddl == "CREATE INDEX ON public.orders (customer_id)"
    assert report.plan.root.relation == "orders" and report.plan.root.rows_removed_by_filter > 90_000


def test_primary_key_lookup_is_clean(doctor: QueryDoctor) -> None:
    assert doctor.analyze("SELECT * FROM orders WHERE id = 777").findings == []


def test_top_n_and_spilling_sorts(doctor: QueryDoctor) -> None:
    top = doctor.analyze("SELECT id, total FROM orders ORDER BY created_at DESC LIMIT 20")
    assert top.candidates[0].ddl == "CREATE INDEX ON public.orders (created_at DESC)"
    spill = doctor.analyze("SELECT * FROM orders ORDER BY total OFFSET 50000 LIMIT 1")
    assert {"SORT_SPILL", "SORT_FOR_LIMIT"} <= {f.rule for f in spill.findings}


def test_estimate_only_does_not_execute(doctor: QueryDoctor) -> None:
    report = doctor.analyze(BY_CUSTOMER, analyze=False)
    assert report.mode == "estimate" and not report.plan.analyzed and report.plan.execution_time is None


# ---- the advice is verified against reality ----------------------------------------------------
def test_hypothetical_index_prediction_matches_a_real_index(
    doctor: QueryDoctor, admin: psycopg.Connection[tuple[object, ...]]
) -> None:
    ddl = "CREATE INDEX ON public.orders (customer_id)"
    trial = doctor.try_index(BY_CUSTOMER, ddl)
    assert trial.used and trial.improvement_pct > 90 and trial.size_bytes > 0
    assert trial.plan_after.uses_hypothetical_index()
    # nothing was created
    assert admin.execute("SELECT count(*) FROM pg_indexes WHERE tablename = 'orders'").fetchone() == (1,)

    admin.execute("CREATE INDEX trial_orders_customer ON orders (customer_id)")
    admin.execute("ANALYZE orders")
    try:
        real = doctor.analyze(BY_CUSTOMER)
        assert real.plan.root.node_type in {"Index Scan", "Bitmap Heap Scan"}
        assert real.findings == []  # the finding is gone once the index exists
        # hypopg's estimate is in the same ballpark as the planner's cost with the real index
        ratio = max(real.plan.total_cost, trial.cost_after) / min(real.plan.total_cost, trial.cost_after)
        assert ratio < 3
        assert (real.plan.execution_time or 0) < (
            doctor.analyze("SELECT 1", analyze=False).plan.execution_time or 1
        ) + 5
    finally:
        admin.execute("DROP INDEX IF EXISTS trial_orders_customer")
        admin.execute("ANALYZE orders")


def test_index_that_the_planner_would_ignore_is_reported_as_unused(doctor: QueryDoctor) -> None:
    trial = doctor.try_index(BY_CUSTOMER, "CREATE INDEX ON public.customers (country)")
    assert not trial.used and "would not use" in trial.verdict and trial.improvement_pct == pytest.approx(0, abs=1)


def test_statistics_advice_fixes_the_misestimate(
    doctor: QueryDoctor, admin: psycopg.Connection[tuple[object, ...]]
) -> None:
    sql = "SELECT count(*) FROM customers WHERE city = 'City_7' AND state = 'State_7'"
    before = doctor.analyze(sql)
    mis = next(f for f in before.findings if f.rule == "MISESTIMATE")
    ddl = str(mis.details["statistics_ddl"])
    assert ddl == "CREATE STATISTICS (dependencies) ON city, state FROM customers"
    admin.execute(ddl)
    admin.execute("ANALYZE customers")
    try:
        after = doctor.analyze(sql)
        assert "MISESTIMATE" not in {f.rule for f in after.findings}, [f.message for f in after.findings]
        scan = next(n for n in after.plan.nodes() if n.relation == "customers")
        assert (scan.estimate_ratio or 99) < 3
    finally:
        admin.execute("DROP STATISTICS IF EXISTS customers_city_state_stat")
        admin.execute("ANALYZE customers")


# ---- safety: defence in depth ------------------------------------------------------------------
def test_guard_blocks_writes_before_they_reach_postgres(
    doctor: QueryDoctor, admin: psycopg.Connection[tuple[object, ...]]
) -> None:
    before = row_count(admin)
    with pytest.raises(UnsafeSqlError):
        doctor.analyze("DELETE FROM orders")
    assert row_count(admin) == before


def test_database_layer_refuses_writes_even_if_the_guard_were_bypassed(
    db: PgDatabase, admin: psycopg.Connection[tuple[object, ...]]
) -> None:
    before = row_count(admin)
    with pytest.raises(InvalidQueryError, match="read-only"):
        db.explain("DELETE FROM orders", analyze=True, generic=False)  # EXPLAIN ANALYZE would run it
    admin.execute("CREATE SEQUENCE IF NOT EXISTS qd_seq")
    with pytest.raises(InvalidQueryError, match="read-only"):
        db.explain("SELECT nextval('qd_seq')", analyze=True, generic=False)
    assert row_count(admin) == before


def test_statement_timeout_cancels_long_analysis(shop: str) -> None:
    slow = PgDatabase(shop, statement_timeout_ms=300)
    with pytest.raises(AnalysisTimeoutError):
        slow.explain("SELECT pg_sleep(5)", analyze=True, generic=False)


def test_bad_sql_is_reported_not_raised_as_a_crash(doctor: QueryDoctor) -> None:
    with pytest.raises(InvalidQueryError, match="does not exist"):
        doctor.analyze("SELECT * FROM no_such_table")
    with pytest.raises(InvalidQueryError):
        doctor.analyze("SELECT nonsense FROM orders")


def test_hypothetical_indexes_do_not_leak_between_calls(doctor: QueryDoctor, db: PgDatabase) -> None:
    doctor.try_index(BY_CUSTOMER, "CREATE INDEX ON public.orders (customer_id)")
    again = db.explain(BY_CUSTOMER, analyze=False, generic=False)
    assert not again.uses_hypothetical_index()


# ---- the HTTP surface on a real database ---------------------------------------------------------
def test_end_to_end_over_http(doctor: QueryDoctor) -> None:
    client = TestClient(create_app(doctor))
    queries = client.get("/api/queries?limit=5").json()
    assert len(queries) == 5 and all("query" in q for q in queries)

    report = client.post("/api/analyze", json={"sql": BY_CUSTOMER, "explain": True}).json()
    assert report["findings"][0]["rule"] == "SEQ_SCAN_FILTER"
    assert report["explanation"]["source"] == "template"
    ddl = report["candidates"][0]["ddl"]

    trial = client.post("/api/try-index", json={"sql": BY_CUSTOMER, "ddl": ddl}).json()
    assert trial["used"] is True and trial["improvement_pct"] > 90

    assert client.post("/api/analyze", json={"sql": "SELECT * FROM nope"}).status_code == 422
    assert client.post("/api/analyze", json={"sql": "UPDATE orders SET total = 0"}).status_code == 400
    assert client.post("/api/queries/123/analyze").status_code == 404


def test_findings_of_every_demo_query_are_stable(doctor: QueryDoctor) -> None:
    """The demo workload is the project's own regression suite: each query keeps its diagnosis."""
    expected = {
        "customer_id = $1": {"SEQ_SCAN_FILTER"},
        "order_id = $1": {"SEQ_SCAN_FILTER"},
        "WHERE id = $1": set(),
    }
    stats = doctor.slow_queries(30)
    for fragment, rules in expected.items():
        stat = next(s for s in stats if fragment in s.query and "FROM orders o" not in s.query)
        got = {f.rule for f in analyze_plan(doctor.analyze_stat(stat.queryid).plan)}
        assert got == rules, fragment
    # customers is small at test scale, so its generic-plan cost is below the estimate-only threshold;
    # with a concrete value the executed plan shows the discarded rows.
    email = doctor.analyze("SELECT id FROM customers WHERE email = 'user42@example.com'")
    assert email.findings[0].rule == "SEQ_SCAN_FILTER"
    assert email.candidates[0].ddl == "CREATE INDEX ON public.customers (email)"
