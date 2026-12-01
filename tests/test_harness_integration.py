"""harness x the real opal.metrics CLI: the fast tier always runs (pure Python,
seconds; the contract is a fake script). The env tier needs lake/elan and is marked
`lean` (run with `pytest -m lean`); it uses the real contract, because the gate only
passes --no-build to measure after a contract pass, and a fake passing contract that
never builds would make the env scripts fail."""
import json
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from opal.harness import adapter as adapter_mod
from opal.harness.cli import main
from opal.harness.config import load_config
from opal.harness.gate import run_gate, shared_cache_dir

REPO = Path(__file__).resolve().parents[1]

FAKE_CONTRACT = textwrap.dedent("""\
    import argparse, json, pathlib, sys
    p = argparse.ArgumentParser()
    p.add_argument("check")
    for a in ("--config", "--base", "--patch", "--out-dir", "--base-rev"):
        p.add_argument(a, default=None)
    p.add_argument("--fp-base-only", action="store_true")
    args = p.parse_args()
    out = pathlib.Path(args.out_dir); out.mkdir(parents=True, exist_ok=True)
    if args.fp_base_only:                 # gate warm-up call: the real CLI writes no verdict
        sys.exit(0)
    (out / "verdict.json").write_text(json.dumps(
        {"status": "pass", "violations": [], "drifted_anchors": []}))
    sys.exit(0)
""")

# Stub driver: delete every `have` step in Golf.lean (tokens always go down; the fast
# tier has no build and an empty census, and the driver never touches blueprint/, so
# no integrity flag can fire)
GOLF_DRIVER = textwrap.dedent("""\
    import argparse, json, pathlib
    p = argparse.ArgumentParser()
    for a in ("--prompt", "--work", "--out", "--model", "--rates"):
        p.add_argument(a, default="")
    p.add_argument("--max-cost-usd", type=float)
    p.add_argument("--max-turns", type=int, default=150)
    args = p.parse_args()
    g = pathlib.Path(args.work) / "MiniBlueprint" / "Golf.lean"
    g.write_text("\\n".join(l for l in g.read_text().splitlines()
                            if not l.strip().startswith("have")) + "\\n")
    out = pathlib.Path(args.out); out.mkdir(parents=True, exist_ok=True)
    (out / "driver_result.json").write_text(json.dumps(
        {"stop_reason": "completed", "total_cost_usd": 0.1, "est_cost_usd": 0.1,
         "num_turns": 2, "usage_visible": True, "sdk_version": "stub"}))
""")

# Stub driver for the full env-tier chain: replaces the four verbose proofs in
# Golf.lean with short compiling ones. The anchor myAdd_rotate keeps its name/
# statement/docstring (protected by the contract) and no non-anchor declaration is
# deleted (avoids undeclared_deletions); the module docstring and docstrings match the
# fixture. Note: not wrapped in textwrap.dedent like GOLF_DRIVER: the embedded Lean
# text starts at column 0, so the common leading whitespace would be empty and dedent
# would leave the 4-space-indented Python lines indented (IndentationError). The
# driver source is written at column 0 instead.
GOLF_ENV_DRIVER = '''\
import argparse, json, pathlib
p = argparse.ArgumentParser()
for a in ("--prompt", "--work", "--out", "--model", "--rates"):
    p.add_argument(a, default="")
p.add_argument("--max-cost-usd", type=float)
p.add_argument("--max-turns", type=int, default=150)
args = p.parse_args()
g = pathlib.Path(args.work) / "MiniBlueprint" / "Golf.lean"
g.write_text("""import MiniBlueprint.Basic

/-! A deliberately verbose collection of proofs: the optimization headroom for the harness golf task.
Non-anchor declarations may be rewritten freely; `myAdd_rotate` is an anchor (see the blueprint),
its name/statement/docstring are protected by the contract, and only the proof body may change. -/

/-- Three-way rotation (anchor theorem). -/
theorem myAdd_rotate (a b c : Nat) :
    myAdd (myAdd a b) c = myAdd (myAdd b c) a := by
  unfold myAdd; omega

/-- Adding a number to itself equals doubling (non-anchor). -/
theorem myAdd_double (a : Nat) : myAdd a a = 2 * a := by
  unfold myAdd; omega

/-- Left cancellation (non-anchor). -/
theorem myAdd_left_cancel (a b c : Nat) :
    myAdd a b = myAdd a c → b = c := by
  intro h; unfold myAdd at h; omega

/-- Four-way rearrangement (non-anchor). -/
theorem myAdd_shuffle (a b c d : Nat) :
    myAdd (myAdd a b) (myAdd c d) = myAdd (myAdd d c) (myAdd b a) := by
  unfold myAdd; omega
""")
out = pathlib.Path(args.out); out.mkdir(parents=True, exist_ok=True)
(out / "driver_result.json").write_text(json.dumps(
    {"stop_reason": "completed", "total_cost_usd": 0.1, "est_cost_usd": 0.1,
     "num_turns": 2, "usage_visible": True, "sdk_version": "stub"}))
'''


def _episode_config(tmp_path, tier, contract="fake", name="int",
                    verify_extra=""):
    if contract == "fake":
        fake = tmp_path / "fake_contract.py"
        fake.write_text(FAKE_CONTRACT)
        contract_cmd = (f"{{python}} {fake} check --config x "
                        "--base {base} --patch {patch} --out-dir {out}")
    else:   # real contract: required for the env tier (--no-build only after a pass)
        contract_cmd = ("{python} -m opal.contract.cli check "
                        "--config {project_config} "
                        "--base {base} --patch {patch} --out-dir {out}")
    conf = tmp_path / "task.toml"
    conf.write_text(f"""
name = "{name}"
project_config = "configs/mini-blueprint-harness.toml"
[source]
kind = "fixture"
path = "tests/fixtures/mini_blueprint_harness"
[task]
objective = "code_tokens"
prompt_template = "src/opal/harness/prompts/golf_code_tokens.md"
[budget]
max_cost_usd = 1.0
wall_clock_sec = 300
[sandbox]
provider = "dir"
[verify]
tier = "{tier}"
contract_cmd = "{contract_cmd}"
metrics_measure_cmd = "{{python}} -m opal.metrics.cli measure --config {{project_config}} --checkout {{target}} --tier {{tier}} --out {{out}} --cache-dir {{cache}}"
metrics_diff_cmd = "{{python}} -m opal.metrics.cli diff {{base}} {{patch}} --out {{out}}"
{verify_extra}
""")
    return conf


def test_fast_tier_full_chain(tmp_path, monkeypatch):
    stub = tmp_path / "golf_driver.py"
    stub.write_text(GOLF_DRIVER)
    monkeypatch.setattr(adapter_mod, "DRIVER_SRC", stub)
    conf = _episode_config(tmp_path, tier="fast")
    code = main(["run", "--config", str(conf), "--episode-id", "i1",
                 "--out-root", str(tmp_path / "data"), "--repo-root", str(REPO)])
    assert code == 0
    ep = json.loads((tmp_path / "data" / "int-i1" / "episode.json").read_text())
    assert ep["status"] == "clean_pass"
    assert ep["reward"]["delta_primary"] < 0
    assert ep["gate"]["diff"]["undeclared_deletions"] == []
    prompt = (tmp_path / "data" / "int-i1" / "prompt.md").read_text()
    assert "opal.metrics.cli measure --config" in prompt
    assert "--tier fast" in prompt
    baseline = json.loads(
        (tmp_path / "data" / "int-i1" / "baseline_metrics.json").read_text())
    assert baseline["R"]["code_tokens"] > 0        # real fast-tier baseline


@pytest.mark.lean
def test_env_tier_gate_and_cache_reuse(tmp_path):
    conf = _episode_config(tmp_path, tier="env", contract="real")
    cfg = load_config(conf)
    cache = shared_cache_dir(cfg, REPO)
    shutil.rmtree(cache, ignore_errors=True)          # start from a cold cache
    base_copy = tmp_path / "work"
    shutil.copytree(REPO / cfg.source_path, base_copy,
                    ignore=shutil.ignore_patterns(".lake"))
    g1 = run_gate(cfg, REPO, base_copy, tmp_path / "v1")
    assert g1.contract_status == "pass", g1.detail
    assert all(v == 0 for v in g1.delta_R.values()
               if v is not None)                      # base vs base: all zero
    assert g1.delta_R["import_closure"] is not None   # env-tier components measured
    snap = {p: p.stat().st_mtime_ns for p in cache.rglob("*.json")}
    assert snap                                       # shared cache written
    g2 = run_gate(cfg, REPO, base_copy, tmp_path / "v2")   # second run hits the cache
    assert g2.contract_status == "pass" and g2.diff is not None
    # Same file set and mtimes = a real cache hit (a miss with --rev always rewrites)
    assert {p: p.stat().st_mtime_ns for p in cache.rglob("*.json")} == snap


@pytest.mark.lean
def test_env_tier_full_episode_with_agent_env_baseline(tmp_path, monkeypatch):
    """Full agent_env_baseline chain: prepare dual baselines -> agent (stub) -> env
    gate."""
    stub = tmp_path / "golf_driver.py"
    stub.write_text(GOLF_ENV_DRIVER)
    monkeypatch.setattr(adapter_mod, "DRIVER_SRC", stub)
    conf = _episode_config(tmp_path, tier="env", contract="real",
                           name="int-envb")
    conf.write_text(conf.read_text().replace(
        "[task]", "[task]\nagent_env_baseline = true"))
    cfg = load_config(conf)
    shutil.rmtree(shared_cache_dir(cfg, REPO),
                  ignore_errors=True)                 # start from a cold cache
    code = main(["run", "--config", str(conf), "--episode-id", "i2",
                 "--out-root", str(tmp_path / "data"), "--repo-root", str(REPO)])
    assert code == 0            # 0 covers both accepted outcomes, clean_pass and tradeoff_pass
    ep_dir = tmp_path / "data" / "int-envb-i2"
    ep = json.loads((ep_dir / "episode.json").read_text())
    # At the env tier the direction of the elab_heartbeats Δ is not guaranteed (omega
    # may cost more than the original rw chain); a regression downgrades clean_pass to
    # tradeoff_pass, and both are accepted.
    assert ep["status"] in ("clean_pass", "tradeoff_pass")
    assert ep["reward"]["delta_primary"] < 0   # the golfed file has clearly fewer tokens
    env_base = json.loads(
        (ep_dir / "baseline_env_metrics.json").read_text())
    assert env_base["meta"]["tier"] == "env"
    assert env_base["R"]["elab_heartbeats"] is not None   # the blind-spot component measured
    prompt = (ep_dir / "prompt.md").read_text()
    assert "--tier env --out /tmp/me.json" in prompt
    assert "baseline_env_metrics.json" in prompt


GATE_IMAGE = "ghcr.io/liuchengwucn/opal-harness:1.0"


@pytest.mark.lean
def test_env_tier_gate_docker_provider(tmp_path):
    """Real container gate: contract + measure x2 each in a throwaway container,
    diff on the host."""
    if not shutil.which("docker") or subprocess.run(
            ["docker", "image", "inspect", GATE_IMAGE],
            capture_output=True).returncode != 0:
        pytest.skip(f"docker or image {GATE_IMAGE} unavailable")
    conf = _episode_config(
        tmp_path, tier="env", contract="real", name="int-docker",
        verify_extra=f'provider = "docker"\nimage = "{GATE_IMAGE}"')
    cfg = load_config(conf)
    assert cfg.verify_provider == "docker"
    cache = shared_cache_dir(cfg, REPO)
    shutil.rmtree(cache, ignore_errors=True)          # start from a cold cache
    base_copy = tmp_path / "work"
    shutil.copytree(REPO / cfg.source_path, base_copy,
                    ignore=shutil.ignore_patterns(".lake"))
    g = run_gate(cfg, REPO, base_copy, tmp_path / "v1")
    assert g.contract_status == "pass", g.detail
    assert all(v == 0 for v in g.delta_R.values()
               if v is not None)                      # base vs base: all zero
    assert g.delta_R["import_closure"] is not None    # env-tier components measured
    assert any(cache.rglob("*.json"))                 # shared cache reached the host via the container
