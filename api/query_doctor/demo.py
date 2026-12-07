"""Demo dataset and workload: a small shop whose queries are slow for instructive reasons.

Deliberately missing: indexes on orders(customer_id), orders(status, created_at), orders(created_at),
customers(email), order_items(order_id); no extended statistics on customers(city, state).
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable

import psycopg

SCHEMA = """
DROP TABLE IF EXISTS order_items, orders, products, customers CASCADE;

CREATE TABLE customers (
  id         integer PRIMARY KEY,
  email      text NOT NULL,
  country    text NOT NULL,
  city       text NOT NULL,
  state      text NOT NULL,
  created_at timestamptz NOT NULL
);
CREATE TABLE products (
  id       integer PRIMARY KEY,
  sku      text NOT NULL,
  category text NOT NULL,
  price    numeric(10,2) NOT NULL
);
CREATE TABLE orders (
  id          integer PRIMARY KEY,
  customer_id integer NOT NULL REFERENCES customers(id),
  status      text NOT NULL,
  total       numeric(12,2) NOT NULL,
  created_at  timestamptz NOT NULL
);
CREATE TABLE order_items (
  id         integer PRIMARY KEY,
  order_id   integer NOT NULL REFERENCES orders(id),
  product_id integer NOT NULL REFERENCES products(id),
  qty        integer NOT NULL,
  price      numeric(10,2) NOT NULL
);
"""

# Row counts at scale 1.0. Orders: 1,000,000.
BASE = {"customers": 200_000, "products": 5_000, "orders": 1_000_000, "order_items": 3_000_000}


def seed(conn: psycopg.Connection, scale: float = 1.0, log: Callable[[str], None] = print) -> dict[str, int]:
    """Create and fill the demo schema. Deterministic: no random() in the data."""
    n = {k: max(int(v * scale), 100) for k, v in BASE.items()}
    conn.execute(SCHEMA)
    log(f"customers: {n['customers']:,}")
    # city -> state is a functional dependency (state = city % 20): the planner does not know.
    conn.execute(
        f"""INSERT INTO customers
           SELECT g, 'user' || g || '@example.com',
                  (ARRAY['TR','DE','US','GB','FR','NL','ES','IT','PL','SE'])[1 + g % 10],
                  'City_' || (g % 200), 'State_' || ((g % 200) % 20),
                  timestamptz '2023-01-01' + (g % 1000) * interval '1 day'
             FROM generate_series(1::bigint, {n["customers"]}) g""",
    )
    conn.execute(
        f"""INSERT INTO products SELECT g, 'SKU-' || g,
                  (ARRAY['bikes','parts','apparel','tools','nutrition'])[1 + g % 5], 5 + (g % 900)
             FROM generate_series(1::bigint, {n["products"]}) g""",
    )
    log(f"orders: {n['orders']:,}")
    conn.execute(
        f"""INSERT INTO orders
           SELECT g, 1 + (g * 7919) % {n["customers"]},
                  CASE WHEN g % 100 < 80 THEN 'delivered' WHEN g % 100 < 92 THEN 'shipped'
                       WHEN g % 100 < 97 THEN 'cancelled' ELSE 'pending' END,
                  10 + (g * 37) % 49000 / 100.0,
                  timestamptz '2025-01-01' + (g * 6361 % 700) * interval '1 day'
                        + (g % 86400) * interval '1 second'
             FROM generate_series(1::bigint, {n["orders"]}) g""",
    )
    log(f"order_items: {n['order_items']:,}")
    conn.execute(
        f"""INSERT INTO order_items
           SELECT g, 1 + (g * 13) % {n["orders"]}, 1 + (g * 31) % {n["products"]}, 1 + g % 5, 5 + (g % 900)
             FROM generate_series(1::bigint, {n["order_items"]}) g""",
    )
    conn.commit()
    conn.autocommit = True
    conn.execute("VACUUM ANALYZE")
    return n


def _queries(rng: random.Random, n: dict[str, int]) -> list[tuple[str, int, Callable[[], str]]]:
    """(name, repetitions, sql factory). Constants vary, so pg_stat_statements folds them to $1."""
    return [
        (
            "orders_by_customer",
            60,
            lambda: (
                f"SELECT id, total, status, created_at FROM orders WHERE customer_id = {rng.randint(1, n['customers'])}"
            ),
        ),
        (
            "items_by_order",
            40,
            lambda: f"SELECT product_id, qty, price FROM order_items WHERE order_id = {rng.randint(1, n['orders'])}",
        ),
        (
            "customer_by_email",
            120,
            lambda: (
                f"SELECT id, country, city FROM customers WHERE email = 'user{rng.randint(1, n['customers'])}@example.com'"
            ),
        ),
        (
            "pending_recent",
            20,
            lambda: (
                "SELECT count(*), sum(total) FROM orders WHERE status = 'pending' AND created_at >= timestamptz '2026-10-01'"
            ),
        ),
        (
            "latest_orders",
            15,
            lambda: "SELECT id, customer_id, total, created_at FROM orders ORDER BY created_at DESC LIMIT 20",
        ),
        (
            "median_total",
            3,
            lambda: "SELECT total FROM orders ORDER BY total OFFSET 500000 LIMIT 1",
        ),
        (
            "city_state",
            25,
            lambda: (
                f"SELECT count(*) FROM customers WHERE city = 'City_{(c := rng.randint(0, 199))}' AND state = 'State_{c % 20}'"
            ),
        ),
        (
            "revenue_by_category",
            2,
            lambda: (
                "SELECT p.category, sum(oi.qty * oi.price) FROM order_items oi JOIN products p ON p.id = oi.product_id GROUP BY p.category"
            ),
        ),
        (
            "order_by_pk",
            400,
            lambda: f"SELECT * FROM orders WHERE id = {rng.randint(1, n['orders'])}",
        ),
    ]


def workload(
    conn: psycopg.Connection,
    scale: float = 1.0,
    seed_value: int = 7,
    log: Callable[[str], None] = print,
) -> int:
    """Run the demo queries so pg_stat_statements has something to rank. Returns statements run."""
    rng = random.Random(seed_value)
    n = {k: max(int(v * scale), 100) for k, v in BASE.items()}
    conn.autocommit = True
    conn.execute("SELECT pg_stat_statements_reset()")
    total = 0
    started = time.perf_counter()
    for name, reps, factory in _queries(rng, n):
        for _ in range(max(1, reps if scale >= 0.5 else min(reps, 10))):
            conn.execute(factory()).fetchall()
            total += 1
        log(f"  {name}: {reps} runs")
    log(f"{total} statements in {time.perf_counter() - started:.1f}s")
    return total
