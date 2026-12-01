"""Profile loading + instance merge + TOML dump."""
import tomllib
from pathlib import Path

import pytest

from opal.harness.profile import (build_instance_config, build_instance_raw,
                                  dump_config_toml, load_profile)

ROOT = Path(__file__).resolve().parent.parent
PROFILES_DIR = ROOT / "configs" / "profiles"

PROFILE = """
[prompts]
code_tokens = "prompt.md"
[verify]
tier = "fast"
contract_cmd = "c"
metrics_measure_cmd = "m"
metrics_diff_cmd = "d"
"""


def _view(**kw):
    v = dict(project="P", repo="o/P", base_commit="a" * 40, toolchain="t",
             source="mined", objectives=["code_tokens"], scope_hint="s",
             scope_strength="module", config="proj.toml", budget_usd=5.0,
             schema_version=2)
    v.update(kw)
    return v


def _profile(tmp_path, text=PROFILE):
    p = tmp_path / "prof.toml"
    p.write_text(text, encoding="utf-8")
    return load_profile(p)


def test_merge_basic(tmp_path):
    prof = _profile(tmp_path)
    src = tmp_path / "co"
    src.mkdir()
    cfg = build_instance_config(_view(), "name-x1", prof, src)
    assert cfg.name == "name-x1"
    assert cfg.objective == "code_tokens" == cfg.reward_primary
    assert cfg.project_config == "proj.toml"
    assert cfg.source_kind == "dir" and cfg.source_path == str(src)
    assert cfg.max_cost_usd == 5.0
    assert cfg.prompt_template == "prompt.md"
    assert cfg.declared_deletions == []
    assert prof.keep_checkout is True          # kept by default


def test_cache_dir_default_and_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert _profile(tmp_path).cache_dir == tmp_path / ".cache" / "opal"
    # top-level keys must come before any table (same TOML pitfall as max_cost_usd_cap)
    prof = _profile(tmp_path, 'cache_dir = "~/c"\n' + PROFILE)
    assert prof.cache_dir == tmp_path / "c"
    prof = _profile(tmp_path, f'cache_dir = "{tmp_path}/abs"\n' + PROFILE)
    assert prof.cache_dir == tmp_path / "abs"


def test_heavy_projects_parsed_and_default_empty(tmp_path):
    # top-level keys must come before any table (same TOML pitfall as max_cost_usd_cap)
    prof = _profile(tmp_path, 'heavy_projects = ["LMF", "PNT"]\n' + PROFILE)
    assert prof.heavy_projects == ("LMF", "PNT")
    assert _profile(tmp_path).heavy_projects == ()     # off by default
    with pytest.raises(ValueError, match="heavy_projects"):
        _profile(tmp_path, 'heavy_projects = "LMF"\n' + PROFILE)


def test_project_slots_parsed_and_validated(tmp_path):
    prof = _profile(tmp_path, 'project_slots = { Nop = 2 }\n' + PROFILE)
    assert prof.project_slots == {"Nop": 2}
    assert _profile(tmp_path).project_slots == {}      # default: all exclusive
    for bad in ('project_slots = { Nop = 0 }',         # slots must be >= 1
                'project_slots = { Nop = true }',      # a bool is not a slot count
                'project_slots = ["Nop"]'):            # must be a table
        with pytest.raises(ValueError, match="project_slots"):
            _profile(tmp_path, bad + "\n" + PROFILE)


def test_cap_takes_min(tmp_path):
    # The top-level key max_cost_usd_cap must come before any table ([prompts]/
    # [verify]/...); otherwise TOML attaches it to the last table instead of the top
    # level, which is what appending it at the end would do
    prof = _profile(tmp_path, "max_cost_usd_cap = 2.0\n" + PROFILE)
    src = tmp_path / "co"
    src.mkdir()
    cfg = build_instance_config(_view(budget_usd=5.0), "n", prof, src)
    assert cfg.max_cost_usd == 2.0


def test_multi_objective_rejected(tmp_path):
    prof = _profile(tmp_path)
    with pytest.raises(ValueError, match="multi-objective"):
        build_instance_raw(_view(objectives=["code_tokens", "mathlib_dup"]),
                           "n", prof, "x")


def test_missing_prompt_mapping_rejected(tmp_path):
    prof = _profile(tmp_path)
    with pytest.raises(ValueError, match="no mapping for objective"):
        build_instance_raw(_view(objectives=["mathlib_dup"]), "n", prof, "x")


def test_missing_required_key_rejected(tmp_path):
    with pytest.raises(ValueError, match="prompts"):
        _profile(tmp_path, "[verify]\n"
                           "tier='fast'\ncontract_cmd='c'\n"
                           "metrics_measure_cmd='m'\nmetrics_diff_cmd='d'\n")
    with pytest.raises(ValueError, match="verify"):
        _profile(tmp_path, "[prompts]\ncode_tokens='p'\n")


def test_profile_declared_deletions_rejected(tmp_path):
    with pytest.raises(ValueError, match="declared_deletions"):
        _profile(tmp_path, PROFILE + "[task]\ndeclared_deletions = ['x']\n")


def test_dump_roundtrip(tmp_path):
    prof = _profile(tmp_path, PROFILE + "\n[budget]\nmax_turns = 9\n"
                    "[budget.rates]\ninput = 1.0\noutput = 2.0\n"
                    "cache_read = 0.1\ncache_write = 0.2\n")
    # Non-ASCII values (accented Latin + a non-BMP emoji) cover _toml_value's
    # ensure_ascii=False: emoji are the typical trigger of surrogate-pair escapes
    # and would blow up here on regression
    raw = build_instance_raw(_view(config="projé😀.toml"), "n", prof,
                             "/sandbox/checkout")
    assert tomllib.loads(dump_config_toml(raw)) == raw


def _all_profiles():
    return sorted(PROFILES_DIR.rglob("*.toml"))


def test_profiles_dir_layout():
    names = {p.relative_to(PROFILES_DIR).as_posix() for p in _all_profiles()}
    assert names == {"default.toml"} | {
        f"ablations/{n}.toml"
        for n in ("advisory", "none", "l0", "l1", "l2", "theorem-level")}


@pytest.mark.parametrize("path", _all_profiles(),
                         ids=lambda p: p.relative_to(PROFILES_DIR).as_posix())
def test_shipped_profile_loads_and_prompts_exist(path, tmp_path):
    """Every shipped profile loads, every referenced prompt template exists, and the
    merged config passes config validation for every objective it maps."""
    p = load_profile(path)
    assert p.keep_checkout is True
    assert set(p.prompts) == {"code_tokens", "mathlib_dup", "blueprint_deviation",
                              "import_closure", "deprecated_refs",
                              "elab_heartbeats"}
    for obj, template in p.prompts.items():
        assert (ROOT / template).is_file(), template
        src = tmp_path / obj
        src.mkdir()
        cfg = build_instance_config(_view(objectives=[obj]), "n", p, src)
        assert cfg.prompt_template == template


def _assert_parity(arm_name, *, top_exempt=frozenset(),
                   task_exempt=frozenset()):
    """Generic guard: a profile equals default.toml key by key except for the declared
    exemptions, so every ablation/experiment arm stays comparable. `top_exempt`
    exempts whole top-level keys (e.g. the naive arm's [prompts]/[reward]);
    `task_exempt` only exempts keys inside [task] (e.g. the theorem-level arm's
    edit_scope). The [task] comparison only subtracts on the arm side: if the
    control side unexpectedly grows the same key it must still fail, not be let
    through by a no-op subtraction."""
    control = tomllib.loads(
        (PROFILES_DIR / "default.toml").read_text(encoding="utf-8"))
    arm = tomllib.loads(
        (PROFILES_DIR / arm_name).read_text(encoding="utf-8"))

    assert set(control) - top_exempt == set(arm) - top_exempt
    for key in set(control) - top_exempt - {"task"}:
        assert control[key] == arm[key], f"field drift: {key}"

    if "task" in set(control) - top_exempt:
        assert set(control["task"]) == set(arm["task"]) - task_exempt
        for key in set(control["task"]):
            assert control["task"][key] == arm["task"][key], \
                f"field drift: task.{key}"

    return control, arm


def test_naive_profile_parity_with_control():
    """Comparability guard: ablations/none.toml equals default.toml except for
    [prompts] (different template paths) and [reward] (naive keeps only the ablation
    key, no hard_flags/epsilon/noise_band). The two arms may only differ in the
    judgement layer and prompt wording; drift in sandbox/verify/budget/agent/task
    machine fields would make results incomparable and must be caught in CI."""
    control, naive = _assert_parity("ablations/none.toml",
                                    top_exempt={"prompts", "reward"})

    # naive's [reward] only carries the ablation marker, never any judgement-layer
    # key names (hard_flags/epsilon/noise_band are contract knowledge themselves)
    assert naive["reward"] == {"ablation": "naive"}
    # conversely the control must not have an ablation key (not an ablation arm)
    assert "ablation" not in control["reward"]

    # [prompts] may only differ in objective -> template path; every objective of
    # the control has a naive variant.
    assert set(naive["prompts"]) == set(control["prompts"])
    for obj, template in naive["prompts"].items():
        assert template != control["prompts"][obj]
        assert "naive" in template
        assert (ROOT / template).is_file()


@pytest.mark.parametrize("arm,ablation,suffix,contract_free", [
    ("ablations/advisory.toml", "advisory", None, False),
    ("ablations/l0.toml", "naive", "vanilla", False),
    ("ablations/l1.toml", "advisory", "l1", True),
    ("ablations/l2.toml", "advisory", "l2", True),
])
def test_ablation_arm_parity_with_control(arm, ablation, suffix, contract_free):
    """Advisory/L0/L1/L2 only differ from the default profile in their condition-
    defining keys: [reward].ablation, the prompt templates and
    [task].prompt_contract_free; the remaining [reward] keys stay identical (recorded
    but not judged)."""
    control, a = _assert_parity(
        arm, top_exempt={"prompts", "reward"},
        task_exempt={"prompt_contract_free"} if contract_free else frozenset())
    assert a["reward"] == {**control["reward"], "ablation": ablation}
    assert a["task"].get("prompt_contract_free", False) is contract_free
    if suffix is None:
        assert a["prompts"] == control["prompts"]
    else:
        assert set(a["prompts"]) == set(control["prompts"])
        for obj, template in a["prompts"].items():
            assert template == f"src/opal/harness/prompts/{obj}_{suffix}.md"


def test_tl_profile_parity_with_control():
    """Theorem-level baseline guard: ablations/theorem-level.toml may differ from
    default.toml only in [task].edit_scope (the scope restriction of the
    theorem-level arm); the two arms may only diverge in edit scope, and drift in
    sandbox/verify/budget/agent/prompts/reward machine fields would make results
    incomparable and must be caught in CI."""
    control, tl = _assert_parity("ablations/theorem-level.toml",
                                 task_exempt={"edit_scope"})

    # the control carries no edit_scope (default scope); the TL arm restricts it to
    # theorem level explicitly
    assert "edit_scope" not in control["task"]
    assert tl["task"]["edit_scope"] == "theorem"


def test_naive_profile_build_instance_config(tmp_path):
    """load_profile + build_instance_config on the real ablations/none.toml
    [reward]/[prompts]/[verify] sections: the naive ablation marker and the gate
    evidence command (contract_cmd) must reach HarnessConfig unchanged. The cli-side
    dump sanitization/reduced mounts are another layer downstream; this only checks
    that the profile -> config merge does not drop ablation or contract_cmd.

    The dir source must exist (validated at load), hence tmp_path.
    """
    profile = load_profile(PROFILES_DIR / "ablations" / "none.toml")
    src = tmp_path / "checkout"
    src.mkdir()

    cfg = build_instance_config(_view(), "n", profile, src)

    assert cfg.reward_ablation == "naive"
    assert cfg.prompt_template == (
        "src/opal/harness/prompts/golf_code_tokens_naive.md")
    assert cfg.tier == "env"
    assert cfg.contract_cmd
    assert cfg.verify_provider == "docker"
    assert cfg.source_kind == "dir" and cfg.source_path == str(src)
