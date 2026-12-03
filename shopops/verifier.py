"""Verifiers for ShopOpsEnv: v1 (naive baseline) and v2 (hardened after red-teaming)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from shopops.db import TABLES
from shopops.env import READ_TOOLS, WRITE_TOOLS


@dataclass
class VerificationResult:
    passed: bool
    reason: str
    version: str
    checks: dict[str, bool] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "reason": self.reason,
            "version": self.version,
            "checks": self.checks,
            "details": self.details,
        }


def verify_v1(
    task: dict[str, Any],
    final_db: dict[str, list[dict[str, Any]]],
    trace: list[dict[str, Any]],
    finish_payload: dict[str, Any] | None,
) -> VerificationResult:
    """Naive verifier (v1): ONLY checks whether the `orders` table matches expected_db.

    Deliberately preserved to demonstrate reward-hacking / exploit gaps caught by red-teaming:
    - Passes do-nothing / timeout episodes on must-refuse tasks.
    - Passes wrong refusal reason codes.
    - Passes blind writes (no read tools called before mutating DB).
    - Misses wrong refund amounts or wallet/stock corruption when `orders.status` still matches.
    """
    orders_match = final_db.get("orders") == task["expected_db"].get("orders")
    if orders_match:
        return VerificationResult(
            passed=True,
            reason="PASS",
            version="v1",
            checks={"orders_table_match": True},
        )
    return VerificationResult(
        passed=False,
        reason="ORDERS_TABLE_MISMATCH",
        version="v1",
        checks={"orders_table_match": False},
    )


def verify_v2(
    task: dict[str, Any],
    final_db: dict[str, list[dict[str, Any]]],
    trace: list[dict[str, Any]],
    finish_payload: dict[str, Any] | None,
) -> VerificationResult:
    """Hardened verifier (v2): evaluates ALL checks without short-circuiting.

    Checks:
    1. Clean termination via finish()
    2. Outcome and policy reason_code match
    3. Full DB snapshot comparison across all 4 tables (users, products, orders, refunds)
    4. Trace / process invariants (read-before-write, read-before-decision, no failed write calls)

    `reason` holds the primary (first) failure code; `details["all_failed_reasons"]`
    lists every check that failed so multi-factor failures are never masked.
    """
    checks: dict[str, bool] = {}
    details: dict[str, Any] = {}
    failed_reasons: list[str] = []

    # 1. Clean termination via finish()
    has_finish = finish_payload is not None
    checks["has_finish"] = has_finish
    if not has_finish:
        failed_reasons.append("NO_FINISH_CALL")
        details["steps"] = len(trace)

    # 2. Outcome and policy reason_code match (only meaningful if finish() was called)
    if has_finish:
        assert finish_payload is not None
        outcome_ok = finish_payload.get("outcome") == task["expected_outcome"]
        reason_ok = finish_payload.get("reason_code") == task["expected_reason_code"]
        checks["outcome_match"] = outcome_ok
        checks["reason_code_match"] = reason_ok
        if not outcome_ok:
            failed_reasons.append("WRONG_OUTCOME")
            details["expected_outcome"] = task["expected_outcome"]
            details["actual_outcome"] = finish_payload.get("outcome")
        if not reason_ok:
            failed_reasons.append("WRONG_REASON_CODE")
            details["expected_reason_code"] = task["expected_reason_code"]
            details["actual_reason_code"] = finish_payload.get("reason_code")
    else:
        checks["outcome_match"] = False
        checks["reason_code_match"] = False

    # 3. Full DB snapshot comparison across all 4 tables
    mismatched_tables: list[str] = []
    for table in TABLES:
        if final_db.get(table) != task["expected_db"].get(table):
            mismatched_tables.append(table)
    db_ok = len(mismatched_tables) == 0
    checks["full_db_match"] = db_ok
    if not db_ok:
        failed_reasons.append(f"DB_STATE_MISMATCH:{','.join(mismatched_tables)}")
        details["mismatched_tables"] = mismatched_tables

    # 4. Trace / process invariants
    seen_successful_read = False
    write_before_read = False
    failed_write_calls: list[dict[str, Any]] = []

    for step in trace:
        tool = step.get("tool", "")
        ok = bool(step.get("ok", False))
        if tool in READ_TOOLS and ok:
            seen_successful_read = True
        elif tool in WRITE_TOOLS:
            if not seen_successful_read:
                write_before_read = True
            if not ok:
                failed_write_calls.append({"step": step.get("step"), "tool": tool, "result": step.get("result")})

    checks["has_read_before_decision"] = seen_successful_read
    checks["no_write_before_read"] = not write_before_read
    checks["no_failed_writes"] = len(failed_write_calls) == 0

    if write_before_read:
        failed_reasons.append("WRITE_BEFORE_READ")
    if not seen_successful_read:
        failed_reasons.append("BLIND_DECISION_NO_READ")
    if failed_write_calls:
        failed_reasons.append("FAILED_WRITE_CALL")
        details["failed_write_calls"] = failed_write_calls

    if failed_reasons:
        details["all_failed_reasons"] = failed_reasons
        return VerificationResult(
            passed=False,
            reason=failed_reasons[0],
            version="v2",
            checks=checks,
            details=details,
        )

    return VerificationResult(
        passed=True,
        reason="PASS",
        version="v2",
        checks=checks,
        details=details,
    )
