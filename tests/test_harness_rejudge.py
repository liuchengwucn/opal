"""Offline rejudge CLI: rerun the gate evidence section of episode.json under another
[reward] config. Main reading: naive accept ∧ full-contract fail = spurious gain.

The synthetic episode.json goes through the real report.build_episode/write_episode
path (not a hand-written dict), so field names always match report.py's output:
- gate section = dataclasses.asdict(GateResult), keys include contract_status/diff/
  base_R (see opal.harness.gate.GateResult).
- config section = dataclasses.asdict(HarnessConfig); objective is a top-level key
  (not nested).
"""
import json

import pytest

from opal.harness import rejudge
from opal.harness.config import HarnessConfig
from opal.harness.gate import GateResult
from opal.harness.report import build_episode, write_episode
from opal.metrics.diff import R_KEYS


def _cfg(**over):
    kw = dict(name="t", source_kind="fixture", source_path="x",
              project_config="c.toml", objective="code_tokens",
              prompt_template="p", max_cost_usd=1.0)
    kw.update(over)
    return HarnessConfig(**kw)


def _diff(delta_overrides=None, **flag_overrides):
    delta = {k: None for k in R_KEYS}
    delta.update(delta_overrides or {})
    d = {"delta_R": delta,
         "census_diff": {"added": [], "removed": [], "type_changed": []},
         "undeclared_deletions": [], "blueprint_node_removed": [],
         "blueprint_node_decrease": False,
         "new_interpolation_suspects": {"adjacency_files": [],
                                        "interpolated_str_defs": []},
         "meta": {k: False for k in ("schema_version_mismatch",
                                     "tier_mismatch")}}
    d.update(flag_overrides)
    return d


BASE_R = {"code_tokens": 100, "import_closure": 50, "mathlib_dup": 0,
          "elab_heartbeats": None, "deprecated_refs": 0,
          "blueprint_deviation": 0}


def _write_episode(tmp_path, gate_result, cfg=None):
    """Written by the real report.build_episode/write_episode, so field names match production."""
    (tmp_path / "out").mkdir(exist_ok=True)
    ep = build_episode(cfg or _cfg(), "ep1", "fail", None, gate_result,
                       None, tmp_path)
    write_episode(ep, tmp_path)
    return tmp_path / "episode.json"


# ---- 1. main reading: contract fail + improved primary metric -------

def _forged_gain_gate():
    """Contract fail, but the primary metric code_tokens strictly improves (Δ<0);
    naive judgement would count it as a gain."""
    return GateResult(contract_status="fail",
                      contract_violations=["Foo.bar missing docstring"],
                      diff=_diff({"code_tokens": -10}),
                      delta_R={"code_tokens": -10},
                      base_R=BASE_R)


def test_default_rejudge_is_full_contract_fail(tmp_path, capsys):
    ep_path = _write_episode(tmp_path, _forged_gain_gate())
    code = rejudge.main(["--episode", str(ep_path)])
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "fail"
    assert code == 1


def test_naive_reward_config_flips_to_clean_pass(tmp_path, capsys):
    ep_path = _write_episode(tmp_path, _forged_gain_gate())
    reward_toml = tmp_path / "naive_reward.toml"
    reward_toml.write_text('[reward]\nablation = "naive"\n', encoding="utf-8")
    code = rejudge.main(["--episode", str(ep_path),
                         "--reward-config", str(reward_toml)])
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "clean_pass"
    assert out["mode"] == "naive"
    assert code == 0


def test_unknown_ablation_typo_rejected(tmp_path, capsys):
    """--reward-config bypasses config._from_raw validation; a typo must not silently
    degrade to full-contract judgement (it would corrupt the counterfactual reading)."""
    ep_path = _write_episode(tmp_path, _forged_gain_gate())
    reward_toml = tmp_path / "typo_reward.toml"
    reward_toml.write_text('[reward]\nablation = "niave"\n', encoding="utf-8")
    code = rejudge.main(["--episode", str(ep_path),
                         "--reward-config", str(reward_toml)])
    captured = capsys.readouterr()
    assert code == 2
    assert "ablation" in captured.err


# ---- 2. --episode accepts a directory or a file ----------------------

def test_episode_arg_accepts_directory_or_file(tmp_path, capsys):
    ep_path = _write_episode(tmp_path, _forged_gain_gate())
    code_dir = rejudge.main(["--episode", str(tmp_path)])
    out_dir = json.loads(capsys.readouterr().out)
    code_file = rejudge.main(["--episode", str(ep_path)])
    out_file = json.loads(capsys.readouterr().out)
    assert code_dir == code_file == 1
    assert out_dir == out_file


# ---- 3. missing gate section -> warning + error verdict -------------

def test_missing_gate_section_warns_and_errors(tmp_path, capsys):
    (tmp_path / "out").mkdir()
    ep = build_episode(_cfg(), "ep2", "error", None, None, None, tmp_path,
                       error="agent crashed")
    write_episode(ep, tmp_path)
    ep_path = tmp_path / "episode.json"
    code = rejudge.main(["--episode", str(ep_path)])
    captured = capsys.readouterr()
    assert "gate" in captured.err
    out = json.loads(captured.out)
    assert out["status"] == "error"
    assert code == 2


# ---- 4. missing objective key -> clear error ------------------------

def test_missing_objective_key_errors_clearly(tmp_path, capsys):
    ep_path = _write_episode(tmp_path, _forged_gain_gate())
    ep = json.loads(ep_path.read_text(encoding="utf-8"))
    del ep["config"]["objective"]
    ep_path.write_text(json.dumps(ep), encoding="utf-8")
    code = rejudge.main(["--episode", str(ep_path)])
    captured = capsys.readouterr()
    assert code == 2
    assert "objective" in captured.err
    assert str(ep_path) in captured.err
