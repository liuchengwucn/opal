"""Driver pure functions: cost estimate, serialization, audit hook, error record."""
import json
from pathlib import Path

import pytest

# driver needs the optional agent dependencies (pip install "opal[agent]")
pytest.importorskip("claude_agent_sdk")
anyio = pytest.importorskip("anyio")

from opal.harness import driver  # noqa: E402
from opal.harness.driver import (  # noqa: E402
    BUDGET_WARN_FRACTION, DEFAULT_RATES, estimate_usage_cost, make_audit_hook,
    serialize_message, should_warn_budget, should_warn_turns)


def test_estimate_usage_cost_dict():
    u = {"input_tokens": 1000, "output_tokens": 2000}
    assert estimate_usage_cost(u, DEFAULT_RATES) == pytest.approx(0.033)


def test_estimate_usage_cost_cache_fields():
    u = {"input_tokens": 0, "output_tokens": 0,
         "cache_read_input_tokens": 1_000_000, "cache_creation_input_tokens": 0}
    assert estimate_usage_cost(u, DEFAULT_RATES) == pytest.approx(0.3)


def test_estimate_usage_cost_missing():
    assert estimate_usage_cost(None, DEFAULT_RATES) is None
    assert estimate_usage_cost({}, DEFAULT_RATES) is None
    assert estimate_usage_cost(object(), DEFAULT_RATES) is None


def test_should_warn_budget_threshold():
    assert BUDGET_WARN_FRACTION == 0.8
    assert not should_warn_budget(0.79, 1.0, warned=False)   # below the threshold
    assert should_warn_budget(0.8, 1.0, warned=False)        # exactly 80% (inclusive)
    assert should_warn_budget(0.95, 1.0, warned=False)       # also fires past the threshold
    assert not should_warn_budget(0.95, 1.0, warned=True)    # only once


def test_should_warn_turns_threshold():
    assert not should_warn_turns(199, 250, warned=False)     # below 80%
    assert should_warn_turns(200, 250, warned=False)         # exactly 80% (inclusive)
    assert should_warn_turns(230, 250, warned=False)         # also fires past the threshold
    assert not should_warn_turns(230, 250, warned=True)      # only once
    assert not should_warn_turns(999, 0, warned=False)       # limit 0 = no warning


def test_serialize_message_sdk_dataclass():
    from claude_agent_sdk import AssistantMessage, TextBlock
    msg = AssistantMessage(content=[TextBlock(text="hi")], model="m")
    s = serialize_message(msg)
    assert s["type"] == "AssistantMessage"
    assert isinstance(s["data"], dict)
    assert s["data"]["model"] == "m"
    assert s["data"]["content"] == [{"text": "hi"}]


def test_serialize_message_fallback():
    class Weird:
        pass
    s = serialize_message(Weird())
    assert s["type"] == "Weird" and isinstance(s["data"], str)


def test_audit_hook_appends(tmp_path):
    path = tmp_path / "audit.jsonl"
    hook = make_audit_hook(path)

    async def go():
        await hook({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                    "tool_input": {"command": "ls"}}, "tu_1", None)
        await hook({"hook_event_name": "PostToolUse", "tool_name": "Bash",
                    "tool_input": {"command": "ls"}}, "tu_1", None)

    anyio.run(go)
    lines = [json.loads(x) for x in path.read_text().splitlines()]
    assert len(lines) == 2
    assert lines[0]["tool"] == "Bash" and lines[0]["event"] == "PreToolUse"


def test_main_writes_result_on_error(tmp_path, monkeypatch):
    # force run_episode to raise: the prompt file does not exist
    code = driver.main(["--prompt", str(tmp_path / "nope.md"),
                        "--work", str(tmp_path), "--out", str(tmp_path / "out"),
                        "--max-cost-usd", "1.0"])
    assert code == 1
    result = json.loads((tmp_path / "out" / "driver_result.json").read_text())
    assert result["stop_reason"] == "error"
