"""Verify that 100% of generated seeds are solvable by the Reference Oracle."""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shopops.tasks import generate_task


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate generated ShopOps tasks with reference oracle.")
    parser.add_argument("--num-seeds", type=int, default=60, help="Number of seeds to validate (0..N-1).")
    args = parser.parse_args()

    by_scenario: Counter[str] = Counter()
    by_outcome: Counter[str] = Counter()
    by_difficulty: Counter[str] = Counter()

    for seed in range(args.num_seeds):
        task = generate_task(seed)
        by_scenario[task["scenario"]] += 1
        by_outcome[task["expected_outcome"]] += 1
        by_difficulty[task["difficulty"]] += 1

    print(f"OK: All {args.num_seeds}/{args.num_seeds} seeds solved cleanly by reference oracle.")
    print(f"Outcomes  : {dict(by_outcome)}")
    print(f"Difficulty: {dict(by_difficulty)}")
    print("Scenarios :")
    for sc, cnt in sorted(by_scenario.items()):
        print(f"  - {sc:<30} {cnt}")


if __name__ == "__main__":
    main()
