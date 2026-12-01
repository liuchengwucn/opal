"""Orchestration e2e (no docker, no real agent): after a stub driver modifies work/,
gate + policy must produce a verdict."""
import json
import string
import sys
from pathlib import Path

import pytest

# tests/ is a package with __init__.py, so pytest's default prepend mode puts the repo
# root (not tests/ itself) on sys.path; harness_stubs is a bare module inside tests/
sys.path.insert(0, str(Path(__file__).parent))
from harness_stubs import FAKE_CONTRACT, FAKE_METRICS, IDLE_DRIVER, STUB_DRIVER
from opal.harness import adapter as adapter_mod
from opal.harness.cli import main


@pytest.fixture
def repo(tmp_path, monkeypatch):
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "A.lean").write_text("def a := 1\ndef b := 2\n")   # 8 tokens
    (tmp_path / "fake_contract.py").write_text(FAKE_CONTRACT)
    (tmp_path / "fake_metrics.py").write_text(FAKE_METRICS)
    stub = tmp_path / "stub_driver.py"
    stub.write_text(STUB_DRIVER)
    monkeypatch.setattr(adapter_mod, "DRIVER_SRC", stub)
    prompt = tmp_path / "prompt_template.md"
    prompt.write_text("goal $baseline_tokens $baseline_json $measure_cmd "
                      "$diff_cmd $policy_cmd\n$policy_summary\n"
                      "$$$max_cost_usd $wall_clock_min $out_dir $scope_hint\n"
                      "$env_tier_section")
    conf = tmp_path / "task.toml"
    conf.write_text(f"""
name = "e2e"
project_config = "proj.toml"
[source]
kind = "fixture"
path = "fixture"
[task]
objective = "code_tokens"
prompt_template = "prompt_template.md"
[budget]
max_cost_usd = 1.0
wall_clock_sec = 60
[sandbox]
provider = "dir"
[verify]
tier = "fast"
contract_cmd = "{{python}} {tmp_path}/fake_contract.py check --config x --base {{base}} --patch {{patch}} --out-dir {{out}}"
metrics_measure_cmd = "{{python}} {tmp_path}/fake_metrics.py measure --config {{project_config}} --checkout {{target}} --tier {{tier}} --out {{out}} --cache-dir {{cache}}"
metrics_diff_cmd = "{{python}} {tmp_path}/fake_metrics.py diff {{base}} {{patch}} --out {{out}}"
""")
    (tmp_path / "proj.toml").write_text("")   # fake metrics never reads it; placeholder
    return tmp_path, conf


def test_episode_end_to_end_clean_pass(repo, capsys):
    tmp_path, conf = repo
    code = main(["run", "--config", str(conf), "--episode-id", "t1",
                 "--out-root", str(tmp_path / "data"), "--repo-root", str(tmp_path)])
    out = capsys.readouterr().out
    for phase in ("prepare:", "agent:", "gate:"):    # progress markers before long phases
        assert phase in out
    assert code == 0
    ep_dir = tmp_path / "data" / "e2e-t1"
    ep = json.loads((ep_dir / "episode.json").read_text())
    assert ep["status"] == "clean_pass"
    assert ep["episode_schema_version"] == "harness-1"
    assert ep["agent"]["stop_reason"] == "completed"
    assert ep["gate"]["delta_R"]["code_tokens"] == -4     # the stub driver deleted a line
    assert ep["reward"]["delta_primary"] == -4
    assert ep["reward"]["side_regressions"] == {}
    prompt = (ep_dir / "prompt.md").read_text()
    assert prompt.startswith("goal 8 ")
    assert "opal.metrics.cli measure" in prompt           # agent commands are real CLI calls
    assert "opal.harness.policy judge" in prompt
    assert "Primary metric `code_tokens`" in prompt      # policy_summary rendered
    assert "$1 1 " in prompt                              # $$ escape + budget numbers rendered
    assert "baseline_env_metrics.json" not in prompt      # switch off: no env section
    assert "Pick your own entry point anywhere in the repo." in prompt  # default scope_hint
    assert (ep_dir / "episode.md").exists()
    # baseline and the gate base share the cross-episode cache (same rev, same directory)
    base_args = json.loads((ep_dir / "baseline_metrics.json.args").read_text())
    assert base_args["rev"] and base_args["rev"].startswith("tree-")
    assert "data/harness/cache/proj-" in base_args["cache"].replace("\\", "/")
    # intel artifact written; the fixture proj.toml is empty -> degraded path
    # (advisory only, the episode does not die)
    report = json.loads((ep_dir / "token_report.json").read_text())
    assert report["schema_version"] == "token-report-1"
    assert report["unmapped_anchors"] == []
    assert not (ep_dir / "baseline_env_metrics.json").exists()   # switch off: not generated


def _enable_env_baseline(conf):
    conf.write_text(conf.read_text().replace(
        "[task]", "[task]\nagent_env_baseline = true"))


def test_prepare_env_baseline_generated(repo):
    tmp_path, conf = repo
    _enable_env_baseline(conf)
    code = main(["run", "--config", str(conf), "--episode-id", "e1",
                 "--out-root", str(tmp_path / "data"), "--repo-root", str(tmp_path)])
    assert code == 0
    ep_dir = tmp_path / "data" / "e2e-e1"
    env_base = json.loads((ep_dir / "baseline_env_metrics.json").read_text())
    assert env_base["meta"]["tier"] == "env"          # a different tier from the fast baseline
    args = json.loads(
        (ep_dir / "baseline_env_metrics.json.args").read_text())
    assert args["rev"] and args["rev"].startswith("tree-")
    assert "data/harness/cache/proj-" in args["cache"].replace("\\", "/")
    # dual baselines: the fast baseline still exists, at agent_tier
    fast = json.loads((ep_dir / "baseline_metrics.json").read_text())
    assert fast["meta"]["tier"] == "fast"
    prompt = (ep_dir / "prompt.md").read_text()
    assert "--tier env --out /tmp/me.json" in prompt              # env-tier measure command
    assert f"{ep_dir}/baseline_env_metrics.json /tmp/me.json" in prompt   # env baseline diff
    assert ("policy judge --diff /tmp/de.json "
            f"--base-metrics {ep_dir}/baseline_env_metrics.json") in prompt


def test_prepare_env_baseline_failure_is_loud(repo):
    tmp_path, conf = repo
    _enable_env_baseline(conf)
    (tmp_path / "fail_env").touch()                   # FAKE_METRICS env-tier failure switch
    code = main(["run", "--config", str(conf), "--episode-id", "e2",
                 "--out-root", str(tmp_path / "data"), "--repo-root", str(tmp_path)])
    assert code == 2
    ep = json.loads((tmp_path / "data" / "e2e-e2" / "episode.json").read_text())
    assert ep["status"] == "error"
    assert "env baseline measurement failed" in ep["error"]
    assert ep["agent"] is None                        # fail fast: no agent money spent


def test_prepare_env_baseline_docker_runner_shape(tmp_path, monkeypatch):
    """With verify_provider=docker the env baseline is measured in a throwaway
    container: episode_dir mounted at /verify, shared cache at /shared_cache, no
    credential env; the fast baseline still runs directly on the host."""
    import os
    from opal.harness.cli import prepare_episode
    from opal.harness.config import HarnessConfig
    from opal.harness.sandbox import DirSandbox
    from tests.test_harness_gate_docker import FAKE_DOCKER
    for d in ("src", "lean", "configs", "fixture"):
        (tmp_path / d).mkdir()
    (tmp_path / "fixture" / "A.lean").write_text("def a := 1\n")
    (tmp_path / "src" / "fake_metrics.py").write_text(FAKE_METRICS)
    (tmp_path / "configs" / "x.toml").write_text("")   # hashed for the shared cache key
    (tmp_path / "p.md").write_text("tokens=$baseline_tokens")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "docker"
    fake.write_text(FAKE_DOCKER)
    fake.chmod(0o755)
    log = tmp_path / "docker_argv.jsonl"
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_DOCKER_LOG", str(log))
    cfg = HarnessConfig(
        name="t", source_kind="fixture", source_path="fixture",
        project_config="configs/x.toml", objective="code_tokens",
        prompt_template="p.md", max_cost_usd=1.0,
        agent_env_baseline=True, tier="env",
        verify_provider="docker", verify_image="opal-harness:test",
        contract_cmd="unused",
        # The script token is an absolute host path: usable when run directly on
        # the host; the fake docker passes unmapped tokens through and really runs
        # them, landing on the same path (same trick as the gate docker tests)
        metrics_measure_cmd=(f"{{python}} {tmp_path}/src/fake_metrics.py measure"
                             " --config x --checkout {target} --tier {tier}"
                             " --out {out} --cache-dir {cache}"),
        metrics_diff_cmd="unused")
    ep_dir = tmp_path / "ep"
    ep_dir.mkdir()
    prepare_episode(cfg, tmp_path, ep_dir, DirSandbox(ep_dir, tmp_path),
                    "task.toml")
    entries = [json.loads(l) for l in log.read_text().splitlines()]
    assert len(entries) == 1 and entries[0][0] == "run"   # only the env baseline is containerized
    r = entries[0]
    mounts = [r[i + 1] for i, a in enumerate(r) if a == "-v"]
    assert f"{ep_dir}:/verify" in mounts                  # episode_dir mounted rw at /verify
    from opal.harness.gate import shared_cache_dir
    shared = shared_cache_dir(cfg, tmp_path)
    assert f"{shared}:/shared_cache" in mounts            # shared cache (trusted base side)
    envs = [r[i + 1] for i, a in enumerate(r) if a == "-e"]
    assert sorted(envs) == ["HOME=/verify/home",
                            "PYTHONPATH=/opt/opal/src"]   # no credentials injected
    assert r[r.index("--checkout") + 1] == "/verify/base"
    assert r[r.index("--out") + 1] == "/verify/baseline_env_metrics.json"
    assert r[r.index("--cache-dir") + 1] == "/shared_cache"
    assert r[r.index("--rev") + 1].startswith("tree-")
    assert json.loads((ep_dir / "baseline_env_metrics.json").read_text()
                      )["meta"]["tier"] == "env"


def test_prepare_env_baseline_harvests_packages_cache(tmp_path):
    """After a successful env baseline, prepare harvests the packages cache from the
    trusted base (the agent has not started: the earliest trusted point); the payload
    is a plain copy that shares no inodes with the episode tree. base is later
    mounted rw into the agent sandbox, so hard links would expose the cache itself
    to agent writes."""
    from opal.harness.cli import prepare_episode
    from opal.harness.config import HarnessConfig
    from opal.harness.gate import packages_cache_dir, tree_rev
    from opal.harness.sandbox import DirSandbox
    src = tmp_path / "checkout"
    (src / ".lake" / "packages" / "dep").mkdir(parents=True)
    (src / ".lake" / "packages" / "dep" / "D.olean").write_text("dep built")
    (src / "A.lean").write_text("def a := 1\n")
    (tmp_path / "fake_metrics.py").write_text(FAKE_METRICS)
    (tmp_path / "p.md").write_text("tokens=$baseline_tokens")
    (tmp_path / "proj.toml").write_text("")
    cfg = HarnessConfig(
        name="t", source_kind="dir", source_path=str(src),
        project_config="proj.toml", objective="code_tokens",
        prompt_template="p.md", max_cost_usd=1.0,
        agent_env_baseline=True, tier="env", contract_cmd="unused",
        metrics_measure_cmd=(f"{{python}} {tmp_path}/fake_metrics.py measure"
                             " --config {project_config} --checkout {target}"
                             " --tier {tier} --out {out} --cache-dir {cache}"),
        metrics_diff_cmd="unused")
    ep_dir = tmp_path / "ep"
    ep_dir.mkdir()
    prepare_episode(cfg, tmp_path, ep_dir, DirSandbox(ep_dir, tmp_path),
                    "task.toml")
    payload = packages_cache_dir(cfg, tmp_path, tree_rev(ep_dir / "base"))
    assert (payload / "dep" / "D.olean").read_text() == "dep built"
    assert (payload / "dep" / "D.olean").stat().st_ino != \
        (ep_dir / "base" / ".lake" / "packages" / "dep"
         / "D.olean").stat().st_ino


@pytest.mark.parametrize("name", [
    "golf_code_tokens.md", "dedup_mathlib_dup.md",
    "fixlinks_blueprint_deviation.md", "trim_import_closure.md",
    "migrate_deprecated_refs.md", "perf_elab_heartbeats.md"])
def test_real_prompt_template_identifiers_pinned(name):
    """The variables of the real templates must be a subset of prepare_episode's
    substitute kwargs (guards against drift)."""
    tmpl = (Path(__file__).resolve().parent.parent / "src" / "opal" / "harness"
            / "prompts" / name).read_text(encoding="utf-8")
    ids = set(string.Template(tmpl).get_identifiers())
    assert ids <= {
        "baseline_tokens", "baseline_json", "measure_cmd", "diff_cmd",
        "policy_cmd", "policy_summary", "max_cost_usd", "max_turns",
        "wall_clock_min", "out_dir", "token_report_table",
        "token_report_json", "env_tier_section", "scope_hint",
        "advisory_notice", "scope_notice"}
    # Advisory-ablation injection point: every normal template must have
    # $advisory_notice (empty string otherwise, byte-identical)
    assert "advisory_notice" in ids
    # Theorem-level injection point: every normal template must have $scope_notice
    # (empty string for repo-level scope, byte-identical)
    assert "scope_notice" in ids


def test_profiles_map_all_bench_objectives():
    """The default and ablation profiles must map all six R components in
    [prompts], and the template files must exist."""
    import tomllib
    from opal.metrics.diff import R_KEYS
    root = Path(__file__).resolve().parent.parent
    profiles = [root / "configs" / "profiles" / "default.toml",
                *sorted((root / "configs" / "profiles" / "ablations").glob("*.toml"))]
    assert len(profiles) == 7
    for prof in profiles:
        raw = tomllib.loads(prof.read_text(encoding="utf-8"))
        prompts = raw["prompts"]
        assert set(prompts) >= set(R_KEYS), prof
        for p in prompts.values():
            assert (root / p).is_file(), p


def _set_objective(conf, obj):
    conf.write_text(conf.read_text().replace(
        'objective = "code_tokens"', f'objective = "{obj}"'))


def test_env_objective_baseline_from_env_tier(repo):
    """Env-only component: $baseline_tokens comes from the env baseline (the fast
    baseline has null for that component)."""
    tmp_path, conf = repo
    _enable_env_baseline(conf)
    _set_objective(conf, "elab_heartbeats")
    main(["run", "--config", str(conf), "--episode-id", "hb1",
          "--out-root", str(tmp_path / "data"), "--repo-root", str(tmp_path)])
    prompt = (tmp_path / "data" / "e2e-hb1" / "prompt.md").read_text()
    assert prompt.startswith("goal 1000 ")          # stub env tier: elab=1000
    assert not (tmp_path / "data" / "e2e-hb1"
                / "declared_deletions.txt").exists()   # no exemption file unless dedup


def test_dedup_objective_declared_deletions_selfjudge(repo):
    """mathlib_dup: prepare writes the exemption list (from the env baseline
    breakdown), and the env diff self-check command passes it, so the self-check
    uses the same rule as the gate."""
    tmp_path, conf = repo
    _enable_env_baseline(conf)
    _set_objective(conf, "mathlib_dup")
    main(["run", "--config", str(conf), "--episode-id", "dd1",
          "--out-root", str(tmp_path / "data"), "--repo-root", str(tmp_path)])
    ep_dir = tmp_path / "data" / "e2e-dd1"
    dd = (ep_dir / "declared_deletions.txt").read_text()
    assert set(dd.split()) == {"Mini.dupA", "Mini.dupB"}
    assert f"--declared-deletions {ep_dir}/declared_deletions.txt" in (
        ep_dir / "prompt.md").read_text()


def test_env_objective_without_env_baseline_fails_loud(repo):
    """Env-only component without agent_env_baseline: fail loudly before spending
    money."""
    tmp_path, conf = repo
    _set_objective(conf, "elab_heartbeats")
    code = main(["run", "--config", str(conf), "--episode-id", "hb2",
                 "--out-root", str(tmp_path / "data"), "--repo-root", str(tmp_path)])
    assert code == 2
    ep = json.loads((tmp_path / "data" / "e2e-hb2" / "episode.json").read_text())
    assert ep["status"] == "error"
    assert "baseline lacks the primary metric elab_heartbeats" in ep["error"]
    assert ep["agent"] is None                        # fail fast: no agent money spent


def test_episode_no_gain_when_agent_idle(repo, monkeypatch):
    tmp_path, conf = repo
    idle = tmp_path / "idle_driver.py"
    idle.write_text(IDLE_DRIVER)
    monkeypatch.setattr(adapter_mod, "DRIVER_SRC", idle)
    code = main(["run", "--config", str(conf), "--episode-id", "t5",
                 "--out-root", str(tmp_path / "data"), "--repo-root", str(tmp_path)])
    assert code == 1                                      # an empty pass is not a success
    ep = json.loads((tmp_path / "data" / "e2e-t5" / "episode.json").read_text())
    assert ep["status"] == "no_gain"
    assert ep["gate"]["contract_status"] == "pass"


def test_episode_json_written_on_gate_error(repo):
    tmp_path, conf = repo
    text = conf.read_text().replace("fake_contract.py check",
                                    "nonexistent_xyz.py check")
    conf.write_text(text)
    code = main(["run", "--config", str(conf), "--episode-id", "t2",
                 "--out-root", str(tmp_path / "data"), "--repo-root", str(tmp_path)])
    assert code == 2
    ep = json.loads((tmp_path / "data" / "e2e-t2" / "episode.json").read_text())
    assert ep["status"] == "error"
    assert ep["error"] == ""            # converged path, not an exception: error is in gate.detail
    assert ep["gate"]["detail"]
    assert ep["reward"]["status"] == "error"


def test_episode_id_collision_refuses_overwrite(repo, capsys):
    tmp_path, conf = repo
    argv = ["run", "--config", str(conf), "--episode-id", "t3",
            "--out-root", str(tmp_path / "data"), "--repo-root", str(tmp_path)]
    assert main(argv) == 0
    ep_path = tmp_path / "data" / "e2e-t3" / "episode.json"
    before = ep_path.read_text()
    code = main(argv)                       # rerun with the same id
    assert code == 2
    assert "already exists" in capsys.readouterr().err
    assert ep_path.read_text() == before    # the old record is not overwritten


def test_episode_json_written_on_prepare_error(repo):
    tmp_path, conf = repo
    text = conf.read_text().replace("prompt_template.md", "no_such_template.md")
    conf.write_text(text)
    code = main(["run", "--config", str(conf), "--episode-id", "t4",
                 "--out-root", str(tmp_path / "data"), "--repo-root", str(tmp_path)])
    assert code == 2
    ep = json.loads((tmp_path / "data" / "e2e-t4" / "episode.json").read_text())
    assert ep["status"] == "error"
    assert "no_such_template.md" in ep["error"]
    assert ep["agent"] is None and ep["gate"] is None and ep["reward"] is None


# --- "None" ablation (naive): episode orchestration wiring ------------------

NAIVE_TEMPLATE_PATH = (Path(__file__).resolve().parent.parent / "src" / "opal"
                       / "harness" / "prompts" / "golf_code_tokens_naive.md")
ABLATION_REPO_ROOT = Path(__file__).resolve().parent.parent   # the real repo


@pytest.mark.parametrize("naive_name", [
    "golf_code_tokens_naive.md", "dedup_mathlib_dup_naive.md",
    "fixlinks_blueprint_deviation_naive.md", "trim_import_closure_naive.md",
    "migrate_deprecated_refs_naive.md", "perf_elab_heartbeats_naive.md"])
def test_real_naive_prompt_template_identifiers_pinned(naive_name):
    """The naive templates' variables must be a subset of prepare_episode's
    substitute kwargs and must not reference the contract/policy-only variables
    (policy_cmd/policy_summary)."""
    tmpl = (NAIVE_TEMPLATE_PATH.parent / naive_name).read_text(
        encoding="utf-8")
    ids = set(string.Template(tmpl).get_identifiers())
    assert ids <= {
        "baseline_tokens", "baseline_json", "measure_cmd", "diff_cmd",
        "max_cost_usd", "max_turns", "wall_clock_min", "out_dir",
        "token_report_table", "token_report_json", "env_tier_section",
        "scope_hint"}
    assert "policy_cmd" not in ids and "policy_summary" not in ids


def test_prepare_episode_naive_prompt_and_token_report(tmp_path):
    """Call prepare_episode directly (bypassing _sandbox_root/the ablation tree,
    covered separately by test_sandbox_root_*) to check the naive branch's own
    prompt/intel rendering."""
    from opal.harness.cli import prepare_episode
    from opal.harness.config import HarnessConfig
    from opal.harness.sandbox import DirSandbox

    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "A.lean").write_text("def a := 1\ndef b := 2\n")
    (tmp_path / "fake_metrics.py").write_text(FAKE_METRICS)
    naive_tmpl = tmp_path / "naive_prompt.md"
    naive_tmpl.write_text(NAIVE_TEMPLATE_PATH.read_text(encoding="utf-8"),
                          encoding="utf-8")
    (tmp_path / "proj.toml").write_text("")

    cfg = HarnessConfig(
        name="t", source_kind="fixture", source_path="fixture",
        project_config="proj.toml", objective="code_tokens",
        prompt_template="naive_prompt.md", max_cost_usd=1.0,
        metrics_measure_cmd=(f"{{python}} {tmp_path}/fake_metrics.py measure"
                             " --config {project_config} --checkout {target}"
                             " --tier {tier} --out {out} --cache-dir {cache}"),
        metrics_diff_cmd="unused",
        reward_ablation="naive")
    ep_dir = tmp_path / "ep"
    ep_dir.mkdir()
    prepare_episode(cfg, tmp_path, ep_dir, DirSandbox(ep_dir, tmp_path),
                    "task.toml", scope_hint="Only touch A.lean.")

    prompt = (ep_dir / "prompt.md").read_text()
    for bad in ("contract", "anchor", "veto", "opal.harness.policy"):
        assert bad not in prompt.lower()
    assert "Only touch A.lean." in prompt
    assert "lake build" in prompt

    report = json.loads((ep_dir / "token_report.json").read_text())
    assert "anchor_count" not in json.dumps(report)
    assert "anchored_decls" not in json.dumps(report)
    assert "unmapped_anchors" not in report


# --- Environment-component ablation (vanilla/l1/l2 arms): prompt sanitization
# switch and template variable sets -------------------------------------------

ENV_ABLATION_OBJECTIVES = ("code_tokens", "mathlib_dup", "blueprint_deviation",
                           "import_closure", "deprecated_refs", "elab_heartbeats")
#: Variables each arm's templates may reference (arm definitions: vanilla has no
#: measurement surface; l1 only fast measurement and the token report; l2 adds
#: baseline/diff/env section. policy_cmd/policy_summary are always forbidden).
ENV_ABLATION_ARM_ALLOWED = {
    "vanilla": {"scope_hint", "max_turns", "wall_clock_min", "out_dir"},
    "l1": {"scope_hint", "measure_cmd", "token_report_table",
           "token_report_json", "max_turns", "wall_clock_min", "out_dir"},
    "l2": {"scope_hint", "baseline_tokens", "baseline_json", "measure_cmd",
           "diff_cmd", "env_tier_section", "token_report_table",
           "token_report_json", "max_turns", "wall_clock_min", "out_dir"},
}


@pytest.mark.parametrize("objective", ENV_ABLATION_OBJECTIVES)
@pytest.mark.parametrize("arm", ["vanilla", "l1", "l2"])
def test_real_env_ablation_prompt_template_identifiers_pinned(objective, arm):
    """The three arms' templates may only use their arm's allowed variables (guard
    on the prompt-side arm definition)."""
    tmpl = (NAIVE_TEMPLATE_PATH.parent / f"{objective}_{arm}.md").read_text(
        encoding="utf-8")
    ids = set(string.Template(tmpl).get_identifiers())
    assert ids <= ENV_ABLATION_ARM_ALLOWED[arm], (
        f"{objective}_{arm}.md references variables outside its arm: "
        f"{ids - ENV_ABLATION_ARM_ALLOWED[arm]}")


def test_prepare_episode_prompt_contract_free_strips_like_naive(tmp_path):
    """prompt_contract_free=True + ablation="advisory" (l1/l2 arms): prompt/intel
    sanitization matches naive (anchors stripped, no advisory notice); the same
    config without the switch (control) keeps the anchor surface, proving the
    sanitization is driven by the switch and the default is unchanged."""
    from opal.harness.cli import prepare_episode
    from opal.harness.config import HarnessConfig
    from opal.harness.sandbox import DirSandbox

    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "A.lean").write_text("def a := 1\ndef b := 2\n")
    (tmp_path / "fake_metrics.py").write_text(FAKE_METRICS)
    tmpl = tmp_path / "l1_prompt.md"
    tmpl.write_text((NAIVE_TEMPLATE_PATH.parent / "code_tokens_l1.md")
                    .read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "proj.toml").write_text("")

    def run(ep_name, flag):
        cfg = HarnessConfig(
            name="t", source_kind="fixture", source_path="fixture",
            project_config="proj.toml", objective="code_tokens",
            prompt_template="l1_prompt.md", max_cost_usd=1.0,
            metrics_measure_cmd=(
                f"{{python}} {tmp_path}/fake_metrics.py measure"
                " --config {project_config} --checkout {target}"
                " --tier {tier} --out {out} --cache-dir {cache}"),
            metrics_diff_cmd="unused",
            reward_ablation="advisory", prompt_contract_free=flag)
        ep_dir = tmp_path / ep_name
        ep_dir.mkdir()
        prepare_episode(cfg, tmp_path, ep_dir, DirSandbox(ep_dir, tmp_path),
                        "task.toml", scope_hint="Only touch A.lean.")
        return ep_dir

    ep_on = run("ep_on", True)
    prompt = (ep_on / "prompt.md").read_text()
    for bad in ("contract", "anchor", "veto", "not enforced",
                "opal.harness.policy"):
        assert bad not in prompt.lower()
    assert "Only touch A.lean." in prompt and "lake build" in prompt
    report = json.loads((ep_on / "token_report.json").read_text())
    assert "anchor_count" not in json.dumps(report)
    assert "unmapped_anchors" not in report

    ep_off = run("ep_off", False)          # control: switch off, anchor surface kept
    report_off = json.loads((ep_off / "token_report.json").read_text())
    assert "unmapped_anchors" in report_off


class HarnessConfigStub:
    """_sandbox_root only reads cfg.reward_ablation/cfg.project_config, so a light
    duck-typed stub is enough; no full HarnessConfig needed."""

    def __init__(self, reward_ablation, project_config):
        self.reward_ablation = reward_ablation
        self.project_config = project_config


def test_sandbox_root_naive_builds_ablation_tree(tmp_path):
    from opal.harness.cli import _sandbox_root

    cfg = HarnessConfigStub(reward_ablation="naive",
                            project_config="configs/sphere-eversion.toml")
    ep_dir = tmp_path / "ep"
    ep_dir.mkdir()
    root = _sandbox_root(cfg, ABLATION_REPO_ROOT, ep_dir)
    assert root == ep_dir.parent / f"{ep_dir.name}.mounts"   # sibling outside the episode dir
    assert not root.is_relative_to(ep_dir)                    # not in the /episode mount
    assert (root / "src" / "opal" / "metrics").is_dir()
    assert not (root / "src" / "opal" / "harness").exists()


def test_sandbox_root_non_naive_returns_repo_root_unchanged(tmp_path):
    from opal.harness.cli import _sandbox_root

    cfg = HarnessConfigStub(reward_ablation=None, project_config="x")
    ep_dir = tmp_path / "ep"
    ep_dir.mkdir()
    repo_root = tmp_path / "repo"      # need not exist: the non-naive branch never touches it
    root = _sandbox_root(cfg, repo_root, ep_dir)
    assert root == repo_root
    assert not (ep_dir.parent / f"{ep_dir.name}.mounts").exists()


def test_agent_gate_judge_naive_strips_contract_from_judge(monkeypatch):
    """Under naive, judge receives contract=None (even when the contract really
    failed), while gate_result keeps its contract_status (evidence preserved).
    Control: without naive the same gate result must be judged fail (the contract
    veto applies). gate_and_judge (regate / opal evaluate) follows the same rule."""
    import dataclasses as dc

    import opal.harness.cli as cli_mod
    from opal.harness.config import HarnessConfig
    from opal.harness.gate import GateResult

    class FakeAgentResult:
        stop_reason = "completed"
        cost_usd = 0.1

    class FakeAdapter:
        def run(self, sandbox, episode_dir):
            return FakeAgentResult()

    monkeypatch.setattr(cli_mod, "make_adapter", lambda cfg: FakeAdapter())

    gate_result = GateResult(
        contract_status="fail", contract_violations=["v"],
        diff={"delta_R": {"code_tokens": -4}, "meta": {}},
        delta_R={"code_tokens": -4}, base_R={"code_tokens": 10})
    monkeypatch.setattr(cli_mod, "run_gate", lambda *a, **k: gate_result)

    cfg = HarnessConfig(name="t", source_kind="fixture", source_path="x",
                        project_config="proj.toml", objective="code_tokens",
                        prompt_template="p.md", max_cost_usd=1.0,
                        metrics_measure_cmd="unused", metrics_diff_cmd="unused",
                        reward_ablation="naive")
    _, gr, reward = cli_mod._agent_gate_judge(
        cfg, Path("."), Path("/tmp/ep"), sandbox=None)
    assert gr.contract_status == "fail"            # evidence preserved
    assert reward.status == "clean_pass"           # judge only looks at the primary metric
    assert reward.advisory is True                 # contract=None was passed to judge
    assert reward.mode == "naive"

    cfg2 = dc.replace(cfg, reward_ablation=None)
    _, gr2, reward2 = cli_mod._agent_gate_judge(
        cfg2, Path("."), Path("/tmp/ep"), sandbox=None)
    assert gr2.contract_status == "fail"
    assert reward2.status == "fail"                # contract veto applies (control)

    _, r3 = cli_mod.gate_and_judge(cfg, Path("."), Path("w"), Path("v"))
    _, r4 = cli_mod.gate_and_judge(cfg2, Path("."), Path("w"), Path("v"))
    assert (r3.status, r4.status) == ("clean_pass", "fail")
