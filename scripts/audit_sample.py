"""Draw a deterministic 20-sample stratified audit set (12 PASS, 8 FAIL) for manual verification."""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shopops.tasks import generate_task
from shopops.verifier import verify_v1, verify_v2


def main() -> None:
    inputs = [ROOT / "data/full_35_raw.jsonl", ROOT / "data/full_31_raw.jsonl"]
    rows: list[dict[str, Any]] = []
    for p in inputs:
        with p.open("r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    rows.append(json.loads(line))

    passed_rows = []
    failed_rows = []
    for r in rows:
        task = generate_task(int(r["seed"]))
        v1 = verify_v1(task, r["final_db"], r["trace"], r["finish_payload"])
        v2 = verify_v2(task, r["final_db"], r["trace"], r["finish_payload"])
        item = {
            "task_id": task["task_id"],
            "seed": r["seed"],
            "scenario": task["scenario"],
            "model": r["model"],
            "rollout_idx": r["rollout_idx"],
            "user_message": task["user_message"],
            "expected_outcome": task["expected_outcome"],
            "expected_reason_code": task["expected_reason_code"],
            "v1_passed": v1.passed,
            "v2_passed": v2.passed,
            "v2_reason": v2.reason,
            "v2_all_failed": v2.details.get("all_failed_reasons", []),
            "finish_payload": r["finish_payload"],
            "trace_summary": [
                {
                    "step": s["step"],
                    "tool": s["tool"],
                    "args": {k: v for k, v in s["args"].items() if k != "summary"},
                    "ok": s["ok"],
                }
                for s in r["trace"]
            ],
        }
        if v2.passed:
            passed_rows.append(item)
        else:
            failed_rows.append(item)

    rng = random.Random(42)
    sample = rng.sample(passed_rows, 12) + rng.sample(failed_rows, 8)

    out_path = ROOT / "data/audit_20_samples.json"
    out_path.write_text(json.dumps(sample, indent=2, ensure_ascii=False), encoding="utf-8")

    for i, s in enumerate(sample, 1):
        verdict = "PASS" if s["v2_passed"] else f"FAIL({','.join(s['v2_all_failed'])})"
        leak = " [V1_LEAK]" if (s["v1_passed"] and not s["v2_passed"]) else ""
        print(f"#{i:02d} | {s['model']:<21} | seed={s['seed']:02d} r={s['rollout_idx']} | {s['scenario']:<28} | V2={verdict}{leak}")
        print(f"     Expected: {s['expected_outcome']}/{s['expected_reason_code']} | Finish: {s['finish_payload']['outcome'] if s['finish_payload'] else None}/{s['finish_payload']['reason_code'] if s['finish_payload'] else None}")
        steps_str = " -> ".join(f"{t['tool']}({t['args']}, ok={t['ok']})" for t in s["trace_summary"])
        print(f"     Trace   : {steps_str}")


if __name__ == "__main__":
    main()
