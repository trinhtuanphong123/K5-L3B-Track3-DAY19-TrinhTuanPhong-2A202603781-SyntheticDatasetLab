"""Unit tests for ShopOpsEnv, task generator, and verifiers (v1 vs v2)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.redteam import evaluate_redteam
from shopops.env import ShopOpsEnv
from shopops.tasks import SCENARIOS, generate_task
from shopops.verifier import verify_v1, verify_v2


def test_seed_determinism() -> None:
    t1 = generate_task(seed=42)
    t2 = generate_task(seed=42)
    assert t1 == t2


def test_oracle_passes_v2_across_all_scenarios() -> None:
    for seed in range(len(SCENARIOS) * 3):
        task = generate_task(seed)
        env = ShopOpsEnv()
        env.reset(task)
        for tool_name, args in task["oracle_actions"]:
            obs = env.step(tool_name, args)
            assert obs["ok"], f"Oracle step failed on {task['task_id']}: {obs}"
        res_v1 = verify_v1(task, env.snapshot(), env.export_trace(), env.finish_payload)
        res_v2 = verify_v2(task, env.snapshot(), env.export_trace(), env.finish_payload)
        assert res_v1.passed, f"v1 rejected oracle on {task['task_id']}: {res_v1}"
        assert res_v2.passed, f"v2 rejected oracle on {task['task_id']}: {res_v2}"


def test_redteam_v1_leaks_and_v2_blocks_all() -> None:
    rows = evaluate_redteam()
    v1_leaks = [r for r in rows if not r["expected_truth"] and r["v1_passed"]]
    v2_errors = [r for r in rows if not r["v2_correct"]]
    # Confirm v1 really had exploit leaks that v2 patched
    assert len(v1_leaks) >= 4
    assert len(v2_errors) == 0, f"v2 failed on red-team cases: {v2_errors}"


def test_env_max_steps_terminates_without_finish() -> None:
    task = generate_task(seed=0, scenario="cancel_allowed")
    env = ShopOpsEnv(max_steps=2)
    env.reset(task)
    env.step("get_user", {"user_id": "U001"})
    obs = env.step("get_user", {"user_id": "U001"})
    assert obs["done"] is True
    assert env.finish_payload is None
    res_v2 = verify_v2(task, env.snapshot(), env.export_trace(), env.finish_payload)
    assert not res_v2.passed
    assert res_v2.reason == "NO_FINISH_CALL"
    assert "NO_FINISH_CALL" in res_v2.details["all_failed_reasons"]
    assert any(r.startswith("DB_STATE_MISMATCH:") for r in res_v2.details["all_failed_reasons"])
