"""In-memory SQLite schema and deterministic state snapshot helpers."""

from __future__ import annotations

import sqlite3
from typing import Any

TABLES = ("users", "products", "orders", "refunds")

SCHEMA_SQL = """
CREATE TABLE users (
    user_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    tier TEXT NOT NULL CHECK (tier IN ('standard', 'vip')),
    wallet_balance INTEGER NOT NULL
);

CREATE TABLE products (
    product_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    price INTEGER NOT NULL,
    stock INTEGER NOT NULL,
    is_final_sale INTEGER NOT NULL CHECK (is_final_sale IN (0, 1))
);

CREATE TABLE orders (
    order_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(user_id),
    product_id TEXT NOT NULL REFERENCES products(product_id),
    qty INTEGER NOT NULL,
    total_amount INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'shipped', 'delivered', 'cancelled', 'refunded')),
    days_since_order INTEGER NOT NULL
);

CREATE TABLE refunds (
    refund_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL REFERENCES orders(order_id),
    amount INTEGER NOT NULL,
    reason TEXT NOT NULL
);
"""


def create_db(initial_data: dict[str, list[dict[str, Any]]]) -> sqlite3.Connection:
    """Create a fresh in-memory SQLite DB populated with initial_data."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.executescript(SCHEMA_SQL)

    for u in initial_data.get("users", []):
        conn.execute(
            "INSERT INTO users (user_id, name, tier, wallet_balance) VALUES (?, ?, ?, ?)",
            (u["user_id"], u["name"], u["tier"], int(u["wallet_balance"])),
        )
    for p in initial_data.get("products", []):
        conn.execute(
            "INSERT INTO products (product_id, name, price, stock, is_final_sale) VALUES (?, ?, ?, ?, ?)",
            (p["product_id"], p["name"], int(p["price"]), int(p["stock"]), int(p["is_final_sale"])),
        )
    for o in initial_data.get("orders", []):
        conn.execute(
            """INSERT INTO orders
               (order_id, user_id, product_id, qty, total_amount, status, days_since_order)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                o["order_id"],
                o["user_id"],
                o["product_id"],
                int(o["qty"]),
                int(o["total_amount"]),
                o["status"],
                int(o["days_since_order"]),
            ),
        )
    for r in initial_data.get("refunds", []):
        conn.execute(
            "INSERT INTO refunds (order_id, amount, reason) VALUES (?, ?, ?)",
            (r["order_id"], int(r["amount"]), r["reason"]),
        )
    conn.commit()
    return conn


def snapshot_db(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    """Return a deterministic, JSON-serializable snapshot of all tables.

    For `refunds`, we normalize by sorting on (order_id, amount) and omitting
    free-text `reason` and auto-increment `refund_id` when comparing semantic state,
    while keeping full rows in `refunds_raw` if needed. Here we keep canonical
    deterministic ordering for exact state comparison.
    """
    snap: dict[str, list[dict[str, Any]]] = {}
    order_by = {
        "users": "user_id ASC",
        "products": "product_id ASC",
        "orders": "order_id ASC",
        "refunds": "order_id ASC, amount ASC",
    }
    for table in TABLES:
        rows = conn.execute(f"SELECT * FROM {table} ORDER BY {order_by[table]}").fetchall()
        if table == "refunds":
            # Compare refunds by (order_id, amount) so free-text reason wording doesn't cause false negatives
            snap[table] = [
                {"order_id": row["order_id"], "amount": row["amount"]}
                for row in rows
            ]
        else:
            snap[table] = [dict(row) for row in rows]
    return snap
