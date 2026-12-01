"""Task instance schema tests."""
import json
from pathlib import Path

import pytest

from opal.bench.schema import (AGENT_VISIBLE_FIELDS, TaskInstance, load_instance,
                                load_instances, save_instance)

SHA = "a" * 40
FIXTURES = Path(__file__).parent / "fixtures" / "bench"


def _inst(**kw):
    base = dict(project="pfr", base_commit=SHA, toolchain="leanprover/lean4:v4.32.0-rc1",
                source="wild", objectives=["mathlib_dup"], scope_hint="dedup these",
                scope_strength="exact", config="configs/bench/pfr.toml",
                repo="teorth/pfr")
    base.update(kw)
    return TaskInstance(**base)


def test_roundtrip(tmp_path):
    inst = _inst()
    assert inst.repo == "teorth/pfr"
    path = save_instance(inst, tmp_path)
    assert path.name == f"pfr-wild-mathlib_dup-exact-{SHA[:8]}.json"
    assert load_instance(path) == inst
    assert load_instances(tmp_path) == [inst]


def test_save_instance_warns_on_overwrite(tmp_path, capsys):
    inst = _inst()
    save_instance(inst, tmp_path)
    out = capsys.readouterr().out
    assert "overwrite:" not in out
    save_instance(inst, tmp_path)
    out = capsys.readouterr().out
    assert f"overwrite: {inst.instance_id}.json" in out


def test_v1_load_without_repo_key(tmp_path):
    """A v1 instance JSON without the repo key still loads; repo defaults to ""."""
    d = dict(project="pfr", base_commit=SHA,
             toolchain="leanprover/lean4:v4.32.0-rc1", source="wild",
             objectives=["mathlib_dup"], scope_hint="dedup these",
             scope_strength="exact", config="configs/bench/pfr.toml",
             schema_version=1)
    path = tmp_path / "v1.json"
    path.write_text(json.dumps(d), encoding="utf-8")
    inst = load_instance(path)
    assert inst.repo == ""
    assert inst.schema_version == 1
    assert inst.peak_mem_gb is None and inst.peak_mem_source is None


def test_mined_requires_human_ref():
    with pytest.raises(ValueError, match="human_ref"):
        _inst(source="mined").validate()
    _inst(source="mined", human_ref={"commit": "b" * 40, "subject": "golf",
                                     "delta_R": {"code_tokens": -50}}).validate()


def test_agent_view_strips_answer():
    """agent_view() removes human_ref (answer commit sha) and provenance
    (construction intermediates)."""
    inst = _inst(source="mined",
                 human_ref={"commit": "b" * 40, "subject": "golf",
                            "delta_R": {"code_tokens": -50}},
                 provenance={"mined_from": "commit-log", "stage": 3})
    view = inst.agent_view()
    assert "human_ref" not in view
    assert "provenance" not in view
    assert set(view.keys()) == set(AGENT_VISIBLE_FIELDS)


def test_visibility_partition_is_exhaustive():
    from dataclasses import fields
    assert set(AGENT_VISIBLE_FIELDS) | {"human_ref", "provenance"} == \
           {f.name for f in fields(TaskInstance)}


@pytest.mark.parametrize("kw", [
    dict(source="A"),
    dict(source="other"),
    dict(objectives=[]),
    dict(objectives=["not_a_metric"]),
    dict(scope_strength="fuzzy"),
    dict(base_commit="deadbeef"),
    dict(budget_usd=0),
])
def test_validation_rejects(kw):
    with pytest.raises(ValueError):
        _inst(**kw).validate()


def test_instance_id_distinguishes_scope_variants(tmp_path):
    exact = _inst(scope_strength="exact")
    open_ = _inst(scope_strength="open", scope_hint="find them yourself")
    assert exact.instance_id != open_.instance_id
    save_instance(exact, tmp_path)
    save_instance(open_, tmp_path)
    assert len(list(tmp_path.glob("*.json"))) == 2


def test_sibling_commits_distinct_ids(tmp_path):
    """Mined sibling golf commits (same base/objective/scope, different human
    solution sha) get distinct instance_ids via the human_ref suffix, so both
    instances coexist without overwriting each other."""
    ref = dict(objectives=["code_tokens"], scope_strength="module")
    sib1 = _inst(source="mined", human_ref={"commit": "b" * 40, "subject": "golf a",
                                            "delta_R": {"code_tokens": -50}}, **ref)
    sib2 = _inst(source="mined", human_ref={"commit": "c" * 40, "subject": "golf b",
                                            "delta_R": {"code_tokens": -30}}, **ref)
    assert sib1.instance_id != sib2.instance_id
    assert sib1.instance_id.endswith(f"-h{'b' * 8}")
    save_instance(sib1, tmp_path)
    save_instance(sib2, tmp_path)
    assert len(list(tmp_path.glob("*.json"))) == 2
    # Wild id format: no human_ref, no -h suffix
    w_inst = _inst()
    assert "-h" not in w_inst.instance_id
    assert w_inst.instance_id == f"pfr-wild-mathlib_dup-exact-{SHA[:8]}"


def test_public_id_hides_human_ref_sha():
    """public_id omits the answer commit prefix from instance_id so it cannot
    leak to the agent via sandbox paths."""
    inst = _inst(source="mined", human_ref={"commit": "b" * 40, "subject": "golf",
                                            "delta_R": {"code_tokens": -50}})
    assert ("b" * 8) in inst.instance_id
    assert ("b" * 8) not in inst.public_id
    assert inst.public_id.startswith(inst.instance_id.rsplit("-h", 1)[0] + "-x")


def test_public_id_distinguishes_siblings():
    """Siblings with the same base key (different answer commits) still get
    different public_ids."""
    ref = dict(source="mined", objectives=["code_tokens"], scope_strength="module")
    sib1 = _inst(human_ref={"commit": "b" * 40, "subject": "golf a",
                            "delta_R": {"code_tokens": -50}}, **ref)
    sib2 = _inst(human_ref={"commit": "c" * 40, "subject": "golf b",
                            "delta_R": {"code_tokens": -30}}, **ref)
    assert sib1.public_id != sib2.public_id


def test_public_id_wild_is_instance_id():
    """Wild instances have no human_ref, so public_id equals instance_id."""
    inst = _inst()
    assert inst.public_id == inst.instance_id


def test_public_id_human_ref_without_commit_key():
    """Mined human_ref without a commit key: instance_id has no -h suffix and
    public_id likewise falls back to instance_id."""
    inst = _inst(source="mined", human_ref={"subject": "golf",
                                            "delta_R": {"code_tokens": -50}})
    assert inst.public_id == inst.instance_id


@pytest.mark.parametrize("path", sorted(FIXTURES.glob("*.json")),
                         ids=lambda p: p.stem)
def test_released_instances_load(path):
    """Real released instance files load, their id matches the file name,
    and the agent view hides evaluator-only fields."""
    inst = load_instance(path)
    assert inst.instance_id == path.stem
    assert inst.source in path.stem
    view = inst.agent_view()
    assert "human_ref" not in view and "provenance" not in view
    if inst.source == "mined":
        assert inst.human_ref["commit"][:8] not in inst.public_id


def test_released_fixtures_cover_both_sources():
    sources = {load_instance(p).source for p in FIXTURES.glob("*.json")}
    assert sources == {"mined", "wild"}
