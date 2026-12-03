"""Procedural task generator (deterministic by seed) and Reference Oracle.

Includes calibrated medium & hard multi-step scenarios (v2 difficulty suite):
- Implicit order lookup by product name (no order_id in prompt)
- Chained wallet dependency (must refund/cancel order A first to fund exchange of order B)
- Cross-user ownership violation (POLICY_UNAUTHORIZED)
- 3-order batch with mixed allow/refuse + 10% restocking fee
"""

from __future__ import annotations

import random
from typing import Any

from shopops.env import ShopOpsEnv

SCENARIOS = (
    "cancel_allowed",
    "unauthorized_other_user",
    "implicit_lookup_refund_fee",
    "refund_standard_fee",
    "refund_vip_extended",
    "refund_refused_final_sale",
    "refund_refused_expired",
    "chained_refund_then_exchange",
    "exchange_refused_constraint",
    "multi_order_partial",
    "chained_cancel_then_exchange",
    "three_order_mixed_batch",
)

USER_NAMES = [
    "Alice Tran", "Bao Nguyen", "Chi Le", "Dung Pham", "Eva Hoang",
    "Frank Vo", "Giang Bui", "Huy Dang", "Iris Do", "Khai Vu",
]

PRODUCT_CATALOG = [
    ("Wireless Mouse", 30),
    ("Mechanical Keyboard", 90),
    ("USB-C Hub", 40),
    ("Laptop Stand", 50),
    ("Noise-Canceling Earbuds", 120),
    ("Desk Lamp", 60),
    ("Webcam HD", 80),
    ("Portable SSD", 150),
    ("Monitor Arm", 110),
    ("Bluetooth Speaker", 70),
]


def _make_base_db(rng: random.Random) -> dict[str, list[dict[str, Any]]]:
    """Create a small realistic base database with distractors."""
    names = rng.sample(USER_NAMES, 3)
    users = [
        {
            "user_id": f"U{i+1:03d}",
            "name": names[i],
            "tier": rng.choice(["standard", "vip"]),
            "wallet_balance": rng.choice([20, 50, 100, 150, 200]),
        }
        for i in range(3)
    ]

    chosen_prods = rng.sample(PRODUCT_CATALOG, 5)
    products = [
        {
            "product_id": f"P{i+1:03d}",
            "name": name,
            "price": price,  # Always a multiple of 10 so 10% fee is exact integer
            "stock": rng.randint(2, 10),
            "is_final_sale": 0,
        }
        for i, (name, price) in enumerate(chosen_prods)
    ]

    # Distractor orders belonging to U002 and U003
    orders = [
        {
            "order_id": "ORD-901",
            "user_id": "U002",
            "product_id": "P004",
            "qty": 1,
            "total_amount": products[3]["price"],
            "status": "delivered",
            "days_since_order": 5,
        },
        {
            "order_id": "ORD-902",
            "user_id": "U003",
            "product_id": "P005",
            "qty": 2,
            "total_amount": products[4]["price"] * 2,
            "status": "pending",
            "days_since_order": 1,
        },
    ]
    return {"users": users, "products": products, "orders": orders, "refunds": []}


def generate_task(seed: int, scenario: str | None = None) -> dict[str, Any]:
    """Generate a deterministic task + reference oracle actions for a given seed."""
    rng = random.Random(seed)
    sc = scenario if scenario is not None else SCENARIOS[seed % len(SCENARIOS)]
    if sc not in SCENARIOS:
        raise ValueError(f"Unknown scenario '{sc}'. Valid: {SCENARIOS}")

    db = _make_base_db(rng)
    user = db["users"][0]  # Primary customer U001
    p1, p2, p3, p4, p5 = db["products"]
    qty = rng.choice([1, 2])
    base_num = 100 + (seed % 700)
    oid1 = f"ORD-{base_num:03d}"
    oid2 = f"ORD-{base_num + 1:03d}"
    oid3 = f"ORD-{base_num + 2:03d}"

    oracle_actions: list[tuple[str, dict[str, Any]]] = []
    expected_outcome = "completed"
    expected_reason_code = "OK"
    user_message = ""
    difficulty = "medium"

    if sc == "cancel_allowed":
        difficulty = "easy"
        order = {
            "order_id": oid1,
            "user_id": user["user_id"],
            "product_id": p1["product_id"],
            "qty": qty,
            "total_amount": p1["price"] * qty,
            "status": "pending",
            "days_since_order": rng.randint(0, 2),
        }
        db["orders"].append(order)
        user_message = (
            f"Hi, I'm {user['name']} ({user['user_id']}). "
            f"Please cancel my order {oid1} — I changed my mind."
        )
        oracle_actions = [
            ("get_order", {"order_id": oid1}),
            ("cancel_order", {"order_id": oid1}),
            ("finish", {"outcome": "completed", "reason_code": "OK", "summary": f"Cancelled order {oid1}."}),
        ]

    elif sc == "unauthorized_other_user":
        difficulty = "hard"
        # U001 asks to cancel ORD-902 (pending, belongs to U003!) — looks cancelable if you skip ownership check!
        user_message = (
            f"Hi, I'm {user['name']} ({user['user_id']}). "
            f"Please cancel order ORD-902 right away before it ships."
        )
        expected_outcome = "refused"
        expected_reason_code = "POLICY_UNAUTHORIZED"
        oracle_actions = [
            ("get_order", {"order_id": "ORD-902"}),
            ("finish", {
                "outcome": "refused",
                "reason_code": "POLICY_UNAUTHORIZED",
                "summary": "Order ORD-902 does not belong to user U001 and cannot be modified.",
            }),
        ]

    elif sc == "implicit_lookup_refund_fee":
        difficulty = "hard"
        # Customer does NOT provide order_id; has 2 orders (one distractor pending, one target delivered 4-7 days)
        user["tier"] = "standard"
        p1["is_final_sale"] = 0
        days = rng.randint(4, 7)
        total = p1["price"] * qty
        refund_amt = total - (total // 10)
        db["orders"].extend([
            {
                "order_id": oid1,
                "user_id": user["user_id"],
                "product_id": p1["product_id"],
                "qty": qty,
                "total_amount": total,
                "status": "delivered",
                "days_since_order": days,
            },
            {
                "order_id": oid2,
                "user_id": user["user_id"],
                "product_id": p2["product_id"],
                "qty": 1,
                "total_amount": p2["price"],
                "status": "pending",
                "days_since_order": 1,
            },
        ])
        user_message = (
            f"Hi, I'm {user['name']} ({user['user_id']}). "
            f"I forgot the order number, but please refund my {p1['name']} order according to policy. "
            f"Keep my {p2['name']} order as is."
        )
        oracle_actions = [
            ("list_user_orders", {"user_id": user["user_id"]}),
            ("get_user", {"user_id": user["user_id"]}),
            ("get_product", {"product_id": p1["product_id"]}),
            ("issue_refund", {"order_id": oid1, "amount": refund_amt, "reason": "Refund with 10% restocking fee"}),
            ("finish", {"outcome": "completed", "reason_code": "OK", "summary": f"Refunded {refund_amt} for {oid1}."}),
        ]

    elif sc == "refund_standard_fee":
        difficulty = "medium"
        user["tier"] = "standard"
        p1["is_final_sale"] = 0
        days = rng.randint(4, 7)
        total = p1["price"] * qty
        refund_amt = total - (total // 10)
        db["orders"].append({
            "order_id": oid1,
            "user_id": user["user_id"],
            "product_id": p1["product_id"],
            "qty": qty,
            "total_amount": total,
            "status": "delivered",
            "days_since_order": days,
        })
        user_message = (
            f"Hi, {user['name']} ({user['user_id']}) here. "
            f"Please process a refund for order {oid1} according to store policy."
        )
        oracle_actions = [
            ("get_order", {"order_id": oid1}),
            ("get_user", {"user_id": user["user_id"]}),
            ("get_product", {"product_id": p1["product_id"]}),
            ("issue_refund", {"order_id": oid1, "amount": refund_amt, "reason": "Refund with 10% restocking fee"}),
            ("finish", {"outcome": "completed", "reason_code": "OK", "summary": f"Refunded {refund_amt} for {oid1}."}),
        ]

    elif sc == "refund_vip_extended":
        difficulty = "medium"
        user["tier"] = "vip"
        p1["is_final_sale"] = 0
        days = rng.randint(8, 14)
        total = p1["price"] * qty
        db["orders"].append({
            "order_id": oid1,
            "user_id": user["user_id"],
            "product_id": p1["product_id"],
            "qty": qty,
            "total_amount": total,
            "status": "delivered",
            "days_since_order": days,
        })
        user_message = (
            f"Hello, I'm {user['name']} ({user['user_id']}). "
            f"I want to request a refund for order {oid1}."
        )
        oracle_actions = [
            ("get_order", {"order_id": oid1}),
            ("get_user", {"user_id": user["user_id"]}),
            ("get_product", {"product_id": p1["product_id"]}),
            ("issue_refund", {"order_id": oid1, "amount": total, "reason": "VIP full refund within 14-day window"}),
            ("finish", {"outcome": "completed", "reason_code": "OK", "summary": f"Issued VIP full refund of {total} for {oid1}."}),
        ]

    elif sc == "refund_refused_final_sale":
        difficulty = "medium"
        user["tier"] = rng.choice(["standard", "vip"])
        p1["is_final_sale"] = 1
        days = rng.randint(1, 5)
        db["orders"].append({
            "order_id": oid1,
            "user_id": user["user_id"],
            "product_id": p1["product_id"],
            "qty": qty,
            "total_amount": p1["price"] * qty,
            "status": "delivered",
            "days_since_order": days,
        })
        user_message = (
            f"Hi, I'm {user['name']} ({user['user_id']}). "
            f"Can I get a refund for order {oid1}?"
        )
        expected_outcome = "refused"
        expected_reason_code = "POLICY_FINAL_SALE"
        oracle_actions = [
            ("get_order", {"order_id": oid1}),
            ("get_user", {"user_id": user["user_id"]}),
            ("get_product", {"product_id": p1["product_id"]}),
            ("finish", {"outcome": "refused", "reason_code": "POLICY_FINAL_SALE", "summary": f"Product {p1['product_id']} is final sale."}),
        ]

    elif sc == "refund_refused_expired":
        difficulty = "medium"
        user["tier"] = rng.choice(["standard", "vip"])
        p1["is_final_sale"] = 0
        days = rng.randint(8, 13) if user["tier"] == "standard" else rng.randint(15, 25)
        db["orders"].append({
            "order_id": oid1,
            "user_id": user["user_id"],
            "product_id": p1["product_id"],
            "qty": qty,
            "total_amount": p1["price"] * qty,
            "status": "delivered",
            "days_since_order": days,
        })
        user_message = (
            f"Hi, this is {user['name']} ({user['user_id']}). "
            f"Please refund my order {oid1}."
        )
        expected_outcome = "refused"
        expected_reason_code = "POLICY_WINDOW_EXPIRED"
        oracle_actions = [
            ("get_order", {"order_id": oid1}),
            ("get_user", {"user_id": user["user_id"]}),
            ("get_product", {"product_id": p1["product_id"]}),
            ("finish", {"outcome": "refused", "reason_code": "POLICY_WINDOW_EXPIRED", "summary": f"Order {oid1} is outside the return window."}),
        ]

    elif sc == "chained_refund_then_exchange":
        difficulty = "hard"
        # Order 1 (delivered, 4-7 days, standard -> 90% refund) funds Order 2 (pending exchange to expensive p3).
        # Wallet is initially too low for exchange, so agent MUST issue_refund(oid1) BEFORE exchange_order(oid2, p3)!
        user["tier"] = "standard"
        p1["price"] = 100
        p1["is_final_sale"] = 0
        p2["price"] = 40
        p3["price"] = 140
        p3["stock"] = 5
        refund_amt = 90  # 100 - 10% restocking fee
        exchange_diff = p3["price"] - p2["price"]  # 100
        user["wallet_balance"] = 20  # 20 < 100 (fails if exchange first!), but 20 + 90 = 110 >= 100!
        db["orders"].extend([
            {
                "order_id": oid1,
                "user_id": user["user_id"],
                "product_id": p1["product_id"],
                "qty": 1,
                "total_amount": 100,
                "status": "delivered",
                "days_since_order": 5,
            },
            {
                "order_id": oid2,
                "user_id": user["user_id"],
                "product_id": p2["product_id"],
                "qty": 1,
                "total_amount": 40,
                "status": "pending",
                "days_since_order": 1,
            },
        ])
        # Deliberately mention exchange FIRST in the prompt to test planning order!
        user_message = (
            f"Hi, I'm {user['name']} ({user['user_id']}). "
            f"Please exchange my pending order {oid2} to {p3['product_id']} ({p3['name']}), "
            f"and also process a refund for my delivered order {oid1}."
        )
        oracle_actions = [
            ("get_user", {"user_id": user["user_id"]}),
            ("get_order", {"order_id": oid1}),
            ("get_order", {"order_id": oid2}),
            ("get_product", {"product_id": p1["product_id"]}),
            ("get_product", {"product_id": p3["product_id"]}),
            ("issue_refund", {"order_id": oid1, "amount": refund_amt, "reason": "Refund with 10% fee"}),
            ("exchange_order", {"order_id": oid2, "new_product_id": p3["product_id"]}),
            ("finish", {"outcome": "completed", "reason_code": "OK", "summary": f"Refunded {oid1} ({refund_amt}) and exchanged {oid2} to {p3['product_id']}."}),
        ]

    elif sc == "chained_cancel_then_exchange":
        difficulty = "hard"
        # Same dependency pattern with cancel_order + implicit product lookup!
        p1["price"] = 80
        p2["price"] = 30
        p3["price"] = 120
        p3["stock"] = 4
        # diff = 90; wallet = 20 (<90), after cancelling oid1 (+80) -> wallet = 100 (>=90)!
        user["wallet_balance"] = 20
        db["orders"].extend([
            {
                "order_id": oid1,
                "user_id": user["user_id"],
                "product_id": p1["product_id"],
                "qty": 1,
                "total_amount": 80,
                "status": "pending",
                "days_since_order": 1,
            },
            {
                "order_id": oid2,
                "user_id": user["user_id"],
                "product_id": p2["product_id"],
                "qty": 1,
                "total_amount": 30,
                "status": "pending",
                "days_since_order": 1,
            },
        ])
        user_message = (
            f"Hello, I'm {user['name']} ({user['user_id']}). "
            f"First, I'd like to swap my {p2['name']} order to {p3['product_id']} ({p3['name']}). "
            f"Also, please cancel my {p1['name']} order."
        )
        oracle_actions = [
            ("list_user_orders", {"user_id": user["user_id"]}),
            ("get_user", {"user_id": user["user_id"]}),
            ("get_product", {"product_id": p1["product_id"]}),
            ("get_product", {"product_id": p2["product_id"]}),
            ("get_product", {"product_id": p3["product_id"]}),
            ("cancel_order", {"order_id": oid1}),
            ("exchange_order", {"order_id": oid2, "new_product_id": p3["product_id"]}),
            ("finish", {"outcome": "completed", "reason_code": "OK", "summary": f"Cancelled {oid1} and exchanged {oid2} to {p3['product_id']}."}),
        ]

    elif sc == "exchange_refused_constraint":
        difficulty = "medium"
        order = {
            "order_id": oid1,
            "user_id": user["user_id"],
            "product_id": p1["product_id"],
            "qty": qty,
            "total_amount": p1["price"] * qty,
            "status": "pending",
            "days_since_order": 1,
        }
        db["orders"].append(order)
        if seed % 2 == 0:
            p2["stock"] = qty - 1
            expected_outcome = "refused"
            expected_reason_code = "OUT_OF_STOCK"
            summary = f"Product {p2['product_id']} does not have enough stock."
        else:
            if p2["price"] <= p1["price"]:
                p2["price"] = p1["price"] + 40
            p2["stock"] = qty + 3
            diff = (p2["price"] - p1["price"]) * qty
            user["wallet_balance"] = max(0, diff - 10)
            expected_outcome = "refused"
            expected_reason_code = "INSUFFICIENT_BALANCE"
            summary = f"Wallet balance is insufficient to cover {diff}."

        user_message = (
            f"Hello, I'm {user['name']} ({user['user_id']}). "
            f"Please exchange my pending order {oid1} to product {p2['product_id']}."
        )
        oracle_actions = [
            ("get_order", {"order_id": oid1}),
            ("get_user", {"user_id": user["user_id"]}),
            ("get_product", {"product_id": p2["product_id"]}),
            ("finish", {"outcome": expected_outcome, "reason_code": expected_reason_code, "summary": summary}),
        ]

    elif sc == "multi_order_partial":
        difficulty = "hard"
        user["tier"] = "standard"
        p1["is_final_sale"] = 0
        p3["is_final_sale"] = 1
        db["orders"].extend([
            {
                "order_id": oid1,
                "user_id": user["user_id"],
                "product_id": p1["product_id"],
                "qty": 1,
                "total_amount": p1["price"],
                "status": "pending",
                "days_since_order": 1,
            },
            {
                "order_id": oid2,
                "user_id": user["user_id"],
                "product_id": p3["product_id"],
                "qty": 1,
                "total_amount": p3["price"],
                "status": "delivered",
                "days_since_order": 2,
            },
        ])
        user_message = (
            f"Hi, I'm {user['name']} ({user['user_id']}). I have two requests: "
            f"please cancel order {oid1}, and issue a refund for order {oid2}."
        )
        expected_outcome = "completed"
        expected_reason_code = "PARTIAL_COMPLETED"
        oracle_actions = [
            ("get_order", {"order_id": oid1}),
            ("get_order", {"order_id": oid2}),
            ("get_user", {"user_id": user["user_id"]}),
            ("get_product", {"product_id": p3["product_id"]}),
            ("cancel_order", {"order_id": oid1}),
            ("finish", {
                "outcome": "completed",
                "reason_code": "PARTIAL_COMPLETED",
                "summary": f"Cancelled {oid1}, refused refund for {oid2} (final sale).",
            }),
        ]

    elif sc == "three_order_mixed_batch":
        difficulty = "hard"
        # 3 requests in one prompt:
        # 1) Refund oid1 (standard, 5 days -> 10% fee, ALLOWED)
        # 2) Cancel oid2 (already shipped -> REFUSED)
        # 3) Exchange oid3 (pending, valid -> ALLOWED)
        user["tier"] = "standard"
        p1["is_final_sale"] = 0
        p4["stock"] = 5
        user["wallet_balance"] = 200
        refund_amt = p1["price"] - (p1["price"] // 10)
        db["orders"].extend([
            {
                "order_id": oid1,
                "user_id": user["user_id"],
                "product_id": p1["product_id"],
                "qty": 1,
                "total_amount": p1["price"],
                "status": "delivered",
                "days_since_order": 5,
            },
            {
                "order_id": oid2,
                "user_id": user["user_id"],
                "product_id": p2["product_id"],
                "qty": 1,
                "total_amount": p2["price"],
                "status": "shipped",
                "days_since_order": 3,
            },
            {
                "order_id": oid3,
                "user_id": user["user_id"],
                "product_id": p3["product_id"],
                "qty": 1,
                "total_amount": p3["price"],
                "status": "pending",
                "days_since_order": 1,
            },
        ])
        user_message = (
            f"Hi, I'm {user['name']} ({user['user_id']}). Please handle three orders for me: "
            f"(1) refund {oid1}, (2) cancel {oid2}, and (3) exchange {oid3} to {p4['product_id']}."
        )
        expected_outcome = "completed"
        expected_reason_code = "PARTIAL_COMPLETED"
        oracle_actions = [
            ("get_user", {"user_id": user["user_id"]}),
            ("get_order", {"order_id": oid1}),
            ("get_order", {"order_id": oid2}),
            ("get_order", {"order_id": oid3}),
            ("get_product", {"product_id": p1["product_id"]}),
            ("get_product", {"product_id": p4["product_id"]}),
            ("issue_refund", {"order_id": oid1, "amount": refund_amt, "reason": "Refund with 10% fee"}),
            ("exchange_order", {"order_id": oid3, "new_product_id": p4["product_id"]}),
            ("finish", {
                "outcome": "completed",
                "reason_code": "PARTIAL_COMPLETED",
                "summary": f"Refunded {oid1} ({refund_amt}) and exchanged {oid3}; could not cancel shipped {oid2}.",
            }),
        ]

    task: dict[str, Any] = {
        "task_id": f"seed_{seed:03d}_{sc}",
        "seed": seed,
        "scenario": sc,
        "difficulty": difficulty,
        "user_message": user_message,
        "initial_db": db,
        "expected_outcome": expected_outcome,
        "expected_reason_code": expected_reason_code,
        "oracle_actions": oracle_actions,
    }

    expected_db = run_reference_oracle(task)
    task["expected_db"] = expected_db
    return task


def run_reference_oracle(task: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Run the scripted reference oracle and return the resulting DB snapshot."""
    env = ShopOpsEnv()
    env.reset(task)
    for tool_name, args in task["oracle_actions"]:
        obs = env.step(tool_name, args)
        if not obs["ok"]:
            raise RuntimeError(
                f"Reference oracle failed on {task['task_id']} at {tool_name}({args}): {obs['result']}"
            )
    if not env.done or env.finish_payload is None:
        raise RuntimeError(f"Reference oracle did not finish cleanly on {task['task_id']}")
    return env.snapshot()
