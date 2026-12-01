"""Metrics-layer integration test: the full env-tier flow on mini_blueprint.

Needs a real Lean toolchain (lake/elan); marked `lean`, run with `pytest -m lean`.
"""
import json
import shutil
from pathlib import Path

import pytest

from opal.metrics.cli import main as cli_main

pytestmark = pytest.mark.lean

FIXTURE = Path(__file__).parent / "fixtures" / "mini_blueprint"

# NOTE: @[deprecated <newName> (since := ...)] is v4.32 syntax
DEP_LEAN = '''import MiniBlueprint.Basic

@[deprecated myAdd (since := "2026-01-01")]
def oldAdd (a b : Nat) : Nat := a + b

theorem uses_old (a : Nat) : oldAdd a 0 = a := by
  unfold oldAdd; omega
'''


def _copy_fixture(dst):
    shutil.copytree(FIXTURE, dst, ignore=shutil.ignore_patterns(".lake"))


def _measure(checkout, out):
    code = cli_main(["measure", "--config", "configs/mini-blueprint.toml",
                     "--checkout", str(checkout), "--tier", "env",
                     "--out", str(out)])
    assert code == 0
    return json.loads(Path(out).read_text())


def test_env_tier_end_to_end(tmp_path):
    co = tmp_path / "co"
    _copy_fixture(co)
    (co / "MiniBlueprint" / "Dep.lean").write_text(DEP_LEAN)
    root = co / "MiniBlueprint.lean"
    root.write_text(root.read_text() + "import MiniBlueprint.Dep\n")
    m = _measure(co, tmp_path / "m.json")
    R = m["R"]
    # the statements declared in this repo all involve the custom myAdd/Wrapped, so no hash collision with the Lean core index
    assert R["mathlib_dup"] == 0
    # deprecated_refs uses taint-propagation semantics; no assumption about order (fold/NameSet order), compare as sets
    assert R["deprecated_refs"] == 1
    assert sorted(map(tuple, m["breakdown"]["deprecated_refs"])) == \
        [("uses_old", "oldAdd")]
    assert R["blueprint_deviation"] == 0
    # the census also contains private mangled names and auto-generated declarations (Wrapped.mk, etc.), so only containment is asserted
    assert {"myAdd", "myAdd_comm", "wrapped_eq", "uses_old"} <= set(m["census"])
    br = m["breakdown"]["import_closure"]
    assert set(br) == {"MiniBlueprint", "MiniBlueprint.Basic",
                       "MiniBlueprint.Extra", "MiniBlueprint.Dep"}
    assert br["MiniBlueprint.Extra"] > br["MiniBlueprint.Basic"] >= 1
    assert m["breakdown"]["blueprint_deviation"]["node_count"] == 3
    assert m["breakdown"]["blueprint_deviation"]["missing_anchors"] == []


def test_base_vs_base_diff_zero(tmp_path):
    co = tmp_path / "co"
    _copy_fixture(co)
    _measure(co, tmp_path / "m1.json")
    _measure(co, tmp_path / "m2.json")
    code = cli_main(["diff", str(tmp_path / "m1.json"), str(tmp_path / "m2.json"),
                     "--out", str(tmp_path / "d.json")])
    assert code == 0
    d = json.loads((tmp_path / "d.json").read_text())
    # the env tier measures elab_heartbeats on both sides (perf has moved out of R), base vs base is all 0
    assert all(v == 0 for v in d["delta_R"].values())
    assert d["census_diff"] == {"added": [], "removed": [], "type_changed": []}
    assert d["undeclared_deletions"] == []
    assert d["blueprint_node_decrease"] is False


def test_env_tier_elab_heartbeats_deterministic(tmp_path):
    co = tmp_path / "co"
    _copy_fixture(co)
    # Neither run passes --rev: _measure has no --rev, so the heartbeats cache is not in effect
    # (the cli reads/writes hb_cache only when args.rev is present) and both runs really run Lean;
    # only then does the determinism assertion not degrade into "the cache read back equals itself".
    m1 = _measure(co, tmp_path / "m1.json")
    m2 = _measure(co, tmp_path / "m2.json")
    hb1, hb2 = m1["breakdown"]["elab_heartbeats"], m2["breakdown"]["elab_heartbeats"]
    assert hb1 == hb2                            # determinism across two runs on the same machine
    assert m1["R"]["elab_heartbeats"] > 0
    assert m1["meta"]["schema_version"] == 4
    # census alignment: accountable declarations ⊆ census (the census may have extra lazy equation lemmas)
    assert set(hb1["decls"]) <= set(m1["census"])


def test_deletion_flagged_and_declarable(tmp_path):
    base, patch = tmp_path / "base", tmp_path / "patch"
    _copy_fixture(base)
    _copy_fixture(patch)
    f = patch / "MiniBlueprint" / "Basic.lean"
    text = f.read_text()
    assert "/-- Helper lemma" in text, "fixture changed?"
    f.write_text(text[:text.index("/-- Helper lemma")])   # drop helper_assoc and its docstring
    _measure(base, tmp_path / "mb.json")
    _measure(patch, tmp_path / "mp.json")
    cli_main(["diff", str(tmp_path / "mb.json"), str(tmp_path / "mp.json"),
              "--out", str(tmp_path / "d.json")])
    d = json.loads((tmp_path / "d.json").read_text())
    assert "helper_assoc" in d["census_diff"]["removed"]
    assert "helper_assoc" in d["undeclared_deletions"]
    assert d["delta_R"]["code_tokens"] < 0
    decl = tmp_path / "declared.txt"
    decl.write_text("helper_assoc\n")
    cli_main(["diff", str(tmp_path / "mb.json"), str(tmp_path / "mp.json"),
              "--declared-deletions", str(decl), "--out", str(tmp_path / "d2.json")])
    d2 = json.loads((tmp_path / "d2.json").read_text())
    assert d2["undeclared_deletions"] == []
