"""AgentAdapter: host-side agent wrapper. Only ClaudeSDKAdapter exists; other agents
(e.g. a CodexAdapter wrapping a `codex exec` subprocess) would implement the run()
signature of this file."""
import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from opal.harness.config import HarnessConfig

DRIVER_SRC = Path(__file__).parent / "driver.py"


@dataclass
class AgentRunResult:
    stop_reason: str            # completed | budget | max_turns | timeout | error
    cost_usd: float | None      # authoritative cost (ResultMessage)
    est_cost_usd: float | None  # driver's streaming estimate
    num_turns: int | None
    usage_visible: bool | None
    sdk_version: str | None
    model: str | None
    sandbox_exit: int
    output_tail: str


class ClaudeSDKAdapter:
    def __init__(self, cfg: HarnessConfig):
        self.cfg = cfg

    def run(self, sandbox, episode_dir: Path) -> AgentRunResult:
        shutil.copy2(DRIVER_SRC, episode_dir / "driver.py")
        root = sandbox.episode_root()
        cmd = ["python3", f"{root}/driver.py",
               "--prompt", f"{root}/prompt.md",
               "--work", f"{root}/work",
               "--out", f"{root}/out",
               "--max-cost-usd", str(self.cfg.max_cost_usd),
               "--max-turns", str(self.cfg.max_turns)]
        if self.cfg.model:
            cmd += ["--model", self.cfg.model]
        if self.cfg.rates:      # empty = driver's built-in sonnet prices; flag omitted
            cmd += ["--rates", json.dumps(self.cfg.rates)]
        res = sandbox.run(cmd, {"PYTHONPATH": sandbox.opal_src_root()},
                          self.cfg.wall_clock_sec)
        dr_path = episode_dir / "out" / "driver_result.json"
        try:
            dr = json.loads(dr_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            dr = {}                 # missing/half-written (common on timeout) -> empty dict
        if res.timed_out:
            stop = "timeout"        # wall-clock backstop fired; driver_result may be incomplete
        else:
            stop = dr.get("stop_reason", "error")
        return AgentRunResult(
            stop_reason=stop,
            cost_usd=dr.get("total_cost_usd"),
            est_cost_usd=dr.get("est_cost_usd"),
            num_turns=dr.get("num_turns"),
            usage_visible=dr.get("usage_visible"),
            sdk_version=dr.get("sdk_version"),
            model=dr.get("model"),
            sandbox_exit=res.exit_code,
            output_tail=res.output_tail)


def make_adapter(cfg: HarnessConfig):
    if cfg.agent_kind == "claude-sdk":
        return ClaudeSDKAdapter(cfg)
    raise ValueError(f"unknown agent kind: {cfg.agent_kind} (only claude-sdk is implemented)")
