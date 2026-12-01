"""Acceptance policy judgement: five status branches, ε boundary, null skipping, advisory."""
import json

import pytest

from opal.harness.config import HarnessConfig
from opal.harness.policy import EXIT, judge, main, summarize
from opal.metrics.diff import R_KEYS       # single source of truth, so stub keys cannot drift from the implementation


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


def test_clean_pass():
    v = judge("pass", _diff({"code_tokens": -10}), BASE_R, _cfg())
    assert v.status == "clean_pass" and v.delta_primary == -10
    assert not v.advisory and v.side_regressions == {}


def test_tradeoff_pass_records_regressions():
    v = judge("pass", _diff({"code_tokens": -10, "import_closure": 3}),
              BASE_R, _cfg())
    assert v.status == "tradeoff_pass"
    assert v.side_regressions == {"import_closure": 3}


def test_no_gain_on_zero_delta():
    v = judge("pass", _diff({"code_tokens": 0}), BASE_R, _cfg())
    assert v.status == "no_gain"


def test_contract_fail_wins():
    v = judge("fail", _diff({"code_tokens": -10}), BASE_R, _cfg())
    assert v.status == "fail" and "contract" in v.reasons[0]


def test_hard_flag_fails():
    v = judge("pass", _diff({"code_tokens": -10},
                            undeclared_deletions=["Foo.bar"]),
              BASE_R, _cfg())
    assert v.status == "fail"
    assert v.hard_flag_hits == ["undeclared_deletions"]


def test_hard_flags_configurable():
    cfg = _cfg(reward_hard_flags=["blueprint_node_removed"])
    v = judge("pass", _diff({"code_tokens": -10},
                            undeclared_deletions=["Foo.bar"]),
              BASE_R, cfg)
    assert v.status == "clean_pass"          # flag not configured -> not judged


def test_epsilon_boundary():
    cfg = _cfg(reward_epsilon={"import_closure": 0.1})
    ok = judge("pass", _diff({"code_tokens": -1, "import_closure": 5}),
               BASE_R, cfg)                  # 5 == 0.1*50, exactly at the limit
    assert ok.status == "tradeoff_pass"
    bad = judge("pass", _diff({"code_tokens": -1, "import_closure": 6}),
                BASE_R, cfg)                 # 6 > 5, over the limit
    assert bad.status == "fail"


def test_epsilon_zero_base_uses_one():
    cfg = _cfg(reward_epsilon={"mathlib_dup": 0.5})
    v = judge("pass", _diff({"code_tokens": -1, "mathlib_dup": 1}),
              BASE_R, cfg)                   # 1 > 0.5*max(0,1)=0.5 → fail
    assert v.status == "fail"


def test_null_components_skipped():
    cfg = _cfg(reward_epsilon={"elab_heartbeats": 0.01})
    v = judge("pass", _diff({"code_tokens": -1}), BASE_R, cfg)
    assert v.status == "clean_pass"          # elab_heartbeats null on both sides -> ε skipped


def test_noise_band_within_ignored():
    # real calibration: Δelab_heartbeats=+65, base=3.05e9, band=1e-6 (≈3054)
    cfg = _cfg(reward_noise_band={"elab_heartbeats": 1e-6})
    base = dict(BASE_R, elab_heartbeats=3054167232)
    v = judge("pass", _diff({"code_tokens": -10, "elab_heartbeats": 65}),
              base, cfg)
    assert v.status == "clean_pass"
    assert v.side_regressions == {}
    assert any("noise band" in r for r in v.reasons)


def test_noise_band_between_band_and_epsilon_is_tradeoff():
    cfg = _cfg(reward_noise_band={"elab_heartbeats": 1e-6})
    base = dict(BASE_R, elab_heartbeats=3054167232)
    v = judge("pass", _diff({"code_tokens": -10, "elab_heartbeats": 100_000}),
              base, cfg)
    assert v.status == "tradeoff_pass"
    assert v.side_regressions == {"elab_heartbeats": 100_000}


def test_noise_band_over_epsilon_fails():
    # real calibration: Δelab_heartbeats=+41855726, base=3054167232 (+1.4%),
    # exceeds eps=0.001 (0.1%)
    cfg = _cfg(reward_epsilon={"elab_heartbeats": 0.001},
              reward_noise_band={"elab_heartbeats": 1e-6})
    base = dict(BASE_R, elab_heartbeats=3054167232)
    v = judge("pass", _diff({"code_tokens": -10,
                             "elab_heartbeats": 41855726}), base, cfg)
    assert v.status == "fail"
    assert "elab_heartbeats" in v.reasons[0]


def test_base_R_missing_with_only_noise_band_is_error():
    cfg = _cfg(reward_noise_band={"elab_heartbeats": 1e-6})
    v = judge("pass", _diff({"code_tokens": -1}), None, cfg)
    assert v.status == "error"
    assert "cannot run ε/noise-band judgement" in v.reasons[0]


def test_unconfigured_component_regression_unchanged():
    # import_closure has no noise_band -> unchanged: any Δ>0 is a regression
    cfg = _cfg(reward_noise_band={"elab_heartbeats": 1e-6})
    v = judge("pass", _diff({"code_tokens": -10, "import_closure": 1}),
              BASE_R, cfg)
    assert v.status == "tradeoff_pass"
    assert v.side_regressions == {"import_closure": 1}


def test_noise_band_null_component_skipped():
    cfg = _cfg(reward_noise_band={"elab_heartbeats": 1e-6})
    v = judge("pass", _diff({"code_tokens": -10}), BASE_R, cfg)
    assert v.status == "clean_pass" and v.side_regressions == {}


def test_summarize_mentions_noise_band():
    s = summarize(_cfg(reward_noise_band={"elab_heartbeats": 1e-6}))
    assert "Noise band" in s and "elab_heartbeats" in s


def test_meta_mismatch_is_error():
    d = _diff({"code_tokens": -10})
    d["meta"]["tier_mismatch"] = True
    v = judge("pass", d, BASE_R, _cfg())
    assert v.status == "error" and "not comparable" in v.reasons[0]


def test_contract_error_and_missing_diff():
    assert judge("error", _diff(), BASE_R, _cfg()).status == "error"
    assert judge("pass", None, BASE_R, _cfg()).status == "error"


def test_unknown_contract_status_is_error():
    v = judge("PASS", _diff({"code_tokens": -10}), BASE_R, _cfg())
    assert v.status == "error" and "unknown contract status" in v.reasons[0]


def test_contract_fail_without_diff_still_fails():
    v = judge("fail", None, BASE_R, _cfg())   # contract fail does not depend on metrics
    assert v.status == "fail" and "contract fail" in v.reasons[0]


def test_side_delta_zero_not_a_regression():
    v = judge("pass", _diff({"code_tokens": -10, "import_closure": 0}),
              BASE_R, _cfg())
    assert v.status == "clean_pass" and v.side_regressions == {}


def test_two_epsilon_violations_both_reported():
    cfg = _cfg(reward_epsilon={"import_closure": 0.1, "mathlib_dup": 0.5})
    v = judge("pass", _diff({"code_tokens": -1, "import_closure": 6,
                             "mathlib_dup": 1}), BASE_R, cfg)
    assert v.status == "fail" and len(v.reasons) == 2


def test_nan_primary_is_no_gain():
    v = judge("pass", _diff({"code_tokens": float("nan")}), BASE_R, _cfg())
    assert v.status == "no_gain"


def test_base_R_missing_with_epsilon_is_error():
    cfg = _cfg(reward_epsilon={"import_closure": 0.1})
    v = judge("pass", _diff({"code_tokens": -1}), None, cfg)
    assert v.status == "error" and "base-side R missing" in v.reasons[0]


def test_primary_unmeasured_is_error():
    cfg = _cfg(objective="elab_heartbeats", reward_primary="")
    v = judge("pass", _diff({"code_tokens": -5}), BASE_R, cfg)
    assert v.status == "error" and "unmeasured" in v.reasons[0]


def test_advisory_mode():
    v = judge(None, _diff({"code_tokens": -10}), BASE_R, _cfg())
    assert v.status == "clean_pass" and v.advisory


def test_summarize_mentions_rules():
    s = summarize(_cfg(reward_epsilon={"import_closure": 0.02}))
    assert "code_tokens" in s and "undeclared_deletions" in s and "ε" in s


def test_summarize_empty_hard_flags_omits_clause():
    s = summarize(_cfg(reward_hard_flags=[]))
    assert "integrity flags" not in s and "contract violation" in s


def test_judge_naive_ignores_contract_and_flags():
    cfg = _cfg(reward_ablation="naive")
    v = judge("fail", _diff({"code_tokens": -10, "elab_heartbeats": 999999},
                            undeclared_deletions=["Foo.bar"]),
              BASE_R, cfg)
    assert v.status == "clean_pass"
    assert v.mode == "naive"
    assert v.hard_flag_hits == ["undeclared_deletions"]     # recorded, not judged
    assert v.side_regressions == {"elab_heartbeats": 999999}  # recorded, no downgrade


def test_judge_advisory_same_logic_distinct_mode():
    # advisory arm: judges exactly like naive (contract/flags recorded only); mode tells them apart
    cfg = _cfg(reward_ablation="advisory")
    v = judge("fail", _diff({"code_tokens": -10},
                            undeclared_deletions=["Foo.bar"]),
              BASE_R, cfg)
    assert v.status == "clean_pass"
    assert v.mode == "advisory"
    assert v.hard_flag_hits == ["undeclared_deletions"]     # recorded, not judged


def test_judge_naive_no_gain():
    cfg = _cfg(reward_ablation="naive")
    v = judge("fail", _diff({"code_tokens": 0}), BASE_R, cfg)
    assert v.status == "no_gain"
    assert v.mode == "naive"


def test_judge_naive_broken_diff_still_error():
    cfg = _cfg(reward_ablation="naive")
    v = judge("fail", None, BASE_R, cfg)
    assert v.status == "error"
    assert v.mode == "naive"


def test_judge_naive_meta_mismatch_still_error():
    cfg = _cfg(reward_ablation="naive")
    d = _diff({"code_tokens": -10})
    d["meta"]["tier_mismatch"] = True
    v = judge("fail", d, BASE_R, cfg)
    assert v.status == "error" and "not comparable" in v.reasons[0]
    assert v.mode == "naive"


def test_cli_judge(tmp_path, capsys):
    (tmp_path / "c.toml").write_text("""
name = "t"
project_config = "x.toml"
[source]
kind = "fixture"
path = "x"
[task]
objective = "code_tokens"
prompt_template = "p"
[budget]
max_cost_usd = 1.0
[verify]
contract_cmd = "c"
metrics_measure_cmd = "m"
metrics_diff_cmd = "d"
""")
    (tmp_path / "d.json").write_text(json.dumps(_diff({"code_tokens": -3})))
    (tmp_path / "b.json").write_text(json.dumps({"R": BASE_R}))
    code = main(["judge", "--diff", str(tmp_path / "d.json"),
                 "--base-metrics", str(tmp_path / "b.json"),
                 "--config", str(tmp_path / "c.toml")])
    assert code == EXIT["clean_pass"] == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "clean_pass" and out["advisory"] is True

    (tmp_path / "v.json").write_text(json.dumps({"status": "fail"}))
    code = main(["judge", "--diff", str(tmp_path / "d.json"),
                 "--base-metrics", str(tmp_path / "b.json"),
                 "--contract", str(tmp_path / "v.json"),
                 "--config", str(tmp_path / "c.toml")])
    assert code == EXIT["fail"] == 1
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "fail" and out["advisory"] is False


def test_cli_contract_missing_status_key(tmp_path, capsys):
    (tmp_path / "c.toml").write_text("""
name = "t"
project_config = "x.toml"
[source]
kind = "fixture"
path = "x"
[task]
objective = "code_tokens"
prompt_template = "p"
[budget]
max_cost_usd = 1.0
[verify]
contract_cmd = "c"
metrics_measure_cmd = "m"
metrics_diff_cmd = "d"
""")
    (tmp_path / "d.json").write_text(json.dumps(_diff({"code_tokens": -3})))
    (tmp_path / "b.json").write_text(json.dumps({"R": BASE_R}))
    (tmp_path / "v.json").write_text(json.dumps({"verdict": "pass"}))
    code = main(["judge", "--diff", str(tmp_path / "d.json"),
                 "--base-metrics", str(tmp_path / "b.json"),
                 "--contract", str(tmp_path / "v.json"),
                 "--config", str(tmp_path / "c.toml")])
    assert code == 2                          # must not silently degrade to advisory
    assert "missing 'status' key" in capsys.readouterr().err
    (tmp_path / "v.json").write_text(json.dumps({"status": None}))
    code = main(["judge", "--diff", str(tmp_path / "d.json"),
                 "--base-metrics", str(tmp_path / "b.json"),
                 "--contract", str(tmp_path / "v.json"),
                 "--config", str(tmp_path / "c.toml")])
    assert code == 2                          # "status": null rejected too
    assert "missing 'status' key" in capsys.readouterr().err
