from __future__ import annotations

from rich.console import Console
from rich.table import Table
from rich.tree import Tree

from ..application.ports import QueryStat
from ..application.service import IndexTrial, Report
from ..domain.plan import PlanNode

_SEVERITY_STYLE = {"critical": "bold red", "warning": "yellow", "info": "cyan"}


def _node_text(node: PlanNode, total: float | None, dominant: int | None) -> str:
    head = f"[bold]{node.label}[/bold]"
    if node.index_name:
        head += f" using {node.index_name}"
    bits = [f"cost {node.total_cost:,.0f}", f"rows {node.plan_rows:,.0f}"]
    if node.analyzed:
        share = 100 * (node.exclusive_time or 0) / total if total else 0
        colour = "red" if share >= 50 else "yellow" if share >= 20 else "green"
        bits = [
            f"[{colour}]{node.exclusive_time or 0:,.1f} ms self ({share:.0f}%)[/{colour}]",
            f"rows {node.plan_rows:,.0f} -> {node.rows_total or 0:,.0f}",
        ]
        if node.estimate_ratio and node.estimate_ratio >= 10:
            bits.append(f"[red]estimate off x{node.estimate_ratio:,.0f}[/red]")
    marker = " [bold red]<- slowest[/bold red]" if node.node_id == dominant else ""
    return f"{head}  [dim]{' | '.join(bits)}[/dim]{marker}"


def render_report(report: Report, console: Console) -> None:
    plan = report.plan
    total = plan.root.total_time if plan.analyzed else None
    title = {
        "analyze": f"EXPLAIN ANALYZE: {plan.execution_time:.1f} ms" if plan.execution_time else "EXPLAIN ANALYZE",
        "estimate": f"EXPLAIN (estimate only): cost {plan.total_cost:,.0f}",
        "generic": f"Generic plan: cost {plan.total_cost:,.0f}",
    }[report.mode]
    console.print(f"[bold]{title}[/bold]")
    tree = Tree(_node_text(plan.root, total, report.dominant_node_id))

    def add(parent: Tree, node: PlanNode) -> None:
        for child in node.children:
            add(parent.add(_node_text(child, total, report.dominant_node_id)), child)

    add(tree, plan.root)
    console.print(tree)
    for note in report.notes:
        console.print(f"[dim]note: {note}[/dim]")
    console.print()
    if not report.findings:
        console.print("[green]No findings.[/green]")
    for f in report.findings:
        style = _SEVERITY_STYLE[f.severity.value]
        console.print(f"[{style}]{f.severity.value.upper()}[/{style}] {f.rule} (node {f.node_id}): {f.title}")
        console.print(f"   {f.message}")
        console.print(f"   [green]->[/green] {f.recommendation}")
    if report.candidates:
        console.print("\n[bold]Index candidates (try them with `try-index`):[/bold]")
        for c in report.candidates:
            console.print(f"   {c.ddl}")
    if report.explanation:
        console.print(f"\n[bold]Explanation[/bold] [dim]({report.explanation.source})[/dim]\n{report.explanation.text}")


def render_queries(stats: list[QueryStat], console: Console) -> None:
    table = Table(title="Slowest statements (pg_stat_statements)")
    for column, justify in [
        ("queryid", "left"),
        ("calls", "right"),
        ("total ms", "right"),
        ("mean ms", "right"),
        ("max ms", "right"),
        ("cache hit", "right"),
        ("query", "left"),
    ]:
        table.add_column(column, justify=justify)  # type: ignore[arg-type]
    for s in stats:
        hit = "-" if s.cache_hit_ratio is None else f"{s.cache_hit_ratio:.1%}"
        table.add_row(
            s.queryid,
            f"{s.calls:,}",
            f"{s.total_time_ms:,.1f}",
            f"{s.mean_time_ms:,.2f}",
            f"{s.max_time_ms:,.1f}",
            hit,
            " ".join(s.query.split())[:90],
        )
    console.print(table)


def render_trial(trial: IndexTrial, console: Console) -> None:
    console.print(f"[bold]{trial.ddl}[/bold]  (hypothetical, ~{trial.size_bytes / 1024 / 1024:,.1f} MB)")
    console.print(f"  cost before  {trial.cost_before:>14,.2f}")
    console.print(f"  cost after   {trial.cost_after:>14,.2f}   ({trial.improvement_pct:.1f}% cheaper)")
    console.print(f"  plan uses the index: {'yes' if trial.used else 'no'}")
    colour = "green" if trial.used and trial.improvement_pct >= 30 else "yellow"
    console.print(f"  [{colour}]{trial.verdict}[/{colour}]")
