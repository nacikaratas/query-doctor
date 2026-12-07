"""Renders the CLI output (rich) to an HTML file, used for the README screenshot.

Usage: DATABASE_URL=... python scripts/cli_card.py out.html   (run from the api/ directory)
"""

import io
import sys

from rich.console import Console

from query_doctor.composition import build_doctor
from query_doctor.config import Settings
from query_doctor.interface.render import render_queries, render_report, render_trial

PAGE = (
    '<html><body style="margin:0;background:#0d1117"><pre style="margin:0;padding:18px 22px;'
    'color:#e6edf3;font:13px/1.45 Consolas,monospace">{code}</pre></body></html>'
)

console = Console(record=True, force_terminal=True, width=118, file=io.StringIO())
doctor = build_doctor(Settings())
sql = "SELECT id, total, status, created_at FROM orders WHERE customer_id = 4242"
render_queries(doctor.slow_queries(5), console)
console.print()
render_report(doctor.analyze(sql, explain=True), console)
console.print()
render_trial(doctor.try_index(sql, "CREATE INDEX ON orders (customer_id)"), console)
with open(sys.argv[1], "w", encoding="utf-8") as out:
    out.write(console.export_html(inline_styles=True, code_format=PAGE))
