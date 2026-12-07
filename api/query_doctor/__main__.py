from __future__ import annotations

import argparse
import sys

import psycopg
from rich.console import Console

from . import demo
from .application.ports import DatabaseError
from .composition import build_doctor
from .config import Settings
from .domain.sqlguard import UnsafeSqlError
from .interface.render import render_queries, render_report, render_trial


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="query-doctor", description=__doc__)
    parser.add_argument("--dsn", help="PostgreSQL connection string (default: $DATABASE_URL)")
    sub = parser.add_subparsers(dest="command", required=True)

    q = sub.add_parser("queries", help="slowest statements from pg_stat_statements")
    q.add_argument("--limit", type=int, default=10)
    q.add_argument("--order", choices=["total_time", "mean_time", "calls", "rows"], default="total_time")

    a = sub.add_parser("analyze", help="plan, rules and index candidates for one query")
    a.add_argument("sql")
    a.add_argument("--estimate", action="store_true", help="EXPLAIN without executing")
    a.add_argument("--explain", action="store_true", help="add a plain-English explanation")

    t = sub.add_parser("try-index", help="test an index with hypopg; nothing is created")
    t.add_argument("sql")
    t.add_argument("ddl", help='e.g. "CREATE INDEX ON orders (customer_id)"')

    s = sub.add_parser("seed", help="create the demo shop schema and data")
    s.add_argument("--scale", type=float, default=1.0)
    w = sub.add_parser("workload", help="run the demo queries so pg_stat_statements has data")
    w.add_argument("--scale", type=float, default=1.0)

    sub.add_parser("demo-validate", help="DEMO ONLY: create real indexes to check the advice, then drop them")

    sv = sub.add_parser("serve", help="start the HTTP API")
    sv.add_argument("--host", default="0.0.0.0")
    sv.add_argument("--port", type=int, default=8000)

    args = parser.parse_args(argv)
    settings = Settings(**({"database_url": args.dsn} if args.dsn else {}))
    console = Console()

    try:
        if args.command == "serve":
            import uvicorn

            uvicorn.run(
                "query_doctor.interface.web:app_factory",
                factory=True,
                host=args.host,
                port=args.port,
            )
        elif args.command in ("seed", "workload"):
            with psycopg.connect(settings.database_url) as conn:
                if args.command == "seed":
                    demo.seed(conn, args.scale)
                else:
                    demo.workload(conn, args.scale)
        else:
            doctor = build_doctor(settings)
            if args.command == "demo-validate":
                from .validate import format_table, validate_advice

                print(format_table(validate_advice(doctor, settings.database_url)))
            elif args.command == "queries":
                render_queries(doctor.slow_queries(args.limit, args.order), console)
            elif args.command == "analyze":
                render_report(
                    doctor.analyze(args.sql, analyze=not args.estimate, explain=args.explain),
                    console,
                )
            else:
                render_trial(doctor.try_index(args.sql, args.ddl), console)
    except (UnsafeSqlError, DatabaseError) as error:
        console.print(f"[red]error:[/red] {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
