"""episode.json/markdown assembly (schema harness-1, reward block)."""
import json

from opal.harness.config import HarnessConfig
from opal.harness.policy import RewardVerdict
from opal.harness.report import (EPISODE_SCHEMA_VERSION, build_episode,
                                 render_markdown, write_episode)


def _cfg():
    return HarnessConfig(
        name="t", source_kind="fixture", source_path="x",
        project_config="c.toml", objective="code_tokens",
        prompt_template="p", max_cost_usd=1.0)


def test_schema_version_bumped():
    assert EPISODE_SCHEMA_VERSION == "harness-1"


def test_roundtrip_with_reward(tmp_path):
    (tmp_path / "out").mkdir()
    reward = RewardVerdict(status="tradeoff_pass", primary="code_tokens",
                           delta_primary=-10,
                           side_regressions={"import_closure": 3},
                           reasons=["primary metric improved, with side regressions: import_closure=+3"])
    ep = build_episode(_cfg(), "ep1", "tradeoff_pass", None, None, reward,
                       tmp_path)
    write_episode(ep, tmp_path)
    loaded = json.loads((tmp_path / "episode.json").read_text())
    assert loaded["status"] == "tradeoff_pass"
    assert loaded["reward"]["side_regressions"] == {"import_closure": 3}
    md = render_markdown(loaded)
    assert "tradeoff_pass" in md and "Δcode_tokens = -10" in md
    assert "import_closure=+3" in md


def test_roundtrip_without_reward(tmp_path):
    (tmp_path / "out").mkdir()
    ep = build_episode(_cfg(), "ep2", "error", None, None, None, tmp_path,
                       error="boom")
    write_episode(ep, tmp_path)
    loaded = json.loads((tmp_path / "episode.json").read_text())
    assert loaded["reward"] is None and loaded["status"] == "error"
    assert "Episode ep2" in render_markdown(loaded)


def test_episode_instance_section(tmp_path):
    inst = {"instance_id": "P-a-code_tokens-module-aaaaaaaa-hbbbbbbbb",
            "agent_view": {"project": "P", "base_commit": "a" * 40}}
    ep = build_episode(_cfg(), "e1", "error", None, None, None,
                       tmp_path, instance=inst)
    assert ep["instance"] == inst
    ep2 = build_episode(_cfg(), "e1", "error", None, None, None,
                        tmp_path)
    assert ep2["instance"] is None


def test_episode_instance_markdown(tmp_path):
    inst = {"instance_id": "P-a-code_tokens-module-aaaaaaaa-hbbbbbbbb",
            "agent_view": {"project": "P", "base_commit": "a" * 40}}
    ep = build_episode(_cfg(), "e1", "error", None, None, None,
                       tmp_path, instance=inst)
    md = render_markdown(ep)
    assert "instance:" in md
    assert inst["instance_id"] in md

    ep2 = build_episode(_cfg(), "e1", "error", None, None, None, tmp_path)
    md2 = render_markdown(ep2)
    assert "instance:" not in md2


def test_markdown_no_dangling_transcript_link(tmp_path):
    (tmp_path / "out").mkdir()
    # agent-less (opal evaluate) episode, no transcript on disk: no artifacts line
    ep = build_episode(_cfg(), "e1", "fail", None, None, None, tmp_path)
    assert "artifacts:" not in render_markdown(ep)
    (tmp_path / "out" / "transcript.jsonl").write_text("")
    assert "transcript.jsonl" in render_markdown(ep)
