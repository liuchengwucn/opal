"""episode.json assembly + markdown summary. Schema version harness-1."""
import dataclasses
import json
from pathlib import Path

EPISODE_SCHEMA_VERSION = "harness-1"


def build_episode(cfg, episode_id: str, status: str, agent_result,
                  gate_result, reward, episode_dir: Path,
                  error: str = "", instance: dict | None = None) -> dict:
    out = episode_dir / "out"
    return {
        "episode_schema_version": EPISODE_SCHEMA_VERSION,
        "episode_id": episode_id,
        # Link back to the benchmark: only instance_id + the whitelisted agent_view
        # subset are recorded; human_ref never enters harness artifacts (the
        # evaluator joins it from the instances directory). None for the legacy
        # hand-written TOML path.
        "instance": instance,
        "status": status,          # clean_pass|tradeoff_pass|no_gain|fail|error
        "error": error,
        "config": dataclasses.asdict(cfg),
        "agent": dataclasses.asdict(agent_result) if agent_result else None,
        "gate": dataclasses.asdict(gate_result) if gate_result else None,
        "reward": dataclasses.asdict(reward) if reward else None,
        "artifacts": {
            "transcript": str(out / "transcript.jsonl"),
            "audit": str(out / "audit.jsonl"),
            "result_md": (str(out / "result.md")
                          if (out / "result.md").exists() else None),
        },
    }


def write_episode(episode: dict, episode_dir: Path) -> None:
    (episode_dir / "episode.json").write_text(
        json.dumps(episode, ensure_ascii=False, indent=1), encoding="utf-8")
    (episode_dir / "episode.md").write_text(render_markdown(episode),
                                            encoding="utf-8")


def render_markdown(ep: dict) -> str:
    lines = [f"# Episode {ep['episode_id']}",
             "",
             f"**Status: {ep['status'].upper()}**",
             ""]
    if ep.get("instance"):
        lines += [f"- instance: `{ep['instance']['instance_id']}`", ""]
    if ep.get("error"):
        lines += ["```", ep["error"][:2000], "```", ""]
    agent, gate = ep.get("agent"), ep.get("gate")
    if agent:
        lines += [f"- agent stop: {agent['stop_reason']}, "
                  f"cost ${agent['cost_usd']} (est. ${agent['est_cost_usd']}), "
                  f"turns {agent['num_turns']}"]
    if gate:
        lines += [f"- contract: {gate['contract_status']}"
                  f" ({len(gate['contract_violations'])} violations)"]
        dr = {k: v for k, v in gate.get("delta_R", {}).items() if v is not None}
        if dr:
            lines += ["- ΔR: " + ", ".join(f"{k}={v:+}" for k, v in dr.items())]
    reward = ep.get("reward")
    if reward:
        line = f"- reward: {reward['status']}"
        if reward.get("delta_primary") is not None:
            line += f" (Δ{reward['primary']} = {reward['delta_primary']:+})"
        lines += [line]
        if reward.get("side_regressions"):
            lines += ["- side regressions: " + ", ".join(
                f"{k}={v:+}" for k, v in sorted(reward["side_regressions"].items()))]
        if reward.get("reasons"):
            lines += ["- reasons: " + "; ".join(reward["reasons"])]
    # Agent-less episodes (opal evaluate) have no transcript: do not render a
    # dangling link
    transcript = (ep.get("artifacts") or {}).get("transcript")
    if transcript and (agent or Path(transcript).exists()):
        lines += ["", f"artifacts: `{transcript}`"]
    return "\n".join(lines) + "\n"
