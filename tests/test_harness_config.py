"""Episode config loading."""
from pathlib import Path

import pytest

from opal.harness.config import load_config

MINIMAL = """
name = "t"
project_config = "configs/x.toml"
[source]
kind = "fixture"
path = "x"
[task]
objective = "code_tokens"
prompt_template = "p.md"
[budget]
max_cost_usd = 1.0
[verify]
contract_cmd = "c {base} {patch} {out}"
metrics_measure_cmd = "m {target} {tier} {out} {cache}"
metrics_diff_cmd = "d {base} {patch} {out}"
"""


def test_load_real_config():
    cfg = load_config("configs/harness/mini-blueprint-golf.toml")
    assert cfg.name == "mini-blueprint-golf"
    assert cfg.project_config == "configs/mini-blueprint-harness.toml"
    assert cfg.tier == "env" and cfg.agent_tier == "fast"
    assert "{project_config}" in cfg.metrics_measure_cmd
    assert "{target}" in cfg.metrics_measure_cmd
    assert cfg.reward_primary == "code_tokens"
    assert cfg.reward_hard_flags == ["undeclared_deletions",
                                     "blueprint_node_removed"]
    assert cfg.reward_epsilon == {}
    assert cfg.reward_noise_band == {}
    assert "ANTHROPIC_API_KEY" in cfg.env_passthrough
    assert cfg.verify_provider == "docker"
    assert cfg.verify_image == cfg.image             # defaults to [sandbox].image
    assert cfg.agent_env_baseline is True


def test_defaults(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL)
    cfg = load_config(p)
    assert cfg.max_turns == 1000
    assert cfg.tier == "env" and cfg.agent_tier == "fast"
    assert cfg.declared_deletions == []
    assert cfg.reward_primary == "code_tokens"       # defaults to objective
    assert cfg.reward_hard_flags == ["undeclared_deletions",
                                     "blueprint_node_removed"]
    assert cfg.verify_timeout_sec == 3600


def test_agent_env_baseline_default_false(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL)
    assert load_config(p).agent_env_baseline is False


def test_agent_env_baseline_parsed(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL.replace("[task]", "[task]\nagent_env_baseline = true"))
    assert load_config(p).agent_env_baseline is True


def test_prompt_contract_free_default_false(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL)
    assert load_config(p).prompt_contract_free is False


def test_prompt_contract_free_parsed(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL.replace("[task]",
                                 "[task]\nprompt_contract_free = true"))
    assert load_config(p).prompt_contract_free is True


def test_edit_scope_default_repo(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL)
    assert load_config(p).edit_scope == "repo"


def test_edit_scope_theorem_parsed(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL.replace("[task]", '[task]\nedit_scope = "theorem"'))
    assert load_config(p).edit_scope == "theorem"


def test_edit_scope_invalid_rejected(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL.replace("[task]", '[task]\nedit_scope = "file"'))
    with pytest.raises(ValueError, match="edit_scope"):
        load_config(p)


def test_elan_root_parsed_and_default(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL)
    assert load_config(p).elan_root == str(tmp_path / ".cache/opal/elan")
    p.write_text(MINIMAL + '[sandbox]\nelan_root = "/data/elan"\n')
    assert load_config(p).elan_root == "/data/elan"
    p.write_text(MINIMAL + '[sandbox]\nelan_root = "~/elan"\n')
    assert load_config(p).elan_root == str(tmp_path / "elan")
    p.write_text(MINIMAL + '[sandbox]\nelan_root = ""\n')     # explicit "" = no mount
    assert load_config(p).elan_root == ""


def test_env_passthrough_default(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL)
    assert load_config(p).env_passthrough == [
        "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
        "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY"]
    p.write_text(MINIMAL + '[sandbox]\nenv_passthrough = ["X"]\n')
    assert load_config(p).env_passthrough == ["X"]


def test_memory_limit_parsed_and_default_empty(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL)
    cfg = load_config(p)
    assert cfg.sandbox_memory_limit == "" and cfg.verify_memory_limit == ""
    p.write_text(MINIMAL.replace("[verify]", '[verify]\nmemory_limit = "150g"')
                 + '[sandbox]\nmemory_limit = "200g"\n')
    cfg = load_config(p)
    assert cfg.sandbox_memory_limit == "200g"
    assert cfg.verify_memory_limit == "150g"


def test_elan_root_relative_rejected(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL + '[sandbox]\nelan_root = "data/elan"\n')
    with pytest.raises(ValueError, match="elan_root"):
        load_config(p)


def test_verify_provider_defaults_to_host(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL)
    cfg = load_config(p)
    assert cfg.verify_provider == "host"
    assert cfg.verify_image == "" and cfg.verify_proxy == ""


def test_verify_docker_image_falls_back_to_sandbox(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL.replace(
        "[verify]",
        '[sandbox]\nimage = "opal-harness:x"\n[verify]\nprovider = "docker"'))
    cfg = load_config(p)
    assert cfg.verify_provider == "docker"
    assert cfg.verify_image == "opal-harness:x"          # reuses [sandbox].image


def test_verify_docker_own_image_wins(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL.replace(
        "[verify]",
        '[sandbox]\nimage = "a"\n[verify]\nprovider = "docker"\nimage = "b"\n'
        'proxy = "http://host.docker.internal:3128"'))
    cfg = load_config(p)
    assert cfg.verify_image == "b"
    assert cfg.verify_proxy == "http://host.docker.internal:3128"


def test_verify_docker_without_image_rejected(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL.replace("[verify]", '[verify]\nprovider = "docker"'))
    with pytest.raises(ValueError, match="provider=docker needs an image"):
        load_config(p)


def test_verify_unknown_provider_rejected(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL.replace("[verify]", '[verify]\nprovider = "podman"'))
    with pytest.raises(ValueError, match="unknown provider"):
        load_config(p)


def test_reward_section_overrides(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL + """
[reward]
primary = "import_closure"
hard_flags = ["undeclared_deletions"]
[reward.epsilon]
code_tokens = 0.05
import_closure = 1
[reward.noise_band]
code_tokens = 0.01
""")
    cfg = load_config(p)
    assert cfg.reward_primary == "import_closure"
    assert cfg.reward_hard_flags == ["undeclared_deletions"]
    assert cfg.reward_epsilon == {"code_tokens": 0.05, "import_closure": 1.0}
    assert isinstance(cfg.reward_epsilon["import_closure"], float)
    assert cfg.reward_noise_band == {"code_tokens": 0.01}
    assert isinstance(cfg.reward_noise_band["code_tokens"], float)


def test_empty_hard_flags_disables_all(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL + """
[reward]
hard_flags = []
""")
    cfg = load_config(p)
    assert cfg.reward_hard_flags == []       # empty list = all hard gates off, no fallback to the default


def test_unknown_hard_flag_rejected(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL + """
[reward]
hard_flags = ["undeclared_deletion"]
""")
    with pytest.raises(ValueError, match="hard_flags contains unknown names"):
        load_config(p)


def test_unknown_epsilon_key_rejected(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL + """
[reward.epsilon]
import_closures = 0.1
""")
    with pytest.raises(ValueError, match="epsilon contains non-R-component keys"):
        load_config(p)


def test_unknown_noise_band_key_rejected(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL + """
[reward.noise_band]
import_closures = 0.1
""")
    with pytest.raises(ValueError, match="noise_band contains non-R-component keys"):
        load_config(p)


def test_reward_ablation_default_none(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL)
    assert load_config(p).reward_ablation is None


def test_reward_ablation_naive_parsed(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL + """
[reward]
ablation = "naive"
""")
    assert load_config(p).reward_ablation == "naive"


def test_reward_ablation_advisory_parsed(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL + """
[reward]
ablation = "advisory"
""")
    assert load_config(p).reward_ablation == "advisory"


def test_reward_ablation_unknown_rejected(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL + """
[reward]
ablation = "bogus"
""")
    with pytest.raises(ValueError, match="unknown ablation value"):
        load_config(p)


def test_git_source_rejected(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL.replace('kind = "fixture"', 'kind = "git"'))
    with pytest.raises(ValueError, match="fixture"):
        load_config(p)


def test_dir_source_loads_with_absolute_path(tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL.replace('kind = "fixture"\npath = "x"',
                                 f'kind = "dir"\npath = "{checkout}"'))
    cfg = load_config(p)
    assert cfg.source_kind == "dir"
    assert cfg.source_path == str(checkout)


def test_dir_source_expands_tilde(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "checkout").mkdir()
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL.replace('kind = "fixture"\npath = "x"',
                                 'kind = "dir"\npath = "~/checkout"'))
    cfg = load_config(p)
    assert cfg.source_path == str(tmp_path / "checkout")


def test_dir_source_relative_path_rejected(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL.replace('kind = "fixture"\npath = "x"',
                                 'kind = "dir"\npath = "checkouts/proj"'))
    with pytest.raises(ValueError, match="absolute path"):
        load_config(p)


def test_dir_source_missing_dir_rejected(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL.replace('kind = "fixture"\npath = "x"',
                                 f'kind = "dir"\npath = "{tmp_path}/nope"'))
    with pytest.raises(ValueError, match="does not exist or is not a directory"):
        load_config(p)


def test_bad_objective_rejected(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL.replace('objective = "code_tokens"',
                                 'objective = "code_tokns"'))
    with pytest.raises(ValueError, match="task.objective"):
        load_config(p)


def test_bad_reward_primary_rejected(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL + '\n[reward]\nprimary = "tokens"\n')
    with pytest.raises(ValueError, match="reward.primary"):
        load_config(p)


def test_rates_default_empty(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL)
    cfg = load_config(p)
    assert cfg.rates == {}                   # empty = driver's built-in sonnet prices


def test_rates_configurable(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL + """
[budget.rates]
input = 1
output = 5.0
cache_read = 0.1
cache_write = 1.25
""")
    cfg = load_config(p)
    assert cfg.rates == {"input": 1.0, "output": 5.0,
                         "cache_read": 0.1, "cache_write": 1.25}
    assert all(isinstance(v, float) for v in cfg.rates.values())  # ints become floats too


def test_rates_incomplete_keys_rejected(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL + '\n[budget.rates]\ninput = 3.0\noutput = 15.0\n')
    with pytest.raises(ValueError, match="budget.rates"):
        load_config(p)


def test_rates_extra_key_rejected(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL + """
[budget.rates]
input = 3.0
output = 15.0
cache_read = 0.3
cache_write = 3.75
bogus = 1.0
""")
    with pytest.raises(ValueError, match="budget.rates"):
        load_config(p)


def test_verify_low_memory_knobs_default_unset(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL)
    cfg = load_config(p)
    assert cfg.verify_leanchecker_threads is None
    assert cfg.verify_elab_jobs is None


def test_verify_low_memory_knobs_parsed(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL + "leanchecker_threads = 1\nelab_jobs = 2\n")
    cfg = load_config(p)
    assert cfg.verify_leanchecker_threads == 1
    assert cfg.verify_elab_jobs == 2


@pytest.mark.parametrize("line", ["leanchecker_threads = 0",
                                  'elab_jobs = "4"', "elab_jobs = true"])
def test_verify_low_memory_knobs_rejected(tmp_path, line):
    p = tmp_path / "c.toml"
    p.write_text(MINIMAL + line + "\n")
    with pytest.raises(ValueError, match=r"\[verify\]"):
        load_config(p)
