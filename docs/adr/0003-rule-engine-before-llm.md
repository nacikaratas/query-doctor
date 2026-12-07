# ADR 0003: A deterministic rule engine finds problems; the LLM only explains them

**Status:** accepted

## Context
An LLM can read a plan and say something fluent. It can also invent a table, misread a node, or
recommend an index the planner will never use. Plan analysis has to be repeatable, testable and checkable
against reality.

## Decision
* `domain/rules.py` implements seven rules over the parsed plan tree. Each returns a `Finding` with
  severity, node id, a message with real numbers, and a recommendation (often DDL):

  | Rule | Fires when | Advice |
  |---|---|---|
  | `SEQ_SCAN_FILTER` | scan reads >= 10k rows and discards >= 90% (cost >= 1000 when not executed) | index on the filter's equality columns, then one range column |
  | `MISESTIMATE` | actual vs estimated rows differ >= 10x and >= 100 rows (ignored below a `Limit`, which stops early) | `CREATE STATISTICS (dependencies) ...` for multi-column filters, else `ANALYZE` |
  | `SORT_SPILL` | `Sort Method: external merge` | `work_mem` hint sized from the spill |
  | `HASH_SPILL` | hash batches > 1 | `work_mem` hint |
  | `INDEX_ONLY_HEAP_FETCHES` | heap fetches >= 50% of rows | `VACUUM` |
  | `SORT_FOR_LIMIT` | whole table sorted to keep a few rows | index in sort order |
  | `LOW_CACHE_HIT` | root read mostly from disk | re-run warm |

  Thresholds are a frozen `RuleConfig`, tested at their boundaries.
* The explanation is a separate port (`Explainer`). `TemplateExplainer` (default) writes it from the
  findings and needs no key; `LLMExplainer` sends a compact plan summary plus the findings to any
  OpenAI-compatible endpoint (Gemini, Groq, Ollama) and falls back to the template on timeout, HTTP error
  or an empty answer. Tests use `httpx.MockTransport`; no key is needed anywhere.
* Plans in the test suite are **real** `EXPLAIN (ANALYZE, BUFFERS, VERBOSE, FORMAT JSON)` output captured
  from PostgreSQL 16, plus hand-built plans for cases that are hard to provoke (nested loop with a
  repeated inner scan, hash spill).

## Two things the real plans taught
1. `Sort` under `Limit` reports 200,000 planned rows and 20 actual ones. That is a top-N heapsort, not a
   bad estimate; the first version of `MISESTIMATE` flagged it. Over-estimates below a `Limit` are now
   ignored.
2. `CREATE STATISTICS ON a, b` (all kinds) did **not** fix a correlated-column misestimate on 20k rows: the
   MCV list (100 entries) is consulted first and the dependency never applies when there are more distinct
   pairs than that. `CREATE STATISTICS (dependencies) ON a, b` brought the estimate from 5 to 100 rows
   (exactly the actual count). The advice and an integration test now use `(dependencies)`.

## Consequences
* (+) Every finding is reproducible, unit-testable and explainable without a model; the LLM is optional
  decoration and cannot make a wrong recommendation.
* (-) Rules cover the common causes, not all of them: no rule for parallelism, partition pruning, JIT or
  lock waits. Parallel plans are parsed but per-worker timings are not modelled; the demo database sets
  `max_parallel_workers_per_gather = 0` so plans stay readable.
