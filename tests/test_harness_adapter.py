"""adapter: stub driver + DirSandbox; checks command assembly and result parsing."""
import json
import textwrap
from pathlib import Path

import pytest

from opal.harness import adapter as adapter_mod
from opal.harness.adapter import AgentRunResult, ClaudeSDKAdapter, make_adapter
from opal.harness.config import HarnessConfig
from opal.harness.sandbox import DirSandbox

STUB = textwrap.dedent("""\
    import argparse, json, pathlib, sys
    p = argparse.ArgumentParser()
    for a in ("--prompt", "--work", "--out", "--model"):
        p.add_argument(a, default="")
    p.add_argument("--max-cost-usd", type=float)
    p.add_argument("--max-turns", type=int, default=150)
    p.add_argument("--rates", default="")
    args = p.parse_args()
    out = pathlib.Path(args.out); out.mkdir(parents=True, exist_ok=True)
    (out / "driver_result.json").write_text(json.dumps({
        "stop_reason": "completed", "total_cost_usd": 0.5, "est_cost_usd": 0.4,
        "num_turns": 7, "usage_visible": True, "sdk_version": "stub",
        "model": "stub-model"}))
    sys.exit(0)
""")


def _cfg(**over):
    base = dict(name="t", source_kind="fixture", source_path="x",
                project_config="proj.toml",
                objective="code_tokens", prompt_template="p",
                max_cost_usd=1.0, wall_clock_sec=60,
                contract_cmd="c", metrics_measure_cmd="m",
                metrics_diff_cmd="d")
    base.update(over)
    return HarnessConfig(**base)


@pytest.fixture
def episode(tmp_path, monkeypatch):
    (tmp_path / "work").mkdir()
    (tmp_path / "prompt.md").write_text("task")
    stub = tmp_path / "stub_driver.py"
    stub.write_text(STUB)
    monkeypatch.setattr(adapter_mod, "DRIVER_SRC", stub)
    return tmp_path


def test_run_parses_driver_result(episode, tmp_path):
    r = ClaudeSDKAdapter(_cfg()).run(DirSandbox(episode, tmp_path), episode)
    assert r.stop_reason == "completed"
    assert r.cost_usd == 0.5 and r.num_turns == 7
    assert r.model == "stub-model"
    assert r.sandbox_exit == 0
    assert (episode / "driver.py").exists()   # driver copied into the episode directory


def test_run_missing_result_is_error(episode, tmp_path, monkeypatch):
    bad = episode / "bad_driver.py"
    bad.write_text("import sys; sys.exit(1)")   # never writes driver_result.json
    monkeypatch.setattr(adapter_mod, "DRIVER_SRC", bad)
    r = ClaudeSDKAdapter(_cfg()).run(DirSandbox(episode, tmp_path), episode)
    assert r.stop_reason == "error" and r.sandbox_exit == 1


def test_run_timeout(episode, tmp_path, monkeypatch):
    slow = episode / "slow_driver.py"
    slow.write_text("import time; time.sleep(10)")
    monkeypatch.setattr(adapter_mod, "DRIVER_SRC", slow)
    r = ClaudeSDKAdapter(_cfg(wall_clock_sec=1)).run(DirSandbox(episode, tmp_path), episode)
    assert r.stop_reason == "timeout"


def test_run_corrupt_result_is_error(episode, tmp_path, monkeypatch):
    half = episode / "half_driver.py"
    half.write_text(textwrap.dedent("""\
        import pathlib, sys
        out = pathlib.Path(sys.argv[sys.argv.index("--out") + 1])
        out.mkdir(parents=True, exist_ok=True)
        (out / "driver_result.json").write_text('{"stop_reason": "comp')  # half-written
    """))
    monkeypatch.setattr(adapter_mod, "DRIVER_SRC", half)
    r = ClaudeSDKAdapter(_cfg()).run(DirSandbox(episode, tmp_path), episode)
    assert r.stop_reason == "error" and r.cost_usd is None


def test_model_flag_in_cmd(episode, tmp_path):
    captured = {}

    class SpySandbox(DirSandbox):
        def run(self, cmd, extra_env, timeout_sec):
            captured["cmd"] = cmd
            return super().run(cmd, extra_env, timeout_sec)

    ClaudeSDKAdapter(_cfg(model="claude-x")).run(SpySandbox(episode, tmp_path), episode)
    i = captured["cmd"].index("--model")
    assert captured["cmd"][i + 1] == "claude-x"

    ClaudeSDKAdapter(_cfg()).run(SpySandbox(episode, tmp_path), episode)
    assert "--model" not in captured["cmd"]   # empty model: flag omitted


def test_rates_flag_in_cmd(episode, tmp_path):
    captured = {}

    class SpySandbox(DirSandbox):
        def run(self, cmd, extra_env, timeout_sec):
            captured["cmd"] = cmd
            return super().run(cmd, extra_env, timeout_sec)

    rates = {"input": 1.0, "output": 5.0, "cache_read": 0.1, "cache_write": 1.25}
    ClaudeSDKAdapter(_cfg(rates=rates)).run(SpySandbox(episode, tmp_path), episode)
    i = captured["cmd"].index("--rates")
    assert json.loads(captured["cmd"][i + 1]) == rates

    ClaudeSDKAdapter(_cfg()).run(SpySandbox(episode, tmp_path), episode)
    assert "--rates" not in captured["cmd"]   # empty rates: flag omitted


def test_make_adapter_dispatch():
    assert isinstance(make_adapter(_cfg()), ClaudeSDKAdapter)
    with pytest.raises(ValueError):
        make_adapter(_cfg(agent_kind="codex"))
