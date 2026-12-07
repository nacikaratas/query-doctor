# ADR 0001: Recommend indexes with rules, verify them with hypopg

**Status:** accepted

## Context
"Add an index" is the most common PostgreSQL advice and the most often wrong: the planner may ignore the
index, the gain may be small, or the index may cost more on writes than it saves on reads. We want advice
that is cheap to produce, explainable, and checked before anyone runs `CREATE INDEX` on a production
table (which takes time, disk and locks).

## Options
1. Only heuristics: "Seq Scan with a filter, so index the filter columns".
2. Create the index on a copy of the database and re-run the query.
3. Heuristics to *propose*, **hypopg** to *test*: a hypothetical index lives only in the session's
   memory, the planner considers it, `EXPLAIN` shows whether it would be used and at what cost.

## Decision
Option 3. The rule engine finds the node (Seq Scan discarding 99% of the rows it reads, nested-loop inner
side repeated thousands of times, ORDER BY ... LIMIT over a whole table) and the advisor derives a
candidate from the node's own filter: equality columns first, then one range column (anything after a
range column cannot narrow the scan), at most three columns; for ORDER BY ... LIMIT the sort keys with
their direction. `try_index` then runs `hypopg_create_index`, plans the query before and after, reports
cost, whether the plan used the index (`<oid>btree_...` in the plan), and the estimated index size.

## Evidence
`python -m query_doctor demo-validate` creates the *real* index for each demo query, re-plans, re-runs,
and drops it (`docs/advice-validation.txt`, 500k orders, 1.5M order items):

| query | cost before | hypopg | real index | planner ratio | time before | time after |
|---|---:|---:|---:|---:|---:|---:|
| orders by customer | 10,341 | 23.6 | 24.0 | 1.0x | 23.9 ms | 0.14 ms |
| items of one order | 28,305 | 16.1 | 16.5 | 1.0x | 64.1 ms | 0.27 ms |
| customer by email | 2,281 | 8.1 | 8.4 | 1.0x | 9.1 ms | 0.06 ms |
| pending recent | 11,597 | 2,763.8 | 2,834.7 | 1.0x | 27.8 ms | 3.3 ms |
| latest orders (top-N) | 22,396 | 1.3 | 1.6 | 1.2x | 116.4 ms | 0.17 ms |

The integration suite asserts the same on a smaller dataset (ratio < 3 and the finding disappears once
the real index exists).

## Consequences
* (+) A recommendation comes with a measured before/after cost and a "would not be used" verdict, so the
  tool can say no.
* (+) No data is copied and nothing is created; `hypopg_reset()` is called at the end of every trial.
* (-) hypopg predicts *cost*, not time or write overhead. The verdict text says "estimated"; the write cost
  of an extra index is not modelled.
* (-) Needs the extension (`CREATE EXTENSION hypopg`), absent on some managed services. Without it the rule
  engine still works; only `try-index` is unavailable.
* (-) The advisor reads the plan's filter text (parsed with sqlglot). Expressions on the column
  (`lower(email) = ...`), OR, and operators it does not understand produce *no* candidate rather than a
  wrong one.
