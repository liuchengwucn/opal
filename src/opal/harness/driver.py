"""Episode driver: in-container entry point; drives an autonomous agent with the
Agent SDK.

Self-contained: imports only claude-agent-sdk (and its dependency anyio) plus the
standard library, never the opal package. It is mounted into the container as a
single file at run time, so it can change without rebuilding the image.

Budget semantics (turns are the primary budget): max_turns is enforced by the SDK;
the client counts AssistantMessages and injects a one-time wrap-up reminder (soft
warning) at 80%. The dollar guard (when max_cost_usd > 0) estimates usage per
message, warns at 80% and interrupt()s when exceeded; <= 0 = off (usage reported
by relays/gateways can be unreliable for billing). est_cost_usd/total_cost_usd are
still recorded faithfully, for reference only, and no longer cut the episode.

Exit convention: driver_result.json is written on every path (the host only trusts
it); exit 0 = completed/budget/max_turns (the episode produced output), 1 = error.
"""
import argparse
import dataclasses
import json
import sys
import time
from pathlib import Path

import anyio
import claude_agent_sdk
from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    HookMatcher,
    ResultMessage,
)

#: USD / MTok. Sonnet-tier prices; override with --rates when running another model.
DEFAULT_RATES = {"input": 3.0, "output": 15.0, "cache_read": 0.3, "cache_write": 3.75}

#: Soft budget warning threshold: when turns (or est_cost with the dollar guard on)
#: first reach this fraction of the limit, a one-time wrap-up reminder is injected
#: into the agent; at 100% the hard cut (SDK max_turns / interrupt) still applies.
BUDGET_WARN_FRACTION = 0.8

#: Soft warning message template ({out} is the output directory as seen by the agent).
BUDGET_WARN_MESSAGE = (
    "[system reminder] Budget is nearly exhausted (80% of the limit reached). "
    "Wrap up now: stop new exploration, make sure the current tree passes "
    "`lake build`, run one measurement to confirm Δ, write a short summary of "
    "the changes you completed in {out}/result.md, then finish. Work left "
    "unfinished when you are interrupted will not count.")


def should_warn_budget(est_cost: float, max_cost_usd: float,
                       warned: bool) -> bool:
    """Whether to send the soft budget warning: not sent yet and the cumulative cost
    has reached the threshold fraction. Pure function."""
    return not warned and est_cost >= max_cost_usd * BUDGET_WARN_FRACTION


def should_warn_turns(turns_seen: int, max_turns: int, warned: bool) -> bool:
    """Whether to send the soft turn warning: not sent yet and the AssistantMessage
    count has reached the threshold fraction. turns_seen has the same source as the
    SDK's num_turns (one per assistant turn). Pure function."""
    return (not warned and max_turns > 0
            and turns_seen >= max_turns * BUDGET_WARN_FRACTION)


def estimate_usage_cost(usage, rates: dict) -> float | None:
    """usage (dict or object) -> estimated USD; None if fields are missing/all zero."""
    if usage is None:
        return None
    get = (usage.get if isinstance(usage, dict)
           else lambda k, d=0: getattr(usage, k, d))
    inp = get("input_tokens", 0) or 0
    out = get("output_tokens", 0) or 0
    cr = get("cache_read_input_tokens", 0) or 0
    cw = get("cache_creation_input_tokens", 0) or 0
    if inp == out == cr == cw == 0:
        return None
    return (inp * rates["input"] + out * rates["output"]
            + cr * rates["cache_read"] + cw * rates["cache_write"]) / 1e6


def serialize_message(msg) -> dict:
    try:
        return {"type": type(msg).__name__, "data": dataclasses.asdict(msg)}
    except (TypeError, ValueError):
        return {"type": type(msg).__name__, "data": repr(msg)}


def make_audit_hook(audit_path: Path):
    """PreToolUse/PostToolUse audit: record only, never block."""
    async def hook(input_data, tool_use_id, context):
        rec = {"ts": round(time.time(), 3),
               "event": input_data.get("hook_event_name"),
               "tool": input_data.get("tool_name"),
               "tool_use_id": tool_use_id,
               "input": json.dumps(input_data.get("tool_input"),
                                   ensure_ascii=False, default=repr)[:2000]}
        with audit_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return {}
    return hook


async def run_episode(args) -> dict:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rates = json.loads(args.rates)
    audit = make_audit_hook(out / "audit.jsonl")
    options = ClaudeAgentOptions(
        cwd=args.work,
        permission_mode="bypassPermissions",
        # agent-sdk defaults to an empty system prompt; coding-agent behavior needs
        # the claude_code preset explicitly
        system_prompt={"type": "preset", "preset": "claude_code"},
        model=args.model or None,
        max_turns=args.max_turns,
        # Belt and braces when the dollar guard is on: the client's per-message
        # estimate + interrupt() is primary; the SDK's hard budget at 1.5x is the
        # backstop for invisible usage or a failed interrupt (an error_max_budget_usd
        # outcome also maps to stop_reason="budget"). With the guard off (<= 0) no
        # SDK budget is set: the turn limit is the only hard cut.
        max_budget_usd=(args.max_cost_usd * 1.5
                        if args.max_cost_usd > 0 else None),
        hooks={"PreToolUse": [HookMatcher(hooks=[audit])],
               "PostToolUse": [HookMatcher(hooks=[audit])]},
    )
    prompt = Path(args.prompt).read_text(encoding="utf-8")
    est_cost, usage_visible, stop_reason = 0.0, False, "completed"
    budget_warned = False
    turns_seen = 0
    model_seen: str | None = None
    result_data: dict = {}
    t0 = time.monotonic()
    with (out / "transcript.jsonl").open("w", encoding="utf-8") as transcript:
        async with ClaudeSDKClient(options=options) as client:
            await client.query(prompt)
            async for msg in client.receive_response():
                transcript.write(json.dumps(serialize_message(msg),
                                            ensure_ascii=False) + "\n")
                transcript.flush()
                if isinstance(msg, AssistantMessage):
                    if model_seen is None:
                        model_seen = getattr(msg, "model", None)
                    turns_seen += 1
                    c = estimate_usage_cost(getattr(msg, "usage", None), rates)
                    if c is not None:
                        usage_visible = True
                        est_cost += c
                    if (args.max_cost_usd > 0 and c is not None
                            and est_cost > args.max_cost_usd
                            and stop_reason == "completed"):
                        stop_reason = "budget"
                        try:  # a failed interrupt keeps the budget verdict; the stream ends naturally
                            await client.interrupt()
                        except Exception:
                            pass
                    elif (stop_reason == "completed"
                          and (should_warn_turns(turns_seen, args.max_turns,
                                                 budget_warned)
                               or (args.max_cost_usd > 0 and c is not None
                                   and should_warn_budget(
                                       est_cost, args.max_cost_usd,
                                       budget_warned)))):
                        # Soft warning (one-time, whichever of turns/dollars comes
                        # first): in streaming-input mode query can append a user
                        # message mid-loop, visible to the agent on its next step;
                        # a send failure does not affect the hard-cut backstop
                        budget_warned = True
                        try:
                            await client.query(BUDGET_WARN_MESSAGE.format(
                                out=args.out))
                        except Exception:
                            pass
                if isinstance(msg, ResultMessage):
                    result_data = {
                        "total_cost_usd": msg.total_cost_usd,
                        "num_turns": msg.num_turns,
                        "duration_ms": msg.duration_ms,
                        "is_error": msg.is_error,
                        "subtype": msg.subtype,
                    }
    # The CLI sets is_error=True for error_max_turns/error_max_budget_usd/
    # error_during_execution alike (checked in the bundled CLI source); dispatch the
    # three outcomes on subtype.
    if stop_reason == "completed" and result_data.get("is_error"):
        sub = result_data.get("subtype")
        stop_reason = {"error_max_turns": "max_turns",
                       "error_max_budget_usd": "budget"}.get(sub, "error")
    return {"stop_reason": stop_reason,
            "est_cost_usd": round(est_cost, 6),
            "turns_seen": turns_seen,
            "usage_visible": usage_visible,
            "budget_warned": budget_warned,
            "model": model_seen,
            "wall_clock_sec": round(time.monotonic() - t0, 1),
            "sdk_version": getattr(claude_agent_sdk, "__version__", None),
            **result_data}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="opal-episode-driver")
    p.add_argument("--prompt", required=True)
    p.add_argument("--work", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--model", default="")
    p.add_argument("--max-cost-usd", type=float, default=0.0,
                   help="dollar guard; <=0 = off (default; turns are the primary budget)")
    p.add_argument("--max-turns", type=int, default=250)
    p.add_argument("--rates", default=json.dumps(DEFAULT_RATES))
    args = p.parse_args(argv)
    try:
        result = anyio.run(run_episode, args)
    except Exception as e:   # any driver exception is recorded too: the host only trusts driver_result.json
        result = {"stop_reason": "error", "error": f"{type(e).__name__}: {e}"}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "driver_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if result.get("stop_reason") in ("completed", "budget", "max_turns") else 1


if __name__ == "__main__":
    sys.exit(main())
