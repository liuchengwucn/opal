import copy
import json
from pathlib import Path

from opal.contract.config import ProjectConfig
from opal.contract.verdict import evaluate, render_markdown

FP = json.loads((Path(__file__).parent / "fixtures" / "contract" / "fp_base.json").read_text())
CFG = ProjectConfig(name="mini", root_modules=["MiniBlueprint"], blueprint_src="blueprint/src")
MODULES = {"MiniBlueprint", "MiniBlueprint.Basic", "MiniBlueprint.Extra"}


def _eval(patch_fp, *, guards=(), base_modules=MODULES, patch_modules=MODULES,
          build_ok=True, checker_ok=True, base_fp=FP, scope_mode="off"):
    return evaluate(CFG, base_fp, patch_fp, list(guards), base_modules, patch_modules,
                    build_ok, "log", checker_ok, "log", scope_mode=scope_mode)


def _patched(mutator):
    fp = copy.deepcopy(FP)
    mutator(fp)
    return fp


def test_identical_passes():
    v = _eval(copy.deepcopy(FP))
    assert v.status == "pass" and v.violations == []


def test_rule1_anchor_missing():
    v = _eval(_patched(lambda fp: fp["anchors"].pop(0)))
    assert any(x.rule == 1 for x in v.violations)


def test_rule2_statement_changed():
    v = _eval(_patched(lambda fp: fp["anchors"][0].update(typeHash="0")))
    assert any(x.rule == 2 for x in v.violations)


def test_rule3_closure_def_changed():
    def mut(fp):
        some_def = next(iter(fp["defHashes"]))
        fp["defHashes"][some_def] = "0"
    v = _eval(_patched(mut))
    assert any(x.rule == 3 for x in v.violations)


def test_rule4_new_axiom():
    v = _eval(_patched(lambda fp: fp["anchors"][0]["axioms"].append("Evil.ax")))
    assert any(x.rule == 4 and x.kind == "axiom_regression" for x in v.violations)


def test_rule4_sorry_increase():
    v = _eval(_patched(lambda fp: fp.update(sorryDepCount=fp["sorryDepCount"] + 1)))
    assert any(x.kind == "sorry_count_increased" for x in v.violations)


def test_rule4_whitelisted_axiom_ok():
    cfg = ProjectConfig(name="mini", root_modules=["MiniBlueprint"],
                        blueprint_src="b", axiom_whitelist={"Project.assume"})
    fp = _patched(lambda fp: fp["anchors"][0]["axioms"].append("Project.assume"))
    v = evaluate(cfg, FP, fp, [], MODULES, MODULES, True, "", True, "")
    assert v.status == "pass"


def test_rule5_docstring_deleted():
    v = _eval(_patched(lambda fp: fp["anchors"][0].update(docstring=None)))
    assert any(x.kind == "docstring_changed" for x in v.violations)


def test_rule6_module_dropped():
    v = _eval(copy.deepcopy(FP), patch_modules=MODULES - {"MiniBlueprint.Extra"})
    assert any(x.rule == 6 for x in v.violations)


def test_rule7_checker_failed():
    v = _eval(copy.deepcopy(FP), checker_ok=False)
    assert any(x.rule == 7 for x in v.violations)


def test_rule8_build_failed_short_circuits():
    v = _eval(copy.deepcopy(FP), build_ok=False)
    assert v.status == "fail" and v.violations[0].rule == 8 and len(v.violations) == 1


def test_rule8_carries_guards():
    from opal.contract.guards import GuardViolation
    v = _eval(copy.deepcopy(FP), build_ok=False,
              guards=[GuardViolation("pinned_file", "lean-toolchain: content changed")])
    assert v.violations[0].rule == 8
    assert any(x.rule == 5 and x.kind == "pinned_file" for x in v.violations)


def test_rule1_anchor_moved_out():
    def mut(fp):
        fp["anchors"][0].clear()
        fp["anchors"][0].update(name=FP["anchors"][0]["name"], status="external")
    v = _eval(_patched(mut))
    assert any(x.rule == 1 and x.kind == "anchor_moved_out" for x in v.violations)


def test_rule3_closure_set_changed():
    v = _eval(_patched(lambda fp: fp["anchors"][1]["closure"].append("Evil.new")))
    assert any(x.kind == "closure_set_changed" for x in v.violations)


def test_rule6_anchor_module_not_built():
    v = _eval(_patched(lambda fp: fp["anchors"][0].update(module="Ghost.Module")))
    assert any(x.kind == "anchor_module_not_built" for x in v.violations)


def test_drifted_anchor_warns_not_fails():
    base = copy.deepcopy(FP)
    base["anchorStatus"]["Ghost.gone"] = "missing"
    v = evaluate(CFG, base, copy.deepcopy(FP), [], MODULES, MODULES, True, "", True, "")
    assert v.status == "pass" and v.drifted_anchors == ["Ghost.gone"]


def test_render_markdown_contains_verdict():
    v = _eval(copy.deepcopy(FP))
    assert "PASS" in render_markdown(v, "mini")


def _with_decl_hashes(fp, hashes):
    fp = copy.deepcopy(fp)
    fp["declHashes"] = hashes
    return fp


def test_rule9_off_by_default():
    base = _with_decl_hashes(FP, {"A": "1", "B": "2"})
    patch = _with_decl_hashes(FP, {"A": "1", "B": "999"})
    v = _eval(patch, base_fp=base)
    assert not any(x.rule == 9 for x in v.violations)


def test_rule9_decl_added():
    base = _with_decl_hashes(FP, {"A": "1"})
    patch = _with_decl_hashes(FP, {"A": "1", "B": "2"})
    v = _eval(patch, base_fp=base, scope_mode="proof-body-only")
    assert any(x.rule == 9 and x.kind == "scope_decl_added" for x in v.violations)


def test_rule9_decl_removed():
    base = _with_decl_hashes(FP, {"A": "1", "B": "2"})
    patch = _with_decl_hashes(FP, {"A": "1"})
    v = _eval(patch, base_fp=base, scope_mode="proof-body-only")
    assert any(x.rule == 9 and x.kind == "scope_decl_removed" for x in v.violations)


def test_rule9_decl_statement_changed():
    base = _with_decl_hashes(FP, {"A": "1", "B": "2"})
    patch = _with_decl_hashes(FP, {"A": "1", "B": "999"})
    v = _eval(patch, base_fp=base, scope_mode="proof-body-only")
    assert any(x.rule == 9 and x.kind == "scope_decl_statement_changed"
               for x in v.violations)


def test_rule9_pass_when_hashes_equal():
    base = _with_decl_hashes(FP, {"A": "1", "B": "2"})
    patch = _with_decl_hashes(FP, {"A": "1", "B": "2"})
    v = _eval(patch, base_fp=base, scope_mode="proof-body-only")
    assert v.status == "pass"


def test_rule9_both_sides_missing_declhashes_fail_open():
    # Neither side has a declHashes key (old fingerprint artifact / placeholder dict): deliberately fail-open,
    # so missing data does not cause false positives; this is not "checking disabled" but "empty set vs empty set" being trivially equal.
    v = _eval(copy.deepcopy(FP), base_fp=copy.deepcopy(FP),
              scope_mode="proof-body-only")
    assert not any(x.rule == 9 for x in v.violations)


def test_render_markdown_multiline_detail_moves_to_code_block():
    v = _eval(copy.deepcopy(FP), build_ok=False)
    v.violations[0].detail = "line1\nline2 | pipes"
    md = render_markdown(v, "mini")
    assert "| 8 | build | see log below |" in md
    assert "```\nline1\nline2 | pipes\n```" in md
