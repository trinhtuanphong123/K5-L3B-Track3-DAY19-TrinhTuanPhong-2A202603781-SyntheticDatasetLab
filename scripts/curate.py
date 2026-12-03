"""Re-verify raw trajectories offline (V1 & V2), deduplicate, and curate SFT/DPO/rejected datasets."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shopops.tasks import generate_task
from shopops.verifier import verify_v1, verify_v2


def _canonical_trace_key(trace: list[dict[str, Any]]) -> str:
    """Canonical representation of tool call sequence for deduplication."""
    seq = [
        (step.get("tool"), json.dumps(step.get("args", {}), sort_keys=True, ensure_ascii=False))
        for step in trace
    ]
    return json.dumps(seq, ensure_ascii=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="Curate ShopOpsEnv dataset from raw trajectories.")
    parser.add_argument("--input", type=str, nargs="+", default=["data/pilot_raw.jsonl"],
                        help="One or more raw JSONL files (e.g. several models on the same seeds).")
    parser.add_argument("--out-dir", type=str, default="data")
    parser.add_argument("--prefix", type=str, default="pilot", help="Filename prefix for curated outputs.")
    args = parser.parse_args()

    out_dir = ROOT / args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    for inp in args.input:
        with (ROOT / inp).open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    rows.append(json.loads(line))

    if not rows:
        print(f"No rows found in {args.input}")
        return

    task_cache: dict[int, dict[str, Any]] = {}
    per_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    per_scenario: dict[str, Counter[str]] = defaultdict(Counter)
    per_model: dict[str, Counter[str]] = defaultdict(Counter)
    reject_reasons: Counter[str] = Counter()
    all_failed_checks: Counter[str] = Counter()

    v1_pass_total = 0
    v2_pass_total = 0
    v2_lenient_pass_total = 0
    v1_to_v2_leaks = 0
    api_errors = 0

    kept_all: list[dict[str, Any]] = []
    kept_deduped: list[dict[str, Any]] = []
    rejected_all: list[dict[str, Any]] = []
    seen_dedupe: set[tuple[str, str]] = set()

    models_seen: Counter[str] = Counter()
    temps_seen: Counter[float] = Counter()

    for r in rows:
        seed = int(r["seed"])
        if seed not in task_cache:
            task_cache[seed] = generate_task(seed)
        task = task_cache[seed]

        models_seen[str(r.get("model", "unknown"))] += 1
        temps_seen[float(r.get("temperature", 0.0))] += 1
        if r.get("api_error"):
            api_errors += 1

        # Re-verify offline from raw state & trace (guaranteed reproducible!)
        v1 = verify_v1(task, r["final_db"], r["trace"], r["finish_payload"])
        v2 = verify_v2(task, r["final_db"], r["trace"], r["finish_payload"])

        enriched = {
            "task_id": task["task_id"],
            "seed": seed,
            "scenario": task["scenario"],
            "difficulty": task["difficulty"],
            "rollout_idx": r.get("rollout_idx", 0),
            "model": r.get("model"),
            "temperature": r.get("temperature"),
            "steps": len(r["trace"]),
            "v1_passed": v1.passed,
            "v2_passed": v2.passed,
            "v2_reason": v2.reason,
            "v2_all_failed_reasons": v2.details.get("all_failed_reasons", []),
            "v2_checks": v2.checks,
            "v2_details": v2.details,
            "api_error": r.get("api_error"),
            "messages": r["messages"],
            "trace": r["trace"],
            "finish_payload": r["finish_payload"],
        }

        model_key = str(r.get("model", "unknown"))
        per_task[task["task_id"]].append(enriched)
        per_scenario[task["scenario"]]["total"] += 1
        per_model[model_key]["total"] += 1

        # Lenient comparison: would this pass if failed write calls were allowed?
        only_failed_write = (
            not v2.passed and v2.details.get("all_failed_reasons") == ["FAILED_WRITE_CALL"]
        )
        if v2.passed or only_failed_write:
            v2_lenient_pass_total += 1

        if v1.passed:
            v1_pass_total += 1
            per_model[model_key]["v1_pass"] += 1
        if v2.passed:
            v2_pass_total += 1
            per_scenario[task["scenario"]]["pass"] += 1
            per_model[model_key]["v2_pass"] += 1
            kept_all.append(enriched)
            dkey = (task["task_id"], _canonical_trace_key(r["trace"]))
            if dkey not in seen_dedupe:
                seen_dedupe.add(dkey)
                kept_deduped.append(enriched)
        else:
            reject_reasons[v2.reason] += 1
            for fr in v2.details.get("all_failed_reasons", [v2.reason]):
                all_failed_checks[fr] += 1
            if v1.passed:
                v1_to_v2_leaks += 1
                per_model[model_key]["v1_leaks"] += 1
            rejected_all.append(enriched)

    # Task-level signal analysis (SFT / DPO / Zero-signal)
    tasks_total = len(per_task)
    tasks_with_pass = 0
    tasks_mixed = 0
    tasks_all_pass = 0
    tasks_all_fail = 0
    dpo_pairs: list[dict[str, Any]] = []

    for tid, eps in sorted(per_task.items()):
        passes = [e for e in eps if e["v2_passed"]]
        fails = [e for e in eps if not e["v2_passed"]]
        if passes:
            tasks_with_pass += 1
        if passes and fails:
            tasks_mixed += 1
            # Pick shortest valid trajectory as chosen, and a non-API-error fail if available as rejected
            chosen = min(passes, key=lambda x: x["steps"])
            non_err_fails = [f for f in fails if not f.get("api_error")]
            rejected = non_err_fails[0] if non_err_fails else fails[0]
            dpo_pairs.append(
                {
                    "task_id": tid,
                    "seed": chosen["seed"],
                    "scenario": chosen["scenario"],
                    "difficulty": chosen["difficulty"],
                    "prompt": chosen["messages"][:2],  # system + user
                    "chosen": chosen["messages"][2:],
                    "rejected": rejected["messages"][2:],
                    "rejected_reason": rejected["v2_reason"],
                    "chosen_model": chosen["model"],
                    "rejected_model": rejected["model"],
                }
            )
        elif passes and not fails:
            tasks_all_pass += 1
        else:
            tasks_all_fail += 1

    # Write curated files
    sft_path = out_dir / f"{args.prefix}_sft.jsonl"
    dpo_path = out_dir / f"{args.prefix}_dpo.jsonl"
    rej_path = out_dir / f"{args.prefix}_rejected.jsonl"
    stats_path = out_dir / f"{args.prefix}_stats.json"

    with sft_path.open("w", encoding="utf-8") as f:
        for e in kept_deduped:
            f.write(
                json.dumps(
                    {
                        "task_id": e["task_id"],
                        "seed": e["seed"],
                        "scenario": e["scenario"],
                        "difficulty": e["difficulty"],
                        "model": e["model"],
                        "steps": e["steps"],
                        "messages": e["messages"],
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )

    with dpo_path.open("w", encoding="utf-8") as f:
        for p in dpo_pairs:
            f.write(json.dumps(p, ensure_ascii=False) + "\n")

    with rej_path.open("w", encoding="utf-8") as f:
        for e in rejected_all:
            f.write(
                json.dumps(
                    {
                        "task_id": e["task_id"],
                        "seed": e["seed"],
                        "scenario": e["scenario"],
                        "rollout_idx": e["rollout_idx"],
                        "model": e["model"],
                        "v1_passed": e["v1_passed"],
                        "v2_reason": e["v2_reason"],
                        "v2_all_failed_reasons": e["v2_all_failed_reasons"],
                        "v2_details": e["v2_details"],
                        "api_error": e["api_error"],
                        "trace": e["trace"],
                        "finish_payload": e["finish_payload"],
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )

    total_rollouts = len(rows)
    stats = {
        "input_files": args.input,
        "models": dict(models_seen),
        "temperatures": {str(k): v for k, v in temps_seen.items()},
        "total_tasks": tasks_total,
        "total_rollouts": total_rollouts,
        "api_errors": api_errors,
        "v1_pass_count": v1_pass_total,
        "v1_pass_rate": round(v1_pass_total / total_rollouts, 4),
        "v2_pass_count": v2_pass_total,
        "v2_pass_rate": round(v2_pass_total / total_rollouts, 4),
        "v2_lenient_allow_failed_writes_pass_count": v2_lenient_pass_total,
        "v2_lenient_allow_failed_writes_pass_rate": round(v2_lenient_pass_total / total_rollouts, 4),
        "v1_false_positives_caught_by_v2": v1_to_v2_leaks,
        "kept_after_dedupe_sft": len(kept_deduped),
        "dpo_pairs": len(dpo_pairs),
        "rejected_count": len(rejected_all),
        "per_model": {
            m: {
                "total": c["total"],
                "v1_pass": c["v1_pass"],
                "v2_pass": c["v2_pass"],
                "v2_pass_rate": round(c["v2_pass"] / c["total"], 4),
                "v1_leaks": c["v1_leaks"],
            }
            for m, c in sorted(per_model.items())
        },
        "task_signal_breakdown": {
            "tasks_with_at_least_1_pass_sft": tasks_with_pass,
            "tasks_with_both_pass_and_fail_dpo_rl": tasks_mixed,
            "tasks_all_pass": tasks_all_pass,
            "tasks_all_fail": tasks_all_fail,
        },
        "rejection_primary_reasons": dict(reject_reasons.most_common()),
        "rejection_all_failed_checks": dict(all_failed_checks.most_common()),
        "per_scenario": {
            sc: {
                "pass": c["pass"],
                "total": c["total"],
                "pass_rate": round(c["pass"] / c["total"], 4),
            }
            for sc, c in sorted(per_scenario.items())
        },
    }
    stats_path.write_text(json.dumps(stats, indent=2, ensure_ascii=False), encoding="utf-8")

    # Print clean summary
    print("=" * 78)
    print(f"CURATION SUMMARY ({args.input})")
    print("=" * 78)
    print(f"Models       : {stats['models']} | Temp: {stats['temperatures']}")
    print(f"Total        : {total_rollouts} rollouts across {tasks_total} tasks (API errors: {api_errors})")
    print(f"V1 PASS      : {v1_pass_total}/{total_rollouts} ({stats['v1_pass_rate']:.1%})")
    print(f"V2 PASS      : {v2_pass_total}/{total_rollouts} ({stats['v2_pass_rate']:.1%})  [strict: no failed write calls]")
    print(f"V2 Lenient   : {v2_lenient_pass_total}/{total_rollouts} ({stats['v2_lenient_allow_failed_writes_pass_rate']:.1%})  [if failed writes were allowed]")
    print(f"V1->V2 Leaks : {v1_to_v2_leaks} rollouts passed V1 but caught by V2")
    print(f"SFT (deduped): {len(kept_deduped)} trajectories -> {sft_path.relative_to(ROOT)}")
    print(f"DPO pairs    : {len(dpo_pairs)} pairs        -> {dpo_path.relative_to(ROOT)}")
    print(f"Rejected     : {len(rejected_all)} rollouts     -> {rej_path.relative_to(ROOT)}")
    print("-" * 78)
    print(
        f"Task signal  : >=1 PASS={tasks_with_pass}/{tasks_total} | "
        f"Mixed(PASS+FAIL)={tasks_mixed}/{tasks_total} | "
        f"All-PASS={tasks_all_pass} | All-FAIL={tasks_all_fail}"
    )
    print("Primary rejection reasons:")
    for reason, cnt in reject_reasons.most_common():
        print(f"  - {reason:<42} {cnt}")
    print("All failed checks (non-short-circuit):")
    for reason, cnt in all_failed_checks.most_common():
        print(f"  - {reason:<42} {cnt}")
    print("Per-scenario V2 pass rate:")
    for sc, info in stats["per_scenario"].items():
        print(f"  - {sc:<30} {info['pass']:2d}/{info['total']:<2d} ({info['pass_rate']:.1%})")
    print("=" * 78)


if __name__ == "__main__":
    main()
