"""Metrics-layer config: reuses configs/<project>.toml (same source as the contract layer) plus an optional [metrics] section."""
import tomllib
from dataclasses import dataclass
from pathlib import Path

from opal.contract.config import ProjectConfig, load_config
from opal.frontend.leanblueprint import DEFAULT_STMT_ENVS


@dataclass
class MetricsConfig:
    project: ProjectConfig
    perf_events: str = "instructions:u"
    blueprint_stmt_envs: tuple[str, ...] = DEFAULT_STMT_ENVS
    elab_jobs: int | None = None          # None = min(cpu, 12), resolved inside elabside
    elab_timeout_sec: int = 1800          # timeout for heavy elaboration of a single module


def load_metrics_config(path: Path | str) -> MetricsConfig:
    project = load_config(path)
    raw = tomllib.loads(Path(path).read_text(encoding="utf-8")).get("metrics", {})
    return MetricsConfig(
        project=project,
        perf_events=str(raw.get("perf_events", "instructions:u")),
        blueprint_stmt_envs=tuple(
            raw.get("blueprint_stmt_envs", DEFAULT_STMT_ENVS)),
        elab_jobs=(int(raw["elab_jobs"]) if "elab_jobs" in raw else None),
        elab_timeout_sec=int(raw.get("elab_timeout_sec", 1800)),
    )
