"""Offline rejudge: take the gate evidence section of episode.json and rerun
policy.judge under a different [reward] config. Main use: the counterfactual result
of a naive episode under full-contract judgement; naive accept ∧ full-contract
fail = spurious gain.
"""
import argparse
import dataclasses
import json
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

from opal.harness import policy
from opal.harness.config import DEFAULT_HARD_FLAGS


def build_cfg(objective: str, reward: dict) -> SimpleNamespace:
    """[reward] dict -> duck-typed cfg consumable by judge (judge falls back via getattr)."""
    return SimpleNamespace(
        objective=objective,
        reward_primary=reward.get("primary", ""),
        reward_hard_flags=list(reward.get("hard_flags", DEFAULT_HARD_FLAGS)),
        reward_epsilon={k: float(v)
                        for k, v in reward.get("epsilon", {}).items()},
        reward_noise_band={k: float(v)
                           for k, v in reward.get("noise_band", {}).items()},
        reward_ablation=reward.get("ablation"),
    )


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="opal-harness-rejudge")
    p.add_argument("--episode", required=True, help="episode directory or episode.json")
    p.add_argument("--reward-config", default=None,
                   help="TOML with a [reward] section; default = full-contract judgement")
    args = p.parse_args(argv)
    ep_path = Path(args.episode)
    if ep_path.is_dir():
        ep_path = ep_path / "episode.json"
    ep = json.loads(ep_path.read_text(encoding="utf-8"))
    gate = ep.get("gate")
    if gate is None:
        print(f"warning: episode.json has no gate section: {ep_path}", file=sys.stderr)
        gate = {}
    reward = {}
    if args.reward_config:
        reward = tomllib.loads(Path(args.reward_config).read_text(
            encoding="utf-8")).get("reward", {})
    # --reward-config bypasses config._from_raw validation; a typo (e.g. "niave")
    # would silently degrade to full-contract judgement and corrupt the
    # counterfactual reading, so the same guard is applied here.
    if reward.get("ablation") not in (None, "naive", "advisory"):
        print(f"unknown reward.ablation value: {reward.get('ablation')!r}"
              f" (choices: naive, advisory)", file=sys.stderr)
        return 2
    # config.objective: build_episode puts dataclasses.asdict(cfg) wholesale into
    # episode["config"], and HarnessConfig.objective is a top-level key (not nested).
    try:
        objective = ep["config"]["objective"]
    except (KeyError, TypeError):
        print(f"episode.json has no config.objective key (cannot determine the "
              f"primary metric), path: {ep_path}", file=sys.stderr)
        return 2
    v = policy.judge(gate.get("contract_status"), gate.get("diff"),
                     gate.get("base_R"), build_cfg(objective, reward))
    print(json.dumps(dataclasses.asdict(v), ensure_ascii=False, indent=1))
    return policy.EXIT.get(v.status, 2)


if __name__ == "__main__":
    sys.exit(main())
