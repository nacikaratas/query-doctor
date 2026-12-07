from __future__ import annotations

import pytest

from query_doctor.domain.plan import PlanParseError, parse_explain
from tests.helpers import analyzed, fixture_plan, raw_node, raw_plan


def test_parses_a_real_plan_tree() -> None:
    plan = fixture_plan("composite_filter")
    assert plan.analyzed and plan.execution_time and plan.planning_time is not None
    assert [n.node_type for n in plan.nodes()] == ["Aggregate", "Seq Scan"]
    scan = plan.nodes()[1]
    assert scan.relation == "orders" and scan.alias == "orders" and scan.schema == "public"
    assert scan.filter and "status" in scan.filter
    assert scan.rows_removed_by_filter > 0
    assert scan.shared_hit + scan.shared_read > 0


def test_node_ids_follow_depth_first_order_and_lookup_works() -> None:
    plan = fixture_plan("hash_join")
    assert [n.node_id for n in plan.nodes()] == list(range(len(plan.nodes())))
    assert plan.by_id(2) is plan.nodes()[2]
    assert plan.by_id(99) is None


def test_exclusive_time_is_total_minus_children() -> None:
    root = analyzed("Nested Loop", 10, time=100.0)
    root["Plans"] = [analyzed("Seq Scan", 5, time=30.0), analyzed("Seq Scan", 5, loops=2, time=20.0)]
    plan = raw_plan(root)
    parent, a, b = plan.nodes()
    assert b.total_time == 40.0  # per-loop time x loops
    assert parent.exclusive_time == pytest.approx(30.0)
    assert a.exclusive_time == 30.0


def test_loops_multiply_row_counts() -> None:
    node = raw_plan(analyzed("Index Scan", 3, loops=500, **{"Rows Removed by Filter": 7})).root
    assert node.rows_total == 1500
    assert node.rows_scanned == 5000


def test_estimate_ratio_and_direction() -> None:
    under = raw_plan(analyzed("Seq Scan", 1000, rows=10)).root
    over = raw_plan(analyzed("Seq Scan", 10, rows=1000)).root
    assert (under.estimate_ratio, under.estimate_error) == (100.0, "under")
    assert (over.estimate_ratio, over.estimate_error) == (100.0, "over")
    never_run = raw_plan(analyzed("Seq Scan", 0, loops=0)).root
    assert never_run.estimate_ratio is None


def test_plain_explain_has_no_actuals() -> None:
    plan = raw_plan({"Node Type": "Seq Scan", "Total Cost": 5.0, "Plan Rows": 3, "Plan Width": 4}, analyzed=False)
    assert not plan.analyzed and plan.root.exclusive_time is None and plan.root.rows_total is None
    assert plan.total_cost == 5.0


def test_hypothetical_index_is_recognised_by_name() -> None:
    plan = raw_plan(raw_node("Index Scan", **{"Index Name": "<13543>btree_orders_customer_id"}), analyzed=False)
    assert plan.uses_hypothetical_index()
    assert not raw_plan(
        raw_node("Index Scan", **{"Index Name": "orders_pkey"}), analyzed=False
    ).uses_hypothetical_index()


def test_under_limit_detects_ancestors() -> None:
    root = raw_node("Limit", Plans=[raw_node("Sort", Plans=[raw_node("Seq Scan")])])
    plan = raw_plan(root, analyzed=False)
    assert [plan.under_limit(i) for i in range(3)] == [False, True, True]


@pytest.mark.parametrize("bad", [None, [], {}, [{"no": "plan"}], "text"])
def test_rejects_documents_that_are_not_explain_json(bad: object) -> None:
    with pytest.raises(PlanParseError):
        parse_explain(bad)
