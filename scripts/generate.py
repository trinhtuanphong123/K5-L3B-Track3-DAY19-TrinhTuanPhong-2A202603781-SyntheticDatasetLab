"""Generate multi-turn agent trajectories in ShopOpsEnv using an OpenAI-compatible LLM API."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from openai import APIError, AuthenticationError, BadRequestError, NotFoundError, OpenAI, PermissionDeniedError, RateLimitError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shopops.env import POLICY_TEXT, TOOL_SCHEMAS, ShopOpsEnv
from shopops.tasks import generate_task
from shopops.verifier import verify_v1, verify_v2

GOOGLE_AI_STUDIO_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


def build_client(model_override: str | None) -> tuple[OpenAI, str, str]:
    """Create OpenAI-compatible client from .env (prefers GEMINI_API_KEY)."""
    load_dotenv(ROOT / ".env")

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    openrouter_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    openai_key = os.getenv("OPENAI_API_KEY", "").strip()

    if gemini_key:
        model = model_override or os.getenv("MODEL_NAME", "gemini-3.5-flash-lite").strip()
        client = OpenAI(api_key=gemini_key, base_url=GOOGLE_AI_STUDIO_BASE_URL)
        return client, model, "google_ai_studio"

    if openrouter_key:
        model = model_override or os.getenv("MODEL_NAME", "qwen/qwen-2.5-7b-instruct").strip()
        client = OpenAI(api_key=openrouter_key, base_url=OPENROUTER_BASE_URL)
        return client, model, "openrouter"

    if openai_key:
        model = model_override or os.getenv("MODEL_NAME", "gpt-4o-mini").strip()
        client = OpenAI(api_key=openai_key)
        return client, model, "openai"

    raise RuntimeError(
        "No API key found in .env. Please set GEMINI_API_KEY (Google AI Studio), "
        "OPENROUTER_API_KEY, or OPENAI_API_KEY in .env."
    )


def call_with_retry(
    client: OpenAI,
    model: str,
    messages: list[dict[str, Any]],
    temperature: float,
    max_retries: int = 5,
) -> Any:
    delay = 2.0
    for attempt in range(1, max_retries + 1):
        try:
            return client.chat.completions.create(
                model=model,
                messages=messages,
                tools=TOOL_SCHEMAS,
                tool_choice="auto",
                temperature=temperature,
            )
        except (RateLimitError, APIError) as exc:
            status = getattr(exc, "status_code", None)
            if attempt == max_retries or (status is not None and status not in (429, 500, 502, 503, 504)):
                raise
            time.sleep(delay)
            delay = min(delay * 2.0, 30.0)
    raise RuntimeError("Unreachable retry loop exit.")


def run_episode(
    client: OpenAI,
    model: str,
    task: dict[str, Any],
    temperature: float,
    max_steps: int,
) -> dict[str, Any]:
    env = ShopOpsEnv(max_steps=max_steps)
    env.reset(task)

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": POLICY_TEXT},
        {"role": "user", "content": task["user_message"]},
    ]
    api_messages: list[dict[str, Any]] = list(messages)

    api_error: str | None = None
    text_only_turns = 0
    max_turns = max_steps + 2

    for _ in range(max_turns):
        if env.done:
            break
        try:
            resp = call_with_retry(client, model, api_messages, temperature)
        except (AuthenticationError, PermissionDeniedError, NotFoundError, BadRequestError) as exc:
            body = getattr(exc, "body", None)
            print(f"\n[FATAL API ERROR] {type(exc).__name__}: {exc}\nBody: {body}", file=sys.stderr)
            raise
        except Exception as exc:
            api_error = f"{type(exc).__name__}: {exc}"
            break

        choice = resp.choices[0]
        msg = choice.message
        tool_calls = msg.tool_calls or []

        if not tool_calls:
            assistant_text = msg.content or ""
            messages.append({"role": "assistant", "content": assistant_text})
            api_messages.append(msg.model_dump(exclude_none=True))
            text_only_turns += 1
            if text_only_turns >= 2:
                break
            nudge = {
                "role": "user",
                "content": "Please use the provided tools to inspect/update records and call `finish` when done.",
            }
            messages.append(nudge)
            api_messages.append(nudge)
            continue

        # Preserve full provider fields (e.g. Gemini 3.x thought_signature in extra_content) for API turns
        api_messages.append(msg.model_dump(exclude_none=True))

        # Record clean assistant message with tool_calls in standard OpenAI schema for dataset export
        serialized_calls = []
        for tc in tool_calls:
            serialized_calls.append(
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments or "{}",
                    },
                }
            )
        messages.append(
            {
                "role": "assistant",
                "content": msg.content or "",
                "tool_calls": serialized_calls,
            }
        )

        # Execute each tool call against ShopOpsEnv
        for tc in tool_calls:
            fn_name = tc.function.name
            raw_args = tc.function.arguments or "{}"
            try:
                parsed_args = json.loads(raw_args)
                if not isinstance(parsed_args, dict):
                    parsed_args = {}
            except json.JSONDecodeError:
                parsed_args = {}

            obs = env.step(fn_name, parsed_args)
            tool_msg = {
                "role": "tool",
                "tool_call_id": tc.id,
                "name": fn_name,
                "content": json.dumps(obs, ensure_ascii=False),
            }
            messages.append(tool_msg)
            api_messages.append(tool_msg)
            if env.done:
                break

    final_db = env.snapshot()
    trace = env.export_trace()
    v1 = verify_v1(task, final_db, trace, env.finish_payload)
    v2 = verify_v2(task, final_db, trace, env.finish_payload)

    return {
        "task_id": task["task_id"],
        "seed": task["seed"],
        "scenario": task["scenario"],
        "difficulty": task["difficulty"],
        "expected_outcome": task["expected_outcome"],
        "expected_reason_code": task["expected_reason_code"],
        "messages": messages,
        "trace": trace,
        "finish_payload": env.finish_payload,
        "final_db": final_db,
        "api_error": api_error,
        "v1": v1.to_dict(),
        "v2": v2.to_dict(),
    }


def load_completed_keys(path: Path) -> set[tuple[int, int]]:
    done: set[tuple[int, int]] = set()
    if not path.exists():
        return done
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            done.add((int(row["seed"]), int(row["rollout_idx"])))
    return done


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate ShopOpsEnv trajectories via LLM API.")
    parser.add_argument("--start-seed", type=int, default=0)
    parser.add_argument("--num-tasks", type=int, default=10)
    parser.add_argument("--k", type=int, default=3, help="Rollouts per task.")
    parser.add_argument("--model", type=str, default=None, help="Override model name.")
    parser.add_argument("--temperature", type=float, default=0.7)
    parser.add_argument("--max-steps", type=int, default=12)
    parser.add_argument("--sleep", type=float, default=0.5, help="Delay (seconds) between rollouts.")
    parser.add_argument("--output", type=str, default="data/pilot_raw.jsonl")
    parser.add_argument("--resume", action="store_true", help="Skip already generated (seed, rollout_idx).")
    args = parser.parse_args()

    client, model, provider = build_client(args.model)
    out_path = ROOT / args.output
    out_path.parent.mkdir(parents=True, exist_ok=True)

    completed = load_completed_keys(out_path) if args.resume else set()
    if not args.resume and out_path.exists():
        out_path.unlink()

    total_planned = args.num_tasks * args.k
    print(f"Provider: {provider} | Model: {model} | Temp: {args.temperature}")
    print(f"Seeds: {args.start_seed}..{args.start_seed + args.num_tasks - 1} ({args.num_tasks} tasks x {args.k} = {total_planned} rollouts)")
    if completed:
        print(f"Resuming: skipping {len(completed)} already completed rollouts.")

    v2_pass = 0
    v1_pass = 0
    ran = 0
    errors = 0

    with out_path.open("a", encoding="utf-8") as fout:
        for seed in range(args.start_seed, args.start_seed + args.num_tasks):
            task = generate_task(seed)
            for rollout_idx in range(args.k):
                if (seed, rollout_idx) in completed:
                    continue
                ep = run_episode(client, model, task, args.temperature, args.max_steps)
                ep["rollout_idx"] = rollout_idx
                ep["model"] = model
                ep["provider"] = provider
                ep["temperature"] = args.temperature
                ep["timestamp"] = datetime.now(timezone.utc).isoformat()

                fout.write(json.dumps(ep, ensure_ascii=False) + "\n")
                fout.flush()

                ran += 1
                if ep["api_error"]:
                    errors += 1
                if ep["v1"]["passed"]:
                    v1_pass += 1
                if ep["v2"]["passed"]:
                    v2_pass += 1

                status_str = "PASS" if ep["v2"]["passed"] else f"FAIL({ep['v2']['reason']})"
                leak_note = " [V1 LEAK!]" if (ep["v1"]["passed"] and not ep["v2"]["passed"]) else ""
                print(
                    f"  [{ran:3d}/{total_planned}] seed={seed:03d} r={rollout_idx} "
                    f"({task['scenario']:<27}) steps={len(ep['trace']):2d} -> {status_str}{leak_note}",
                    flush=True,
                )
                if args.sleep > 0:
                    time.sleep(args.sleep)

    if ran > 0:
        print("-" * 90)
        print(
            f"Done: {ran} rollouts | API errors: {errors} | "
            f"V1 pass: {v1_pass}/{ran} ({v1_pass/ran:.1%}) | "
            f"V2 pass: {v2_pass}/{ran} ({v2_pass/ran:.1%})"
        )
        print(f"Saved raw trajectories to {out_path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
