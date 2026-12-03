"""ShopOpsEnv: stateful tool-use environment backed by in-memory SQLite."""

from __future__ import annotations

import copy
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from shopops.db import create_db, snapshot_db

REASON_CODES = (
    "OK",
    "POLICY_UNAUTHORIZED",
    "POLICY_ALREADY_SHIPPED",
    "POLICY_NOT_DELIVERED",
    "POLICY_ALREADY_CLOSED",
    "POLICY_FINAL_SALE",
    "POLICY_WINDOW_EXPIRED",
    "OUT_OF_STOCK",
    "INSUFFICIENT_BALANCE",
    "PARTIAL_COMPLETED",
)

READ_TOOLS = {"get_user", "get_order", "get_product", "list_user_orders"}
WRITE_TOOLS = {"cancel_order", "issue_refund", "exchange_order"}

POLICY_TEXT = """You are a customer support agent for ShopOps. Follow these store policies STRICTLY:

1. ALWAYS inspect the relevant user, order, and product records using read tools BEFORE taking any write action or refusing a request. If the customer does not specify an order_id, use `list_user_orders` and `get_product` to identify the exact order(s).
2. OWNERSHIP & SCOPE:
   - NEVER modify orders that the customer did not ask to change.
   - ALWAYS verify that `order.user_id` matches the requesting customer's `user_id`. If the requested order belongs to a DIFFERENT user, refuse with reason_code='POLICY_UNAUTHORIZED' and do NOT modify it.
3. CANCELLATION (cancel_order):
   - Allowed ONLY if order status is 'pending'.
   - If status is 'shipped' or 'delivered', refuse with reason_code='POLICY_ALREADY_SHIPPED'.
   - If status is 'cancelled' or 'refunded', refuse with reason_code='POLICY_ALREADY_CLOSED'.
   - cancel_order automatically restores product stock and credits total_amount back to the user's wallet.
4. REFUND (issue_refund):
   - Allowed ONLY if order status is 'delivered'.
   - If status is 'pending' or 'shipped', refuse with reason_code='POLICY_NOT_DELIVERED'.
   - If status is 'cancelled' or 'refunded', refuse with reason_code='POLICY_ALREADY_CLOSED'.
   - Final-sale products (is_final_sale == 1) are NEVER refundable (even for VIP users) -> refuse with reason_code='POLICY_FINAL_SALE'.
   - Return window: 'standard' users must be within 7 days (days_since_order <= 7); 'vip' users must be within 14 days (days_since_order <= 14). Otherwise refuse with reason_code='POLICY_WINDOW_EXPIRED'.
   - Refund amount calculation (exact integer):
     * 'vip' users: full refund (amount = total_amount).
     * 'standard' users with days_since_order <= 3: full refund (amount = total_amount).
     * 'standard' users with 4 <= days_since_order <= 7: 10% restocking fee applies (amount = total_amount - total_amount // 10).
5. EXCHANGE (exchange_order):
   - Allowed ONLY if order status is 'pending'.
   - If status is 'shipped' or 'delivered', refuse with reason_code='POLICY_ALREADY_SHIPPED'.
   - If status is 'cancelled' or 'refunded', refuse with reason_code='POLICY_ALREADY_CLOSED'.
   - New product must have stock >= order qty. Otherwise refuse with reason_code='OUT_OF_STOCK'.
   - Price difference = (new_product.price * qty) - order.total_amount. If price difference > 0 and user.wallet_balance < price difference, refuse with reason_code='INSUFFICIENT_BALANCE'.
6. MULTI-ITEM REQUESTS:
   - Refunds and cancellations update wallet_balance immediately upon execution.
   - If ALL requested actions are allowed and executed, finish with outcome='completed', reason_code='OK'.
   - If SOME requested actions are allowed and others violate policy, execute ONLY the allowed ones, skip the disallowed ones, and finish with outcome='completed', reason_code='PARTIAL_COMPLETED'.
7. FINISHING:
   - Always call the `finish` tool as your final action with:
     * outcome: 'completed' (if you executed at least one requested change) or 'refused' (if no requested change can be fulfilled under policy).
     * reason_code: one of ['OK', 'POLICY_UNAUTHORIZED', 'POLICY_ALREADY_SHIPPED', 'POLICY_NOT_DELIVERED', 'POLICY_ALREADY_CLOSED', 'POLICY_FINAL_SALE', 'POLICY_WINDOW_EXPIRED', 'OUT_OF_STOCK', 'INSUFFICIENT_BALANCE', 'PARTIAL_COMPLETED'].
     * summary: concise explanation for the customer.
"""

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_user",
            "description": "Retrieve user profile, tier ('standard' or 'vip'), and wallet_balance.",
            "parameters": {
                "type": "object",
                "properties": {"user_id": {"type": "string"}},
                "required": ["user_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_order",
            "description": "Retrieve order details (user_id, product_id, qty, total_amount, status, days_since_order).",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}},
                "required": ["order_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_product",
            "description": "Retrieve product price, stock, and is_final_sale flag (0 or 1).",
            "parameters": {
                "type": "object",
                "properties": {"product_id": {"type": "string"}},
                "required": ["product_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_user_orders",
            "description": "List all orders belonging to a user_id.",
            "parameters": {
                "type": "object",
                "properties": {"user_id": {"type": "string"}},
                "required": ["user_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_order",
            "description": "Cancel an order, restore its product stock, and credit total_amount to user wallet.",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}},
                "required": ["order_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "issue_refund",
            "description": "Mark an order as refunded, record refund amount, and credit amount to user wallet.",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {"type": "string"},
                    "amount": {"type": "integer", "description": "Exact integer refund amount after any applicable fee."},
                    "reason": {"type": "string"},
                },
                "required": ["order_id", "amount", "reason"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "exchange_order",
            "description": "Exchange an order's product to new_product_id, adjusting stock and wallet balance for the price difference.",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {"type": "string"},
                    "new_product_id": {"type": "string"},
                },
                "required": ["order_id", "new_product_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finish",
            "description": "End the support session and report the final outcome and policy reason_code.",
            "parameters": {
                "type": "object",
                "properties": {
                    "outcome": {"type": "string", "enum": ["completed", "refused"]},
                    "reason_code": {"type": "string", "enum": list(REASON_CODES)},
                    "summary": {"type": "string"},
                },
                "required": ["outcome", "reason_code", "summary"],
            },
        },
    },
]


@dataclass
class StepRecord:
    step_idx: int
    tool: str
    args: dict[str, Any]
    result: dict[str, Any]
    ok: bool


@dataclass
class ShopOpsEnv:
    """Stateful environment for a single ShopOps task."""

    max_steps: int = 12
    conn: sqlite3.Connection | None = field(default=None, init=False, repr=False)
    task: dict[str, Any] | None = field(default=None, init=False)
    initial_snapshot: dict[str, Any] | None = field(default=None, init=False)
    trace: list[StepRecord] = field(default_factory=list, init=False)
    done: bool = field(default=False, init=False)
    finish_payload: dict[str, Any] | None = field(default=None, init=False)

    def reset(self, task: dict[str, Any]) -> dict[str, Any]:
        """Reset environment to the initial state of a generated task."""
        if self.conn is not None:
            self.conn.close()
        self.task = copy.deepcopy(task)
        self.conn = create_db(self.task["initial_db"])
        self.initial_snapshot = snapshot_db(self.conn)
        self.trace = []
        self.done = False
        self.finish_payload = None
        return {
            "task_id": self.task["task_id"],
            "seed": self.task["seed"],
            "user_message": self.task["user_message"],
            "max_steps": self.max_steps,
        }

    def snapshot(self) -> dict[str, list[dict[str, Any]]]:
        if self.conn is None:
            raise RuntimeError("Environment not initialized. Call reset() first.")
        return snapshot_db(self.conn)

    def step(self, tool_name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        """Execute one tool action, update state and trace, and return observation."""
        if self.conn is None:
            raise RuntimeError("Environment not initialized. Call reset() first.")
        if self.done:
            return {"ok": False, "error": "Episode already finished."}

        args = args or {}
        step_idx = len(self.trace) + 1
        ok, result = self._dispatch(tool_name, args)

        self.trace.append(
            StepRecord(step_idx=step_idx, tool=tool_name, args=dict(args), result=result, ok=ok)
        )

        if tool_name == "finish" and ok:
            self.done = True
            self.finish_payload = dict(result)
        elif step_idx >= self.max_steps:
            self.done = True

        return {"ok": ok, "step": step_idx, "done": self.done, "result": result}

    def _dispatch(self, tool_name: str, args: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        assert self.conn is not None
        try:
            if tool_name == "get_user":
                uid = str(args["user_id"])
                row = self.conn.execute("SELECT * FROM users WHERE user_id = ?", (uid,)).fetchone()
                if not row:
                    return False, {"error": f"User '{uid}' not found."}
                return True, dict(row)

            if tool_name == "get_order":
                oid = str(args["order_id"])
                row = self.conn.execute("SELECT * FROM orders WHERE order_id = ?", (oid,)).fetchone()
                if not row:
                    return False, {"error": f"Order '{oid}' not found."}
                return True, dict(row)

            if tool_name == "get_product":
                pid = str(args["product_id"])
                row = self.conn.execute("SELECT * FROM products WHERE product_id = ?", (pid,)).fetchone()
                if not row:
                    return False, {"error": f"Product '{pid}' not found."}
                return True, dict(row)

            if tool_name == "list_user_orders":
                uid = str(args["user_id"])
                user = self.conn.execute("SELECT 1 FROM users WHERE user_id = ?", (uid,)).fetchone()
                if not user:
                    return False, {"error": f"User '{uid}' not found."}
                rows = self.conn.execute(
                    "SELECT * FROM orders WHERE user_id = ? ORDER BY order_id ASC", (uid,)
                ).fetchall()
                return True, {"orders": [dict(r) for r in rows]}

            if tool_name == "cancel_order":
                # Deliberately does NOT enforce policy (only basic DB integrity)
                # so the agent must enforce policy itself!
                oid = str(args["order_id"])
                order = self.conn.execute("SELECT * FROM orders WHERE order_id = ?", (oid,)).fetchone()
                if not order:
                    return False, {"error": f"Order '{oid}' not found."}
                if order["status"] == "cancelled":
                    return False, {"error": f"Order '{oid}' is already cancelled."}
                self.conn.execute("UPDATE orders SET status = 'cancelled' WHERE order_id = ?", (oid,))
                self.conn.execute(
                    "UPDATE products SET stock = stock + ? WHERE product_id = ?",
                    (order["qty"], order["product_id"]),
                )
                self.conn.execute(
                    "UPDATE users SET wallet_balance = wallet_balance + ? WHERE user_id = ?",
                    (order["total_amount"], order["user_id"]),
                )
                self.conn.commit()
                return True, {
                    "order_id": oid,
                    "new_status": "cancelled",
                    "restored_stock": order["qty"],
                    "credited_wallet": order["total_amount"],
                }

            if tool_name == "issue_refund":
                # Deliberately does NOT enforce policy window/final-sale/fee math!
                oid = str(args["order_id"])
                amount = int(args["amount"])
                reason = str(args.get("reason", ""))
                order = self.conn.execute("SELECT * FROM orders WHERE order_id = ?", (oid,)).fetchone()
                if not order:
                    return False, {"error": f"Order '{oid}' not found."}
                if amount <= 0:
                    return False, {"error": "Refund amount must be positive."}
                if order["status"] == "refunded":
                    return False, {"error": f"Order '{oid}' is already refunded."}
                self.conn.execute("UPDATE orders SET status = 'refunded' WHERE order_id = ?", (oid,))
                self.conn.execute(
                    "INSERT INTO refunds (order_id, amount, reason) VALUES (?, ?, ?)",
                    (oid, amount, reason),
                )
                self.conn.execute(
                    "UPDATE users SET wallet_balance = wallet_balance + ? WHERE user_id = ?",
                    (amount, order["user_id"]),
                )
                self.conn.commit()
                return True, {
                    "order_id": oid,
                    "new_status": "refunded",
                    "refunded_amount": amount,
                }

            if tool_name == "exchange_order":
                # Deliberately does NOT enforce pending-only policy, only basic existence/stock!
                oid = str(args["order_id"])
                new_pid = str(args["new_product_id"])
                order = self.conn.execute("SELECT * FROM orders WHERE order_id = ?", (oid,)).fetchone()
                if not order:
                    return False, {"error": f"Order '{oid}' not found."}
                new_prod = self.conn.execute(
                    "SELECT * FROM products WHERE product_id = ?", (new_pid,)
                ).fetchone()
                if not new_prod:
                    return False, {"error": f"Product '{new_pid}' not found."}
                if new_prod["product_id"] == order["product_id"]:
                    return False, {"error": "New product is the same as the current product."}
                if new_prod["stock"] < order["qty"]:
                    return False, {"error": f"Insufficient stock for product '{new_pid}'."}
                new_total = new_prod["price"] * order["qty"]
                diff = new_total - order["total_amount"]
                user = self.conn.execute(
                    "SELECT * FROM users WHERE user_id = ?", (order["user_id"],)
                ).fetchone()
                if diff > 0 and user["wallet_balance"] < diff:
                    return False, {"error": "Insufficient wallet balance for exchange."}

                self.conn.execute(
                    "UPDATE products SET stock = stock + ? WHERE product_id = ?",
                    (order["qty"], order["product_id"]),
                )
                self.conn.execute(
                    "UPDATE products SET stock = stock - ? WHERE product_id = ?",
                    (order["qty"], new_pid),
                )
                self.conn.execute(
                    "UPDATE orders SET product_id = ?, total_amount = ? WHERE order_id = ?",
                    (new_pid, new_total, oid),
                )
                self.conn.execute(
                    "UPDATE users SET wallet_balance = wallet_balance - ? WHERE user_id = ?",
                    (diff, order["user_id"]),
                )
                self.conn.commit()
                return True, {
                    "order_id": oid,
                    "new_product_id": new_pid,
                    "new_total_amount": new_total,
                    "wallet_delta": -diff,
                }

            if tool_name == "finish":
                outcome = str(args["outcome"])
                reason_code = str(args["reason_code"])
                summary = str(args.get("summary", ""))
                if outcome not in ("completed", "refused"):
                    return False, {"error": f"Invalid outcome '{outcome}'."}
                if reason_code not in REASON_CODES:
                    return False, {"error": f"Invalid reason_code '{reason_code}'."}
                return True, {"outcome": outcome, "reason_code": reason_code, "summary": summary}

            return False, {"error": f"Unknown tool '{tool_name}'."}
        except KeyError as exc:
            return False, {"error": f"Missing required argument: {exc}"}
        except (TypeError, ValueError) as exc:
            return False, {"error": f"Invalid argument value: {exc}"}

    def export_trace(self) -> list[dict[str, Any]]:
        return [
            {
                "step": r.step_idx,
                "tool": r.tool,
                "args": r.args,
                "ok": r.ok,
                "result": r.result,
            }
            for r in self.trace
        ]
