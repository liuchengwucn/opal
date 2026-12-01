from opal.mining.classify import (
    parse_prefix, extract_pr_number, load_rules, subcategories, classify_commit,
)


def test_parse_prefix_with_scope():
    assert parse_prefix("chore(Order/Basic): move Pi orders (#40658)") == ("chore", "Order/Basic")


def test_parse_prefix_without_scope():
    assert parse_prefix("perf: add a shortcut instance (#40750)") == ("perf", None)


def test_parse_prefix_unknown():
    assert parse_prefix("Merge branch 'master'") == (None, None)
    assert parse_prefix("update readme") == (None, None)


def test_parse_prefix_bors_wrapper():
    assert parse_prefix("[Merged by Bors] - chore(Algebra): golf (#123)") == ("chore", "Algebra")
    assert parse_prefix("[Merged by Bors] - feat: add lemma (#456)") == ("feat", None)


def test_extract_pr_number():
    assert extract_pr_number("chore: golf proofs (#41307)") == 41307
    assert extract_pr_number("no pr here") is None
    # take the last parenthesized PR number (the message may reference other PRs)
    assert extract_pr_number("chore: follow up (#100) (#41000)") == 41000


def test_rules_cover_nine_labels():
    rules = load_rules()
    assert {label for label, _ in rules} == {
        "golf", "move-split", "remove-dedup", "generalize", "api-consistency", "perf",
        "infra", "port-cleanup", "docs-style",
    }


def test_subcategories_real_samples():
    rules = load_rules()
    cases = {
        "chore(Combinatorics): golf `IsAcyclic.path_unique` (#40818)": "golf",
        "refactor(Order/Basic): move Pi & Prop orders to a new file (#40658)": "move-split",
        "chore(FieldTheory/IsGaloisGroup): split file by imports (#40942)": "move-split",
        "chore: remove some redundant classical (#41497)": "remove-dedup",
        "refactor(LinearAlgebra): generalize Matrix.rank to semirings (#39158)": "generalize",
        "refactor(Algebra): weaken NormalizationMonoid (#34179)": "generalize",
        "refactor: make {Con,AddCon}.congr match Quotient.congr (#40819)": "api-consistency",
        "perf(Data/DFinsupp/Defs): use fast_instance% (#39929)": "perf",
    }
    for subject, expected in cases.items():
        assert expected in subcategories(subject, rules), subject


def test_subcategories_expanded_keywords():
    """Patterns missed by the first rule set (found via word-frequency analysis of unlabeled commits)."""
    rules = load_rules()
    cases = {
        # golf synonyms
        "chore: tidy various files (#12345)": "golf",
        "chore(Analysis): simplify proof of foo (#12346)": "golf",
        "chore: shorten some proofs (#12347)": "golf",
        # import slimming goes to move-split
        "chore: reduce imports in Mathlib.Order (#12348)": "move-split",
        "chore: minimize imports with shake (#12349)": "move-split",
        # redefine/unify go to api-consistency
        "refactor: redefine `Polynomial.degree` (#12350)": "api-consistency",
        "chore: unify naming of foo and bar (#12351)": "api-consistency",
        # infra label: dependency/toolchain chores
        "chore: update mathlib dependencies (#12352)": "infra",
        "chore: bump toolchain to v4.10.0 (#12353)": "infra",
        "chore: update nolints.json (#12354)": "infra",
        "chore: backports for leanprover/lean4#4814 (#12355)": "infra",
        # port-cleanup label: port leftovers
        "chore: address porting notes in Mathlib.Data.Set (#12356)": "port-cleanup",
    }
    for subject, expected in cases.items():
        assert expected in subcategories(subject, rules), subject


def test_infra_does_not_leak_into_six_tendencies():
    rules = load_rules()
    subs = subcategories("chore: update mathlib dependencies (#12352)", rules)
    assert subs == ["infra"]


def test_subcategories_from_tail_composition_analysis():
    """Second round of rule expansion, driven by an LLM breakdown of 200 unlabeled-tail commits."""
    rules = load_rules()
    cases = {
        # docs-style: documentation/formatting noise (new label)
        "chore: fix typo in docstring of Foo (#18739)": "docs-style",
        "chore(whitespace): lots of whitespace (#22838)": "docs-style",
        "chore: fix spelling mistakes (#24857)": "docs-style",
        # infra: CI/bot/linter/adaptations
        "chore: run 'cache get' twice in CI (#7129)": "infra",
        "chore: update github actions (#11467)": "infra",
        "chore: adaptations for batteries#1700 (#39398)": "infra",
        "chore: adapt to multiple goal linter 3 (#12372)": "infra",
        # golf: action forms of use/replace + tactic name
        "chore(*): use gcongr (#24720)": "golf",
        "chore: replace uses of `aesop` with `simp` (#35945)": "golf",
        # api-consistency: namespace/notation/to_additive
        "chore: eliminate `multiplicity` namespace (#19623)": "api-consistency",
        "chore: introduce notation for `AlternatingMap` (#8697)": "api-consistency",
        "chore(GroupTheory): fix to_additive names (#15293)": "api-consistency",
        # move-split: import hygiene
        "chore: don't import Field in Algebra.Ring.Equiv (#11881)": "move-split",
        "chore: delay importing ultrafilters (#18328)": "move-split",
    }
    for subject, expected in cases.items():
        assert expected in subcategories(subject, rules), subject
    # tagging with @[gcongr] is not golf
    assert "golf" not in subcategories(
        "chore(Order): add two `gcongr` attrs (#28850)", rules)


def test_rules_fixed_from_haiku_validation_misses():
    """Three rule defects exposed by blind LLM annotation of a validation sample."""
    rules = load_rules()
    # removing an expired deprecation is remove-dedup; the adjective "deprecated" must not trigger api-consistency
    subs = subcategories("chore: remove March 2025 deprecated declarations (#32990)", rules)
    assert "api-consistency" not in subs and "remove-dedup" in subs
    # action forms still trigger
    assert "api-consistency" in subcategories("chore: deprecate Foo.bar (#27635)", rules)
    # mathport leftovers go to port-cleanup
    assert "port-cleanup" in subcategories("chore: remove two mathport syntax stubs (#14693)", rules)
    # singular nolint also counts as infra
    assert "infra" in subcategories("chore: delete entries from prime nolint file (#35955)", rules)


def test_classify_commit_perf_prefix_implies_perf_label():
    rules = load_rules()
    c = {"subject": "perf: lower instance priority (#40144)", "sha": "x"}
    out = classify_commit(c, rules)
    assert out["prefix"] == "perf"
    assert "perf" in out["subcategories"]
    assert out["pr_number"] == 40144
