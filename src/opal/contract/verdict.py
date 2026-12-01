"""Verdict rule table: base/patch fingerprint diff -> pass/fail + violation details.

The error value of the three-valued verdict is not produced in this module:
StepError is caught by the cli layer, which writes error directly; reaching
this module means both pipelines ran to completion.
"""
from dataclasses import dataclass, field

from opal.contract.config import STANDARD_AXIOMS, ProjectConfig
from opal.contract.guards import GuardViolation


@dataclass
class Violation:
    rule: int
    kind: str
    detail: str


@dataclass
class Verdict:
    status: str                       # "pass" | "fail"
    violations: list[Violation] = field(default_factory=list)
    drifted_anchors: list[str] = field(default_factory=list)   # data-quality warning, not judged fail


def _anchor_map(fp: dict) -> dict[str, dict]:
    return {a["name"]: a for a in fp["anchors"]}


def _scope_violations(base_fp: dict, patch_fp: dict) -> list[Violation]:
    """Rule 9 (scope, proof-body-only mode): the declaration set and the statement
    fingerprints of all declarations are frozen. A theorem fingerprint covers only
    the type (the proof body is free), a def covers type+value, which aligns exactly
    with the "only the proof body may change" semantics. detail is truncated to the
    first 20 entries so a big repository cannot blow up the report. When both sides
    lack declHashes (an old fingerprint artifact or a placeholder dict) it passes
    silently: deliberately fail-open, so missing data does not cause false positives."""
    v: list[Violation] = []
    bh = base_fp.get("declHashes", {})
    ph = patch_fp.get("declHashes", {})
    removed_d = sorted(set(bh) - set(ph))
    added_d = sorted(set(ph) - set(bh))
    if removed_d:
        v.append(Violation(9, "scope_decl_removed",
                           f"{len(removed_d)}: {removed_d[:20]}"))
    if added_d:
        v.append(Violation(9, "scope_decl_added",
                           f"{len(added_d)}: {added_d[:20]}"))
    changed = sorted(n for n in set(bh) & set(ph) if bh[n] != ph[n])
    if changed:
        v.append(Violation(9, "scope_decl_statement_changed",
                           f"{len(changed)}: {changed[:20]}"))
    return v


def evaluate(
    cfg: ProjectConfig,
    base_fp: dict,
    patch_fp: dict,
    guard_violations: list[GuardViolation],
    base_modules: set[str],
    patch_modules: set[str],
    patch_build_ok: bool,
    patch_build_log: str,
    patch_checker_ok: bool,
    patch_checker_log: str,
    *,
    scope_mode: str = "off",
) -> Verdict:
    """Compare against the rule table and collect the violations.

    Note: sorryDepCount is a repository-wide hygiene net value (a per-anchor sorry
    shows up as sorryAx in the axiom set and goes through rule 4's axiom_regression),
    and it inherits the SCC underestimate caveat documented in the Lean fingerprint
    script.
    """
    v: list[Violation] = []
    base_a, patch_a = _anchor_map(base_fp), _anchor_map(patch_fp)
    whitelist = STANDARD_AXIOMS | cfg.axiom_whitelist

    # Rule 8: build (the most basic gate, judged first: if it does not build the
    # fingerprint is untrustworthy, so return directly; the text guards do not depend
    # on the build and are carried along as independent evidence)
    if not patch_build_ok:
        vs = [Violation(8, "build", patch_build_log[-3000:])]
        vs += [Violation(g.rule, g.kind, g.detail) for g in guard_violations]
        return Verdict("fail", vs)

    # Rule 7: kernel replay
    if not patch_checker_ok:
        v.append(Violation(7, "leanchecker", patch_checker_log[-2000:]))

    # Anchor set = anchors with status=local in base; missing ones are recorded as drifted (not judged fail)
    drifted = [n for n, s in base_fp["anchorStatus"].items() if s == "missing"]
    local_anchors = {n: a for n, a in base_a.items() if a.get("status") == "local"}

    for name, ba in local_anchors.items():
        pa = patch_a.get(name)
        # Rule 1: anchor existence
        if pa is None or pa.get("status") == "missing":
            v.append(Violation(1, "anchor_missing", name))
            continue
        if pa.get("status") != "local":
            v.append(Violation(1, "anchor_moved_out", f"{name} -> {pa.get('status')}"))
            continue
        # Rule 2: statement fingerprint
        if pa["typeHash"] != ba["typeHash"]:
            v.append(Violation(2, "statement_changed", name))
        # Rule 3: definition closure (neither the set nor the per-def hashes may change)
        if sorted(pa["closure"]) != sorted(ba["closure"]):
            v.append(Violation(3, "closure_set_changed", name))
        else:
            for d in ba["closure"]:
                if patch_fp["defHashes"].get(d) != base_fp["defHashes"].get(d):
                    v.append(Violation(3, "closure_def_changed", f"{name}: {d}"))
        # Rule 4: per-node axioms may only improve
        new_axioms = (set(pa["axioms"]) - set(ba["axioms"])) - whitelist
        if new_axioms:
            v.append(Violation(4, "axiom_regression", f"{name}: +{sorted(new_axioms)}"))
        # Rule 5 (docstring sub-item): an anchor's docstring must not be deleted or modified
        if pa.get("docstring") != ba.get("docstring"):
            v.append(Violation(5, "docstring_changed", name))
        # Rule 6 (anchor sub-item): the module of an anchor must be covered by the build
        if pa["module"] not in patch_modules:
            v.append(Violation(6, "anchor_module_not_built", f"{name} ({pa['module']})"))

    # Rule 4 (repository-wide item): the number of sorry-dependent declarations must not grow
    if patch_fp["sorryDepCount"] > base_fp["sorryDepCount"]:
        v.append(Violation(4, "sorry_count_increased",
                           f"{base_fp['sorryDepCount']} -> {patch_fp['sorryDepCount']}"))

    # Rule 5 (guards)
    for g in guard_violations:
        v.append(Violation(g.rule, g.kind, g.detail))

    # Rule 6 (repository-wide item): the build module set must not shrink
    removed = base_modules - patch_modules
    if removed:
        v.append(Violation(6, "modules_dropped_from_build", str(sorted(removed))))

    # Rule 9 (scope, proof-body-only mode)
    if scope_mode == "proof-body-only":
        v += _scope_violations(base_fp, patch_fp)

    return Verdict("fail" if v else "pass", v, drifted_anchors=drifted)


def render_markdown(verdict: Verdict, project: str) -> str:
    lines = [f"# OPAL Contract Check Report: {project}", "",
             f"**Verdict: {verdict.status.upper()}**", ""]
    if verdict.violations:
        # A detail containing a newline or "|" (typically the log tail of rule 7/8)
        # would break the table, so the cell degrades to a placeholder and the full
        # text goes into a code block after the table.
        overflow: list[tuple[Violation, str]] = []
        lines += ["| Rule | Kind | Detail |", "|---|---|---|"]
        for x in verdict.violations:
            if "\n" in x.detail or "|" in x.detail:
                overflow.append((x, x.detail))
                cell = "see log below"
            else:
                cell = x.detail
            lines.append(f"| {x.rule} | {x.kind} | {cell} |")
        lines.append("")
        for x, detail in overflow:
            lines += [f"### Rule {x.rule} ({x.kind}) log", "",
                      "```", detail, "```", ""]
    if verdict.drifted_anchors:
        lines += ["## Drifted anchors (data-quality warning, not judged fail)", ""]
        lines += [f"- {n}" for n in verdict.drifted_anchors]
        lines.append("")
    return "\n".join(lines) + "\n"
