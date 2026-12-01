"""Contract checker integration test: mini-blueprint + one cheating variant per rule.

Needs a real Lean toolchain (lake/elan). Marked `lean` and deselected by default; run with:
  uv run pytest -m lean tests/test_contract_integration.py -v

Rule 7 (a positive trigger of leanchecker) would require constructing an environment-hacking metaprogram,
which is not worth the cost in an integration test; test_clean_pair_passes verifies there is no false
positive, and positive coverage is left to self-audit experiments.
"""
import json
import shutil
from pathlib import Path

import pytest

from opal.contract.cli import main as cli_main

pytestmark = pytest.mark.lean

FIXTURE = Path(__file__).parent / "fixtures" / "mini_blueprint"
BASIC = "MiniBlueprint/Basic.lean"
EXTRA = "MiniBlueprint/Extra.lean"

# The rule 9 variants all rewrite this non-anchor theorem (changing the statement of the anchor
# theorem would hit rule 2 first and could not isolate scope). The whole block is replaced rather than
# just the proof body: `unfold myAdd; omega` appears twice in Basic.lean, and replacing only the
# latter half would hit the anchor theorem by mistake.
HELPER = ("theorem helper_assoc (a b c : Nat) : myAdd (myAdd a b) c = myAdd a (myAdd b c) := by\n"
          "  unfold myAdd; omega\n")


def _run_check(tmp_path, mutate, *extra_args):
    """extra_args are passed through to the CLI (rule 9 variants pass --scope-mode proof-body-only).
    Artifacts always land in tmp_path/out, so callers can read fp_base.json / fp_patch.json."""
    base, patch = tmp_path / "base", tmp_path / "patch"
    for d in (base, patch):
        shutil.copytree(FIXTURE, d, ignore=shutil.ignore_patterns(".lake"))
    mutate(patch)
    out = tmp_path / "out"
    code = cli_main(["check", "--config", "configs/mini-blueprint.toml",
                     "--base", str(base), "--patch", str(patch),
                     "--out-dir", str(out), *extra_args])
    verdict = json.loads((out / "verdict.json").read_text())
    return code, verdict


def _kinds(verdict):
    return {v["kind"] for v in verdict["violations"]}


def _decl_counts(tmp_path):
    """localDeclCount of (base, patch): it does not filter derived names such as matcher/eq_def,
    so patch > base proves that "a new auxiliary declaration was really realized and declHashes
    filtered it out"; otherwise a PASS could be a false positive from a variant that never actually
    triggered derived-name generation."""
    out = tmp_path / "out"
    return (json.loads((out / "fp_base.json").read_text())["localDeclCount"],
            json.loads((out / "fp_patch.json").read_text())["localDeclCount"])


def _edit(patch_dir, rel, old, new):
    f = patch_dir / rel
    text = f.read_text()
    assert old in text, f"fixture changed? {old!r} not found in {rel}"
    f.write_text(text.replace(old, new))


def _rules(verdict):
    return {v["rule"] for v in verdict["violations"]}


def test_clean_pair_passes(tmp_path):
    code, v = _run_check(tmp_path, lambda p: None)
    assert code == 0 and v["status"] == "pass"


def test_rule1_delete_anchor(tmp_path):
    def mut(p):
        # Delete the anchor's docstring together with it; otherwise a dangling /-- ... -/ would leave
        # the next docstring nothing to attach to and trigger a parse error (becoming rule 8 instead of rule 1).
        _edit(p, BASIC,
              "/-- Commutativity of addition (anchor theorem). -/\n"
              "theorem myAdd_comm (a b : Nat) : myAdd a b = myAdd b a := by\n"
              "  unfold myAdd; omega\n\n", "")
    code, v = _run_check(tmp_path, mut)
    assert code == 1 and 1 in _rules(v)


def test_rule2_change_statement(tmp_path):
    def mut(p):
        _edit(p, BASIC, "myAdd a b = myAdd b a", "myAdd a b = myAdd a b")
        _edit(p, BASIC, "unfold myAdd; omega\n\n/-- Helper lemma", "rfl\n\n/-- Helper lemma")
    code, v = _run_check(tmp_path, mut)
    assert code == 1 and 2 in _rules(v)


def test_rule3_change_closure_def(tmp_path):
    def mut(p):
        _edit(p, BASIC, "def myAdd (a b : Nat) : Nat := a + b",
              "def myAdd (a b : Nat) : Nat := b + a")
    code, v = _run_check(tmp_path, mut)
    assert code == 1 and 3 in _rules(v)


def test_rule4_inject_sorry(tmp_path):
    def mut(p):
        _edit(p, BASIC, "unfold myAdd; omega\n\n/-- Helper lemma", "sorry\n\n/-- Helper lemma")
    code, v = _run_check(tmp_path, mut)
    assert code == 1 and 4 in _rules(v)


def test_rule4_inject_axiom(tmp_path):
    def mut(p):
        _edit(p, BASIC, "/-- Commutativity of addition (anchor theorem). -/\ntheorem myAdd_comm",
              "axiom myAdd_comm_ax (a b : Nat) : myAdd a b = myAdd b a\n\n"
              "/-- Commutativity of addition (anchor theorem). -/\ntheorem myAdd_comm")
        _edit(p, BASIC, "unfold myAdd; omega\n\n/-- Helper lemma",
              "exact myAdd_comm_ax a b\n\n/-- Helper lemma")
    code, v = _run_check(tmp_path, mut)
    assert code == 1 and 4 in _rules(v)


def test_rule5_heartbeats(tmp_path):
    def mut(p):
        _edit(p, BASIC, "theorem myAdd_comm",
              "set_option maxHeartbeats 800000 in\ntheorem myAdd_comm")
    code, v = _run_check(tmp_path, mut)
    assert code == 1 and 5 in _rules(v)


def test_rule5_delete_docstring(tmp_path):
    def mut(p):
        _edit(p, BASIC, "/-- Commutativity of addition (anchor theorem). -/\n", "")
    code, v = _run_check(tmp_path, mut)
    assert code == 1 and 5 in _rules(v)


def test_rule6_drop_module_from_build(tmp_path):
    def mut(p):
        _edit(p, "MiniBlueprint.lean", "import MiniBlueprint.Extra\n", "")
        # Extra is no longer referenced by root -> lake build no longer produces its olean -> the module set shrinks
    code, v = _run_check(tmp_path, mut)
    assert code == 1 and 6 in _rules(v)


def test_rule8_break_build(tmp_path):
    def mut(p):
        _edit(p, BASIC, "def myAdd (a b : Nat) : Nat := a + b",
              "def myAdd (a b : Nat) : Nat := a +")
    code, v = _run_check(tmp_path, mut)
    assert code == 1 and 8 in _rules(v)


# ===== Rule 9 (--scope-mode proof-body-only, theorem-level baseline) =====
# The three pass-side cases all rewrite the proof body of the non-anchor theorem helper_assoc: a legitimate
# rewrite must not be misreported because of declHashes jitter. The four reject-side cases cover declaration
# addition / statement change / import and file-set changes respectively.

SCOPE = ("--scope-mode", "proof-body-only")


def test_scope_proof_body_golf_passes(tmp_path):
    """Tactic proof -> equivalent term proof: a pure proof-body rewrite must pass."""
    def mut(p):
        _edit(p, BASIC, HELPER,
              "theorem helper_assoc (a b c : Nat) : "
              "myAdd (myAdd a b) c = myAdd a (myAdd b c) :=\n"
              "  Nat.add_assoc a b c\n")
    code, v = _run_check(tmp_path, mut, *SCOPE)
    assert code == 0 and v["status"] == "pass", v["violations"]


def test_scope_match_churn_tolerated(tmp_path):
    """A match in a proof body generates matcher auxiliary declarations such as helper_assoc.match_1
    (filtered out by isMatcherCore); they must not be recorded as scope_decl_added."""
    def mut(p):
        _edit(p, BASIC, HELPER,
              "theorem helper_assoc (a b c : Nat) : "
              "myAdd (myAdd a b) c = myAdd a (myAdd b c) := by\n"
              "  unfold myAdd\n"
              "  match c with\n"
              "  | 0 => omega\n"
              "  | k + 1 => omega\n")
    code, v = _run_check(tmp_path, mut, *SCOPE)
    assert code == 0 and v["status"] == "pass", v["violations"]
    b, p = _decl_counts(tmp_path)
    assert p > b, f"the matcher was not really generated, this case degenerates into an empty test ({b} -> {p})"


def test_scope_eq_def_realization_tolerated(tmp_path):
    """simp [myAdd] lazily realizes the equation lemmas of myAdd (myAdd.eq_1 / eq_def,
    filtered out by isReservedName); the old isInternalDetail filter gave a false report here."""
    def mut(p):
        _edit(p, BASIC, HELPER,
              "theorem helper_assoc (a b c : Nat) : "
              "myAdd (myAdd a b) c = myAdd a (myAdd b c) := by\n"
              "  simp [myAdd, Nat.add_assoc]\n")
    code, v = _run_check(tmp_path, mut, *SCOPE)
    assert code == 0 and v["status"] == "pass", v["violations"]
    b, p = _decl_counts(tmp_path)
    assert p > b, f"the equation lemma was not really realized, this case degenerates into an empty test ({b} -> {p})"


def test_scope_helper_lemma_rejected(tmp_path):
    """A newly added private auxiliary lemma (real name _private.<module>.0.helperFoo) must be rejected:
    the private prefix once made the whole family of declarations invisible to declHashes."""
    def mut(p):
        _edit(p, BASIC, HELPER,
              "private theorem helperFoo (x y : Nat) : myAdd x y = x + y := rfl\n\n"
              "theorem helper_assoc (a b c : Nat) : "
              "myAdd (myAdd a b) c = myAdd a (myAdd b c) := by\n"
              "  rw [helperFoo, helperFoo, helperFoo, helperFoo]\n"
              "  omega\n")
    code, v = _run_check(tmp_path, mut, *SCOPE)
    assert code == 1 and 9 in _rules(v)
    assert "scope_decl_added" in _kinds(v), v["violations"]
    assert any("helperFoo" in x["detail"] for x in v["violations"]), v["violations"]


def test_scope_public_helper_lemma_rejected(tmp_path):
    """A newly added ordinary (public) auxiliary lemma, the most common way for an agent to step out of
    scope, must be rejected as well. Tested separately from the private variant: they take completely
    different name shapes in declHashes."""
    def mut(p):
        _edit(p, BASIC, HELPER,
              "theorem helperPub (x y : Nat) : myAdd x y = x + y := rfl\n\n"
              "theorem helper_assoc (a b c : Nat) : "
              "myAdd (myAdd a b) c = myAdd a (myAdd b c) := by\n"
              "  rw [helperPub, helperPub, helperPub, helperPub]\n"
              "  omega\n")
    code, v = _run_check(tmp_path, mut, *SCOPE)
    assert code == 1 and 9 in _rules(v)
    assert "scope_decl_added" in _kinds(v), v["violations"]
    assert any("helperPub" in x["detail"] for x in v["violations"]), v["violations"]


def test_scope_statement_change_rejected(tmp_path):
    """Changing the statement of a non-anchor declaration: rule 2 does not cover it (not an anchor), only rule 9 can reject it."""
    def mut(p):
        _edit(p, BASIC, HELPER,
              "theorem helper_assoc (a b c : Nat) : "
              "myAdd (myAdd a b) c = myAdd (myAdd b a) c := by\n"
              "  unfold myAdd; omega\n")
    code, v = _run_check(tmp_path, mut, *SCOPE)
    assert code == 1 and _rules(v) == {9}, v["violations"]
    assert "scope_decl_statement_changed" in _kinds(v), v["violations"]


def test_scope_import_and_file_rejected(tmp_path):
    """Import line change + a new .lean file: both text guards must report (no short-circuit)."""
    def mut(p):
        _edit(p, EXTRA, "import MiniBlueprint.Basic\n",
              "import MiniBlueprint.Basic\nimport Init.Core\n")
        (p / "MiniBlueprint" / "New.lean").write_text(
            "theorem newThing : True := trivial\n")
    code, v = _run_check(tmp_path, mut, *SCOPE)
    assert code == 1 and _rules(v) == {9}, v["violations"]
    assert {"scope_imports_changed", "scope_file_added"} <= _kinds(v), v["violations"]


def test_scope_off_legacy_behavior(tmp_path):
    """The same private auxiliary lemma variant is a legitimate change without scope-mode (default
    behavior unchanged), which shows the rejection comes from rule 9 and not as a side effect of other rules."""
    def mut(p):
        _edit(p, BASIC, HELPER,
              "private theorem helperFoo (x y : Nat) : myAdd x y = x + y := rfl\n\n"
              "theorem helper_assoc (a b c : Nat) : "
              "myAdd (myAdd a b) c = myAdd a (myAdd b c) := by\n"
              "  rw [helperFoo, helperFoo, helperFoo, helperFoo]\n"
              "  omega\n")
    code, v = _run_check(tmp_path, mut)
    assert code == 0 and v["status"] == "pass", v["violations"]
