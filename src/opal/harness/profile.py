"""Runner profile (per-machine TOML) merged with a benchmark instance.

A profile only carries machine/runtime fields (sandbox/verify/rates/timeouts/
prompt mapping/cache_dir); task-semantic fields (objective/budget/scope_hint/
project_config) come from the TaskInstance. The merged raw dict goes through
config._from_raw, so all load-time validation is reused for free.
"""
import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from opal.harness.config import HarnessConfig, _from_raw

#: Default cache root (HF snapshot cache, fallback git clones, ...).
DEFAULT_CACHE_DIR = "~/.cache/opal"


@dataclass
class Profile:
    cache_dir: Path
    keep_checkout: bool            # keep checkout/ after the episode (default true)
    max_cost_usd_cap: float | None  # batch safety valve: min() with instance.budget_usd
    prompts: dict[str, str]        # objective -> prompt template path (repo-relative)
    heavy_projects: tuple[str, ...]  # run-batch global mutex class for high-memory
                                     # repos (at most 1 concurrent episode; empty = off)
    raw: dict                      # the whole profile TOML (including private keys such
                                    # as cache_dir/prompts); build_instance_raw only passes
                                    # through the six machine sections
                                    # (task/budget/agent/sandbox/verify/reward)
    project_slots: dict[str, int] = field(default_factory=dict)
                                    # run-batch concurrent slots per project, default 1 =
                                    # mutually exclusive; raising it relies on atomic
                                    # cache writes


def load_profile(path: Path | str) -> Profile:
    raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    for key in ("prompts", "verify"):
        if key not in raw:
            raise ValueError(f"profile is missing required key/section: {key}")
    prompts = dict(raw["prompts"])
    if not prompts:
        raise ValueError("profile [prompts] is empty: need at least one "
                         "objective -> template path entry")
    if "declared_deletions" in raw.get("task", {}):
        # Declared legitimate deletions are per-instance semantics (always empty for
        # mined instances); a profile-level value would silently allow deletions for
        # every instance. Configuration error, caught at load time
        raise ValueError("profile [task] must not contain declared_deletions "
                         "(per-instance semantics)")
    cap = raw.get("max_cost_usd_cap")
    heavy = raw.get("heavy_projects", [])
    if not (isinstance(heavy, list)
            and all(isinstance(x, str) for x in heavy)):
        raise ValueError("profile heavy_projects must be a list of strings")
    slots = raw.get("project_slots", {})
    if not (isinstance(slots, dict)
            and all(isinstance(k, str) and isinstance(v, int)
                    and not isinstance(v, bool) and v >= 1
                    for k, v in slots.items())):
        raise ValueError("profile project_slots must be a {project: positive int} table")
    return Profile(cache_dir=Path(raw.get("cache_dir", DEFAULT_CACHE_DIR)).expanduser(),
                   keep_checkout=bool(raw.get("keep_checkout", True)),
                   max_cost_usd_cap=float(cap) if cap is not None else None,
                   prompts=prompts, heavy_projects=tuple(heavy), raw=raw,
                   project_slots=dict(slots))


def build_instance_raw(view: dict, name: str, profile: Profile,
                       source_dir: str) -> dict:
    """agent_view ⊕ profile -> raw dict in load_config shape.

    Takes only the agent_view() dict: with no TaskInstance in the signature,
    human_ref structurally cannot reach HarnessConfig or anything downstream
    (prompt/dump/episode artifacts). The caller supplies source_dir: the host
    path for host-side materialization, the sandbox-view path for the dump used
    by the in-sandbox policy self-check.
    """
    objs = view["objectives"]
    if len(objs) != 1:
        raise ValueError(f"multi-objective instances are not supported (objectives={objs})")
    obj = objs[0]
    if obj not in profile.prompts:
        raise ValueError(f"profile [prompts] has no mapping for objective: {obj}")
    cost = float(view["budget_usd"])
    if profile.max_cost_usd_cap is not None:
        cost = min(cost, profile.max_cost_usd_cap)
    return {
        "name": name,
        "project_config": view["config"],
        "source": {"kind": "dir", "path": source_dir},
        "task": {**profile.raw.get("task", {}),
                 "objective": obj, "prompt_template": profile.prompts[obj]},
        "budget": {**profile.raw.get("budget", {}), "max_cost_usd": cost},
        "agent": profile.raw.get("agent", {}),
        "sandbox": profile.raw.get("sandbox", {}),
        "verify": profile.raw["verify"],
        "reward": profile.raw.get("reward", {}),
    }


def build_instance_config(view: dict, name: str, profile: Profile,
                          source_dir: Path) -> HarnessConfig:
    return _from_raw(build_instance_raw(view, name, profile, str(source_dir)))


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        # ensure_ascii=False: non-ASCII characters pass through literally (valid
        # UTF-8 in a TOML basic string); control characters, quotes and backslashes
        # are still escaped. ensure_ascii=True would emit surrogate pairs
        # \uXXXX\uYYYY for non-BMP characters (e.g. emoji), which TOML rejects
        # (\uXXXX must be a Unicode scalar value): tomllib.loads would raise
        # TOMLDecodeError when the dumped config is reloaded inside the sandbox,
        # i.e. after the budget has been spent
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    raise TypeError(f"cannot serialize as a TOML value: {type(v).__name__}")


def dump_config_toml(raw: dict) -> str:
    """raw dict -> TOML text (the stdlib has no writer; the raw shape is constrained
    by build_instance_raw: scalars / string lists / one level of nested dicts such as
    budget.rates and reward.epsilon). The in-sandbox policy self-check needs to
    load_config a harness config, and run-instance has no TOML on disk, so it is
    dumped from here."""
    lines = [f"{k} = {_toml_value(v)}" for k, v in raw.items()
             if not isinstance(v, dict)]
    for sect, body in raw.items():
        if not isinstance(body, dict):
            continue
        lines += ["", f"[{sect}]"]
        lines += [f"{k} = {_toml_value(v)}" for k, v in body.items()
                  if not isinstance(v, dict)]
        for k, v in body.items():
            if isinstance(v, dict):
                lines += ["", f"[{sect}.{k}]"]
                lines += [f"{kk} = {_toml_value(vv)}" for kk, vv in v.items()]
    return "\n".join(lines) + "\n"
