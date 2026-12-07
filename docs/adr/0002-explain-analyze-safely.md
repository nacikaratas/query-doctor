# ADR 0002: EXPLAIN ANALYZE executes the query, so every analysis runs behind three guards

**Status:** accepted

## Context
`EXPLAIN ANALYZE` runs the statement. `EXPLAIN ANALYZE DELETE FROM orders` deletes the rows. A tool
that accepts SQL text from a web form and runs it on a database is one careless input away from an
incident, and the text may also have been produced by an LLM or copied from a log.

## Decision
Defence in depth, each layer sufficient on its own for the case it covers:

1. **AST guard** (`domain/sqlguard.py`, sqlglot). Exactly one statement; the root must be a query
   (`SELECT`, `WITH ... SELECT`, `UNION`); a write node (`INSERT`, `UPDATE`, `DELETE`, `MERGE`, `CREATE`,
   `DROP`, `ALTER`, `COPY`, `SET`, `SELECT INTO`, `FOR UPDATE`, transactions) anywhere in the tree,
   including inside a CTE, is rejected; a denylist of functions that read server files, reach other hosts
   or change session / server state (`pg_read_file`, `dblink`, `set_config`, `pg_terminate_backend`, ...).
   Parse failures are rejections, never "let the database decide".
2. **Read-only transaction**. Every connection runs `BEGIN READ ONLY`, so even a statement the guard
   missed fails with `cannot execute DELETE in a read-only transaction` (tested directly against the
   adapter, bypassing the guard, with `DELETE` and with `nextval()`).
3. **Statement timeout** (`SET LOCAL statement_timeout`, 15 s default). A runaway query is cancelled and
   reported as `ANALYSIS_TIMEOUT` (HTTP 408).
4. **Always roll back**, whatever happened.

Statements stored by `pg_stat_statements` contain `$1` placeholders and cannot be executed. They get a
*generic plan* (`EXPLAIN (GENERIC_PLAN)`, PostgreSQL 16), which is honest about cost and blind to values;
the response says so (`mode: "generic"`, with a note) and the UI invites the user to paste concrete values
for real timings.

For production the connection role should additionally be `pg_monitor` plus `SELECT` on the analysed
schemas only; the layers above are a seatbelt, not a replacement for least privilege.

## LLM boundary
The language model only ever receives text and returns text. It cannot call the database, and the
SQL it is shown is wrapped in `<sql>` tags with an instruction to treat it as data (prompt-injection
hygiene, see `application/prompt.py`). Findings and index advice come from the deterministic rule engine;
the model *explains* them. If the model call fails, the template explainer answers instead.

## Consequences
* (+) 21 rejection cases, two write attempts straight at the adapter and the timeout are tested; a hostile statement never reaches
  `EXECUTE`.
* (-) Legitimate read queries using a denied function, or an unusual construct sqlglot cannot parse, are
  refused; the message says why.
* (-) `EXPLAIN ANALYZE` of a heavy SELECT still costs what that SELECT costs (bounded by the timeout).
  The "Estimate only" mode plans without executing.
