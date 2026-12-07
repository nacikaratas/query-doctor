from __future__ import annotations

from query_doctor.domain.rules import RuleConfig, Severity, analyze_plan, index_candidates
from tests.helpers import analyzed, fixture_plan, raw_node, raw_plan


def rules_of(plan_name: str) -> list[str]:
    return [f.rule for f in analyze_plan(fixture_plan(plan_name))]


# ---- real plans captured from PostgreSQL ------------------------------------------------------
def test_missing_index_on_a_point_lookup_is_critical_and_comes_with_ddl() -> None:
    plan = fixture_plan("seq_scan_filter")
    findings = analyze_plan(plan)
    assert [f.rule for f in findings] == ["SEQ_SCAN_FILTER"]
    assert findings[0].severity is Severity.CRITICAL
    assert findings[0].details["index_ddl"] == "CREATE INDEX ON public.orders (customer_id)"
    assert [c.ddl for c in index_candidates(plan, findings)] == ["CREATE INDEX ON public.orders (customer_id)"]


def test_equality_column_comes_before_the_range_column() -> None:
    findings = analyze_plan(fixture_plan("composite_filter"))
    assert findings[0].details["index_ddl"] == "CREATE INDEX ON public.orders (status, created_at)"


def test_correlated_columns_get_statistics_advice() -> None:
    findings = {f.rule: f for f in analyze_plan(fixture_plan("misestimate"))}
    f = findings["MISESTIMATE"]
    assert f.details["direction"] == "under" and f.details["factor"] >= 10
    assert f.details["statistics_ddl"] == "CREATE STATISTICS (dependencies) ON city, state FROM customers"
    assert "independent" in f.recommendation


def test_sort_that_spills_and_feeds_a_limit() -> None:
    assert set(rules_of("sort_spill")) == {"SORT_SPILL", "SORT_FOR_LIMIT"}
    spill = next(f for f in analyze_plan(fixture_plan("sort_spill")) if f.rule == "SORT_SPILL")
    assert spill.details["disk_kb"] > 0 and "work_mem" in spill.recommendation


def test_top_n_sort_suggests_a_descending_index_and_is_not_a_misestimate() -> None:
    findings = analyze_plan(fixture_plan("top_n_sort"))
    assert [f.rule for f in findings] == ["SORT_FOR_LIMIT"]  # the Limit explains the 200k -> 20 rows
    assert findings[0].details["index_ddl"] == "CREATE INDEX ON public.orders (created_at DESC)"


def test_healthy_plans_stay_quiet() -> None:
    assert rules_of("pk_lookup") == []
    assert rules_of("hash_join") == []  # heavy, but a full scan feeding an aggregate is legitimate


# ---- crafted plans for cases that are hard to provoke -----------------------------------------
def test_threshold_boundaries_for_seq_scan() -> None:
    def scan(returned: int, removed: int) -> list[str]:
        node = analyzed(
            "Seq Scan",
            returned,
            **{"Relation Name": "t", "Alias": "t", "Filter": "(t.a = 1)", "Rows Removed by Filter": removed},
        )
        return [f.rule for f in analyze_plan(raw_plan(node))]

    assert scan(10, 9_990) == ["SEQ_SCAN_FILTER"]  # 10,000 scanned, 99.9% discarded
    assert scan(10, 9_980) == []  # 9,990 scanned: below the minimum
    assert scan(2_000, 8_000) == []  # only 80% discarded: the filter is not selective
    assert scan(0, 100_000) == ["SEQ_SCAN_FILTER"]


def test_seq_scan_without_filter_is_not_a_missing_index() -> None:
    node = analyzed("Seq Scan", 500_000, **{"Relation Name": "t", "Alias": "t"})
    assert analyze_plan(raw_plan(node)) == []


def test_estimate_only_plan_uses_cost_instead_of_discard_ratio() -> None:
    cheap = raw_node("Seq Scan", cost=50.0, **{"Relation Name": "t", "Alias": "t", "Filter": "(t.a = 1)"})
    costly = raw_node("Seq Scan", cost=5_000.0, **{"Relation Name": "t", "Alias": "t", "Filter": "(t.a = 1)"})
    assert analyze_plan(raw_plan(cheap, analyzed=False)) == []
    found = analyze_plan(raw_plan(costly, analyzed=False))
    assert found[0].rule == "SEQ_SCAN_FILTER" and found[0].severity is Severity.WARNING


def test_nested_loop_inner_seq_scan_is_reported_with_its_repeat_count() -> None:
    inner = analyzed(
        "Seq Scan",
        2,
        loops=5_000,
        **{
            "Relation Name": "orders",
            "Alias": "o",
            "Schema": "public",
            "Filter": "(o.customer_id = c.id)",
            "Rows Removed by Filter": 99_998,
        },
    )
    root = analyzed(
        "Nested Loop",
        10_000,
        Plans=[analyzed("Seq Scan", 5_000, **{"Relation Name": "customers", "Alias": "c"}), inner],
    )
    findings = analyze_plan(raw_plan(root))
    assert findings[0].rule == "SEQ_SCAN_FILTER" and "executed 5,000 times" in findings[0].message
    assert findings[0].details["index_ddl"] == "CREATE INDEX ON public.orders (customer_id)"  # the join column


def test_misestimate_needs_size_and_ignores_never_executed_nodes() -> None:
    tiny = analyzed("Seq Scan", 50, rows=1, **{"Relation Name": "t"})
    never = analyzed("Seq Scan", 0, loops=0, rows=100_000, **{"Relation Name": "t"})
    big = analyzed("Seq Scan", 100_000, rows=100, **{"Relation Name": "t"})
    assert analyze_plan(raw_plan(tiny)) == []
    assert analyze_plan(raw_plan(never)) == []
    finding = analyze_plan(raw_plan(big))[0]
    assert finding.rule == "MISESTIMATE" and finding.severity is Severity.CRITICAL  # 1000x
    assert "ANALYZE t" in finding.recommendation  # single table, no column pair


def test_overestimate_below_a_limit_is_expected_but_not_elsewhere() -> None:
    over = analyzed("Seq Scan", 10, rows=50_000, **{"Relation Name": "t"})
    assert analyze_plan(raw_plan(raw_node("Limit", Plans=[over]))) == []
    assert [f.rule for f in analyze_plan(raw_plan(over))] == ["MISESTIMATE"]


def test_hash_spill_and_heap_fetches_and_cold_cache() -> None:
    spill = analyzed("Hash", 1, **{"Hash Batches": 8, "Peak Memory Usage": 4096})
    fetches = analyzed("Index Only Scan", 5_000, **{"Relation Name": "t", "Heap Fetches": 4_800})
    root = analyzed("Hash Join", 1, **{"Shared Read Blocks": 5_000, "Shared Hit Blocks": 10}, Plans=[spill, fetches])
    got = {f.rule: f for f in analyze_plan(raw_plan(root))}
    assert set(got) == {"HASH_SPILL", "INDEX_ONLY_HEAP_FETCHES", "LOW_CACHE_HIT"}
    assert got["HASH_SPILL"].details["batches"] == 8
    assert got["LOW_CACHE_HIT"].severity is Severity.INFO


def test_findings_are_sorted_most_severe_first() -> None:
    plan = fixture_plan("sort_spill")
    order = [f.severity for f in analyze_plan(plan)]
    assert order == sorted(order, key=lambda s: {"critical": 0, "warning": 1, "info": 2}[s.value])


def test_thresholds_are_configurable() -> None:
    node = analyzed(
        "Seq Scan", 1, **{"Relation Name": "t", "Alias": "t", "Filter": "(t.a = 1)", "Rows Removed by Filter": 2_000}
    )
    plan = raw_plan(node)
    assert analyze_plan(plan) == []
    assert analyze_plan(plan, RuleConfig(seq_scan_min_rows=1_000))[0].rule == "SEQ_SCAN_FILTER"
