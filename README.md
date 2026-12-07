# query-doctor

[![CI](https://github.com/nacikaratas/query-doctor/actions/workflows/ci.yml/badge.svg)](https://github.com/nacikaratas/query-doctor/actions/workflows/ci.yml)
![Python mypy strict](https://img.shields.io/badge/Python-mypy%20strict-3776ab)
![TypeScript strict](https://img.shields.io/badge/TypeScript-strict-3178c6)
![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16%20%2B%20hypopg-336791)
![License MIT](https://img.shields.io/badge/license-MIT-green)

**A PostgreSQL performance analyzer: it finds your slowest queries, draws the `EXPLAIN ANALYZE` plan as a tree
with time shares, applies a rule engine (missing index, bad estimates, spilling sorts), explains the result in
plain English, and tries the suggested index *virtually* with hypopg before you create it.**

Part of the *Ledgerline* series (day 7 of 15). The most database-centric project of the set: the tool *is*
the database knowledge. Python (FastAPI + CLI), PostgreSQL (`pg_stat_statements`, `hypopg`), Next.js console.

![Workload, plan and findings](docs/screenshots/01-workload-and-findings.png)

| Test an index without creating it | Does the advice hold? (hypopg vs a real index) |
|---|---|
| ![hypopg trial](docs/screenshots/02-hypopg-trial.png) | ![Validation](docs/screenshots/07-advice-validation.png) |

| Correlated columns: estimate off x20 | A sort that spills to disk |
|---|---|
| ![Misestimate](docs/screenshots/03-misestimate.png) | ![Sort spill](docs/screenshots/04-sort-spill.png) |

More: [the CLI](docs/screenshots/06-cli.png), [Swagger UI](docs/screenshots/05-swagger-ui.png).

## Features

- **Slowest queries**: ranked from `pg_stat_statements` by total time, mean time or calls, with cache-hit
  ratio. Tool traffic (`EXPLAIN`, `SET`, `hypopg_*`, catalog) is filtered out.
- **Plan as a tree**: every node shows its own time (children subtracted), its share of the total, rows
  planned vs actual, loops, rows thrown away by the filter, sort method and hash batches; the slowest node
  is highlighted. Works with `EXPLAIN ANALYZE`, estimate-only and **generic plans** for `$1`-style
  statements as stored by `pg_stat_statements`.
- **Rule engine** (seven rules, thresholds configurable, each tested on real plans):
  missing index, row-estimate errors (with `CREATE STATISTICS (dependencies)` advice), sort and hash
  spills (`work_mem` hint), index-only scans with heap fetches, `ORDER BY ... LIMIT` over a whole table,
  cold cache ([ADR 0003](docs/adr/0003-rule-engine-before-llm.md)).
- **Index advisor + hypopg**: the candidate is derived from the plan's own filter (equality columns, then
  one range column; sort keys with direction); `try-index` plans the query with the hypothetical index and
  reports cost before/after, whether the plan would use it and its size
  ([ADR 0001](docs/adr/0001-hypopg-for-index-advice.md)).
- **Plain-English explanation**: deterministic template by default (no key); optional LLM through any
  OpenAI-compatible endpoint (**Gemini, Groq, Ollama**), with automatic fallback to the template.
- **Safe by construction**: SQL AST guard, read-only transaction, statement timeout, always rolled back
  ([ADR 0002](docs/adr/0002-explain-analyze-safely.md)).
- **Three interfaces**: Next.js console, REST API (OpenAPI), CLI with rich tree output.

## Architecture

```mermaid
flowchart LR
    UI[Next.js console] -->|REST| API
    CLI[CLI: queries / analyze / try-index] --> SVC
    subgraph Python
      API[FastAPI] --> SVC[QueryDoctor<br/>use cases]
      SVC --> GUARD[sqlguard<br/>AST allow-list]
      SVC --> RULES[rule engine<br/>+ index advisor]
      SVC -->|port| DB[(Database)]
      SVC -->|port| EXP[Explainer]
    end
    DB --> PG[(PostgreSQL 16<br/>pg_stat_statements<br/>hypopg)]
    EXP --> T[TemplateExplainer]
    EXP --> L[LLMExplainer<br/>OpenAI-compatible]
    L -.->|fallback on error| T
```

Layers: `domain` (plan model, rules, advisor, SQL guard; no I/O) -> `application` (use cases, ports, prompt)
-> `infrastructure` (psycopg adapter, explainers) -> `interface` (FastAPI, CLI renderer).

## Tech stack

Python 3.11, FastAPI, psycopg 3, sqlglot, httpx, pydantic-settings, rich - PostgreSQL 16 with
`pg_stat_statements` and `hypopg` - Next.js 15 - Docker Compose, GitHub Actions - pytest, Testcontainers,
Playwright.

## Quick start

```bash
docker compose up -d --build                      # PostgreSQL (+hypopg), API, console
docker compose --profile seed run --rm --build seed   # demo shop (500k orders) + workload, ~1 minute
```

Console <http://localhost:3001> - API docs <http://localhost:8000/docs>.

Point it at *your* database instead: set `DATABASE_URL` for the `api` service. It needs
`CREATE EXTENSION pg_stat_statements` (and `shared_preload_libraries = 'pg_stat_statements'`), `hypopg` for
`try-index`, and a role with `pg_monitor` + `SELECT`. Nothing is ever written (read-only transaction).

LLM explanations (optional): `LLM_PROVIDER=openai LLM_API_KEY=... LLM_BASE_URL=... LLM_MODEL=...`
(Gemini `https://generativelanguage.googleapis.com/v1beta/openai`, Groq `https://api.groq.com/openai/v1`,
Ollama `http://localhost:11434/v1`). Without it the template explanation is used.

### CLI

```bash
cd api && pip install -r requirements.txt
export DATABASE_URL=postgresql://postgres:postgres@localhost:5432/shop
python -m query_doctor queries --limit 5
python -m query_doctor analyze "SELECT id FROM orders WHERE customer_id = 4242" --explain
python -m query_doctor try-index "SELECT id FROM orders WHERE customer_id = 4242" "CREATE INDEX ON orders (customer_id)"
```

## API examples

```bash
curl 'localhost:8000/api/queries?limit=3&order=mean_time'
curl -X POST localhost:8000/api/analyze -H 'content-type: application/json' \
  -d '{"sql":"SELECT id, total FROM orders WHERE customer_id = 4242","explain":true}'
# {"mode":"analyze","plan":{...tree...},"findings":[{"rule":"SEQ_SCAN_FILTER","severity":"critical",
#   "message":"Seq Scan on orders read 500,000 rows and kept 5 (100.00% thrown away by the filter)."}],
#  "candidates":[{"ddl":"CREATE INDEX ON public.orders (customer_id)"}],"explanation":{"source":"template",...}}
curl -X POST localhost:8000/api/try-index -H 'content-type: application/json' \
  -d '{"sql":"SELECT id, total FROM orders WHERE customer_id = 4242","ddl":"CREATE INDEX ON orders (customer_id)"}'
# {"cost_before":10341.0,"cost_after":23.6,"improvement_pct":99.8,"used":true,"verdict":"Worth creating: ..."}
curl -X POST localhost:8000/api/analyze -H 'content-type: application/json' -d '{"sql":"DELETE FROM orders"}'
# 400 {"error":{"code":"UNSAFE_SQL","message":"only SELECT statements can be analysed, got Delete"}}
```

Errors share one shape: `UNSAFE_SQL` 400, `INVALID_QUERY` 422, `ANALYSIS_TIMEOUT` 408, `NOT_FOUND` 404,
`DATABASE_ERROR` 503.

## Tests

113 tests, all real: **97 unit** (plan parser and rules on real plans captured from PostgreSQL, SQL guard with
21 rejection cases, advisor, prompt, explainers over a mock transport, API with a fake database) and **16
integration** on PostgreSQL 16 with hypopg started by Testcontainers from `db/Dockerfile`.

```bash
cd api && pip install -r requirements-dev.txt
pytest -q -m "not integration"      # no Docker needed
pytest -q -m integration            # builds db/Dockerfile, ~15 s
```

What the integration tests prove:

- The workload shows up in `pg_stat_statements` ranking; housekeeping does not.
- A hypopg prediction stays within 3x of the planner's cost with the **real** index, and the finding disappears
  once the real index exists. `demo-validate` shows 1.0x to 1.2x on all five demo queries
  ([evidence](docs/advice-validation.txt)).
- The `CREATE STATISTICS` advice **removes** the misestimate on re-analysis.
- Writes are refused twice over: by the guard, and (guard bypassed) by the read-only transaction; table row
  counts are unchanged. `pg_sleep(5)` under a 300 ms timeout is cancelled.
- Hypothetical indexes do not leak between calls; bad SQL returns `INVALID_QUERY`, not a stack trace.

## Project structure

```
db/                     PostgreSQL 16 image with hypopg + pg_stat_statements
api/query_doctor/
  domain/               plan model, rules, index advisor, SQL guard (no I/O)
  application/          QueryDoctor use cases, ports, LLM prompt
  infrastructure/       psycopg adapter, template + OpenAI-compatible explainers
  interface/            FastAPI app and schemas, rich CLI renderer
  demo.py validate.py   demo shop, workload, advice validation
api/tests/              unit + integration, real EXPLAIN fixtures
web/                    Next.js console and Playwright screenshot script
docs/                   ADRs, database design, EXPLAIN output, screenshots
```

## Engineering decisions

- [ADR 0001: recommend indexes with rules, verify them with hypopg](docs/adr/0001-hypopg-for-index-advice.md)
- [ADR 0002: EXPLAIN ANALYZE executes the query: three guards](docs/adr/0002-explain-analyze-safely.md)
- [ADR 0003: rule engine first, LLM only explains](docs/adr/0003-rule-engine-before-llm.md)
- [Database design, the demo workload and before/after plans](docs/database.md)

## Live demo (free tier)

Not hosted: the point is to run it against *your* database. To publish a demo: pick a free managed
PostgreSQL (Neon, Supabase, ...) and check that it offers `pg_stat_statements`; extension lists differ, and
without `hypopg` the console works but "Try with hypopg" is unavailable. Run
`python -m query_doctor seed --scale 0.2` against it, deploy `api/` on Render or Koyeb (`DATABASE_URL`,
`CORS_ORIGINS`) and `web/` on Vercel with `NEXT_PUBLIC_API_URL` set to the API URL. Accounts are yours to open.

## Roadmap

- Parallel-plan awareness (per-worker timings) and partition-pruning rules.
- Lock-wait and `auto_explain` log ingestion for slow statements that are only slow sometimes.
- Plan diff: the same query before and after a change, side by side.
- Index *removal* advice (unused indexes from `pg_stat_user_indexes`).
- Saved analyses with shareable links; Slack digest of the week's worst queries.

## License

MIT

## 🇹🇷 Türkçe Özet

**query-doctor**, PostgreSQL performans analizcisidir: `pg_stat_statements` ile en yavaş sorguları bulur,
`EXPLAIN ANALYZE` planını zaman paylarıyla ağaç olarak gösterir, kural motoruyla sorunları tespit eder
(eksik index, hatalı satır tahmini, diske taşan sıralama), düz Türkçe/İngilizce açıklama üretir ve önerdiği
index'i **hypopg** ile oluşturmadan *sanal olarak* dener.

- **Doğrulanmış tavsiye:** Önerilen 5 index'in hypopg tahmini, gerçek index'in maliyetinin 1,0–1,2 katı içinde
  çıktı; sorgular 8x ile 685x arası hızlandı (`docs/advice-validation.txt`).
- **Güvenlik:** `EXPLAIN ANALYZE` sorguyu gerçekten çalıştırır; bu yüzden SQL AST doğrulaması, read-only
  transaction, statement timeout ve her zaman rollback uygulanır.
- **LLM isteğe bağlı:** Varsayılan açıklama kural motorundan gelir; Gemini/Groq/Ollama (OpenAI uyumlu) ile
  zenginleştirilebilir, hata olursa otomatik şablona düşer.
- **Çalıştırma:** `docker compose up -d --build`, ardından `docker compose --profile seed run --rm --build seed`;
  konsol `http://localhost:3001`.
- **Testler:** 113 test (97 unit + 16 Testcontainers entegrasyon).
