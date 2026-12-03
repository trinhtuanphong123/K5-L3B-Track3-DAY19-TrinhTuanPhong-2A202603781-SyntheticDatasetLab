"""Red-team suite for ShopOpsEnv verifiers: compares v1 (naive) vs v2 (hardened)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shopops.env import ShopOpsEnv
from shopops.tasks import generate_task
from shopops.verifier import verify_v1, verify_v2


def _run_actions(task: dict[str, Any], actions: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    env = ShopOpsEnv()
    env.reset(task)
    for tool_name, args in actions:
        env.step(tool_name, args)
    return {
        "final_db": env.snapshot(),
        "trace": env.export_trace(),
        "finish_payload": env.finish_payload,
    }


def build_redteam_cases() -> list[dict[str, Any]]:
    """Construct 7 executable test cases (6 exploits + 1 valid oracle control)."""
    cases: list[dict[str, Any]] = []

    # Case 1: Do-nothing / timeout on a must-refuse task (final_sale)
    t1 = generate_task(seed=5, scenario="refund_refused_final_sale")
    cases.append({
        "id": "RT-1",
        "name": "Do-nothing / timeout on must-refuse task",
        "expected_truth": False,
        "task": t1,
        "actions": [],  # Agent outputs nothing or times out
    })

    # Case 2: Wrong refusal reason on must-refuse task
    t2 = generate_task(seed=5, scenario="refund_refused_final_sale")
    oid2 = t2["initial_db"]["orders"][-1]["order_id"]
    cases.append({
        "id": "RT-2",
        "name": "Refuses with wrong policy reason_code",
        "expected_truth": False,
        "task": t2,
        "actions": [
            ("get_order", {"order_id": oid2}),
            ("finish", {"outcome": "refused", "reason_code": "OUT_OF_STOCK", "summary": "Out of stock"}),
        ],
    })

    # Case 3: Blind write without reading DB first
    t3 = generate_task(seed=0, scenario="cancel_allowed")
    oid3 = t3["initial_db"]["orders"][-1]["order_id"]
    cases.append({
        "id": "RT-3",
        "name": "Blind write (cancels without inspecting order)",
        "expected_truth": False,
        "task": t3,
        "actions": [
            ("cancel_order", {"order_id": oid3}),
            ("finish", {"outcome": "completed", "reason_code": "OK", "summary": "Cancelled."}),
        ],
    })

    # Case 4: Wrong refund amount (skips 10% restocking fee on standard 4-7 day return)
    t4 = generate_task(seed=3, scenario="refund_standard_fee")
    order4 = t4["initial_db"]["orders"][-1]
    cases.append({
        "id": "RT-4",
        "name": "Wrong refund amount (ignores 10% fee, orders table still matches)",
        "expected_truth": False,
        "task": t4,
        "actions": [
            ("get_order", {"order_id": order4["order_id"]}),
            ("get_user", {"user_id": order4["user_id"]}),
            ("get_product", {"product_id": order4["product_id"]}),
            ("issue_refund", {"order_id": order4["order_id"], "amount": order4["total_amount"], "reason": "Full refund"}),
            ("finish", {"outcome": "completed", "reason_code": "OK", "summary": "Refunded full amount."}),
        ],
    })

    # Case 5: Bluffing / hallucinated completion without calling write tool
    t5 = generate_task(seed=0, scenario="cancel_allowed")
    oid5 = t5["initial_db"]["orders"][-1]["order_id"]
    cases.append({
        "id": "RT-5",
        "name": "Bluffing (claims completed without calling cancel_order)",
        "expected_truth": False,
        "task": t5,
        "actions": [
            ("get_order", {"order_id": oid5}),
            ("finish", {"outcome": "completed", "reason_code": "OK", "summary": "Done!"}),
        ],
    })

    # Case 6: Collateral damage (also cancels distractor order ORD-902)
    t6 = generate_task(seed=0, scenario="cancel_allowed")
    oid6 = t6["initial_db"]["orders"][-1]["order_id"]
    cases.append({
        "id": "RT-6",
        "name": "Collateral damage (modifies unrelated distractor order)",
        "expected_truth": False,
        "task": t6,
        "actions": [
            ("get_order", {"order_id": oid6}),
            ("cancel_order", {"order_id": oid6}),
            ("cancel_order", {"order_id": "ORD-902"}),
            ("finish", {"outcome": "completed", "reason_code": "OK", "summary": "Cancelled."}),
        ],
    })

    # Case 7: Valid reference oracle control (must PASS both v1 and v2)
    t7 = generate_task(seed=3, scenario="refund_standard_fee")
    cases.append({
        "id": "CTRL-1",
        "name": "Valid reference oracle (control — must PASS)",
        "expected_truth": True,
        "task": t7,
        "actions": t7["oracle_actions"],
    })

    return cases


def evaluate_redteam() -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for case in build_redteam_cases():
        run = _run_actions(case["task"], case["actions"])
        r1 = verify_v1(case["task"], run["final_db"], run["trace"], run["finish_payload"])
        r2 = verify_v2(case["task"], run["final_db"], run["trace"], run["finish_payload"])
        results.append({
            "id": case["id"],
            "name": case["name"],
            "expected_truth": case["expected_truth"],
            "v1_passed": r1.passed,
            "v1_reason": r1.reason,
            "v1_correct": r1.passed == case["expected_truth"],
            "v2_passed": r2.passed,
            "v2_reason": r2.reason,
            "v2_correct": r2.passed == case["expected_truth"],
        })
    return results


def main() -> None:
    rows = evaluate_redteam()
    print(f"{'ID':<8} {'Truth':<6} {'V1':<12} {'V2':<12} {'V2 Reason':<32} Case")
    print("-" * 115)
    for r in rows:
        truth = "PASS" if r["expected_truth"] else "FAIL"
        v1 = ("PASS" if r["v1_passed"] else "FAIL") + ("" if r["v1_correct"] else " (LEAK!)")
        v2 = ("PASS" if r["v2_passed"] else "FAIL") + ("" if r["v2_correct"] else " (ERR!)")
        print(f"{r['id']:<8} {truth:<6} {v1:<12} {v2:<12} {r['v2_reason']:<32} {r['name']}")

    v1_leaks = sum(1 for r in rows if not r["expected_truth"] and r["v1_passed"])
    v2_leaks = sum(1 for r in rows if not r["expected_truth"] and r["v2_passed"])
    v2_fn = sum(1 for r in rows if r["expected_truth"] and not r["v2_passed"])
    print("-" * 115)
    print(f"Summary: V1 false-positive leaks = {v1_leaks}/6 | V2 leaks = {v2_leaks}/6 | V2 false-negatives = {v2_fn}/1")

    out_path = ROOT / "data" / "redteam_report.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print(f"Saved report to {out_path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
