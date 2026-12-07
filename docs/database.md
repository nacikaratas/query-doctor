# Database design: the demo shop

query-doctor analyses *your* database; this is the one it ships with so the tool has something to find.
PostgreSQL 16 with `pg_stat_statements` (preloaded) and `hypopg` (`db/Dockerfile`), created by
`python -m query_doctor seed`.

## ER diagram

```mermaid
erDiagram
    customers ||--o{ orders : places
    orders ||--o{ order_items : contains
    products ||--o{ order_items : "sold as"
    customers {
        int id PK
        text email "NOT indexed (on purpose)"
        text country
        text city "functionally determines state"
        text state
        timestamptz created_at
    }
    orders {
        int id PK
        int customer_id FK "NOT indexed (on purpose)"
        text status "80% delivered, 3% pending"
        numeric total
        timestamptz created_at "NOT indexed (on purpose)"
    }
    order_items {
        int id PK
        int order_id FK "NOT indexed (on purpose)"
        int product_id FK
        int qty
        numeric price
    }
    products {
        int id PK
        text sku
        text category
        numeric price
    }
```

PostgreSQL does not index foreign-key columns automatically: `orders.customer_id` and
`order_items.order_id` are the classic missing indexes. Sizes at `--scale 0.5` (compose default):
100k customers, 500k orders, 1.5M order items.

## The workload and what the tool says about it

| Query (as pg_stat_statements stores it) | Diagnosis | Advice that is verified |
|---|---|---|
| `... FROM orders WHERE customer_id = $1` | Seq Scan, 99.999% discarded | `CREATE INDEX ON orders (customer_id)`: 24 ms to 0.14 ms |
| `... FROM order_items WHERE order_id = $1` | Seq Scan over 1.5M rows | `CREATE INDEX ON order_items (order_id)`: 64 ms to 0.27 ms |
| `... FROM customers WHERE email = $1` | Seq Scan | `CREATE INDEX ON customers (email)`: 9 ms to 0.06 ms |
| `... WHERE status = $1 AND created_at >= $2` | equality + range | `CREATE INDEX ON orders (status, created_at)`: 28 ms to 3.3 ms |
| `... ORDER BY created_at DESC LIMIT $1` | sorts 500k rows for 20 | `CREATE INDEX ON orders (created_at DESC)`: 116 ms to 0.17 ms |
| `... ORDER BY total OFFSET $1 LIMIT $2` | external merge sort on disk | `work_mem` hint, or an index in sort order |
| `... WHERE city = $1 AND state = $2` | estimate off x20 (columns are dependent) | `CREATE STATISTICS (dependencies) ON city, state FROM customers` |
| `... WHERE id = $1` | primary-key lookup | nothing to say (and it says so) |
| `SELECT p.category, sum(...) ... GROUP BY` | heavy but legitimate full scan | no finding: not every slow query is an index problem |

## Example: before and after (real output, `docs/explain-queries.txt` has more)

```
-- EXPLAIN (ANALYZE, BUFFERS) SELECT id, total, status, created_at FROM orders WHERE customer_id = 4242
Seq Scan on orders  (cost=0.00..10341.00 rows=5 width=27) (actual time=3.659..22.496 rows=5 loops=1)
  Filter: (customer_id = 4242)
  Rows Removed by Filter: 499995
  Buffers: shared hit=4091
Execution Time: 22.541 ms

-- after CREATE INDEX ON orders (customer_id); ANALYZE orders
Bitmap Heap Scan on orders  (cost=4.46..24.00 rows=5 width=27) (actual time=0.045..0.080 rows=5 loops=1)
  Recheck Cond: (customer_id = 4242)
  ->  Bitmap Index Scan on tmp_idx  (cost=0.00..4.46 rows=5 width=0) (actual time=0.032..0.032 rows=5 loops=1)
Execution Time: 0.157 ms
```

hypopg's answer for the same query, without creating anything: cost 10,341 to 23.6 (99.8% cheaper), the
plan would use the index, ~11 MB.

## Notes
* The statistics view hides tool traffic: only `toplevel` statements are listed and `EXPLAIN`, `SET`,
  `hypopg_*` and catalog queries are filtered out, so analysing a query does not inflate the workload.
* `pg_stat_statements` normalises constants to `$n`, which is why such statements get a generic plan.
* The integration suite runs the same schema at scale 0.1 (20k customers, 100k orders).
