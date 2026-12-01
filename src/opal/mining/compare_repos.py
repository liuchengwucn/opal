"""Blueprint projects vs. mathlib: six-tendency distribution comparison
(one-off analysis script, not a regular pipeline stage).

Background: `analyze.py` is mathlib-specific (the post-port window cutoff is
based on the mathlib3->4 port timeline, the landing-latency measurement is
based on bors close semantics, and the report text hardcodes "mathlib4"), so it
cannot be applied to blueprint projects directly: those projects have no port
era and do not land PRs through bors. This module therefore reuses only the
generic statistics helpers from `analyze.py` (`build_frame` /
`prefix_distribution` / `subcategory_stats` / `coverage_stats`) and none of
`filter_post_port` / `latency_analysis` / `render_report` / figure generation.

Usage:
    python -m opal.mining.compare_repos
Reads data/commits_classified.jsonl (mathlib, filtered from POST_PORT_START)
and data/blueprint/{pfr,carleson,sphere-eversion}/commits_classified.jsonl,
and writes reports/blueprint-projects-analysis.md.
"""
import random
from pathlib import Path

import pandas as pd

from opal.mining.analyze import (
    SUBCATEGORY_LABELS, build_frame, coverage_stats,
    filter_post_port, prefix_distribution, subcategory_stats,
)
from opal.mining.classify import ENGINEERING_PREFIXES
from opal.mining.meta import read_jsonl

DEFAULT_PROJECTS = ["pfr", "carleson", "sphere-eversion"]


def load_project(commits_path, prs_path=None):
    """Read one project's classified commits (plus optional PR metadata) and
    return (meta, df)."""
    meta, commits = read_jsonl(commits_path)
    prs = []
    if prs_path and Path(prs_path).exists():
        _, prs = read_jsonl(prs_path)
    df = build_frame(commits, prs)
    return meta, df


def six_tendency_coverage(df):
    """Share of engineering (chore/refactor/perf) commits that hit at least one
    of the six tendency labels.

    Key difference from `analyze.coverage_stats`: the latter counts "any
    subcategory label", *including* the infra/port-cleanup/docs-style noise
    categories. Noise inflation differs across projects (port-cleanup exists
    only in mathlib by construction), so cross-project comparisons must use
    this function's like-for-like six-tendency scope."""
    eng = df[df["prefix"].isin(ENGINEERING_PREFIXES)]
    if not len(eng):
        return {"n_eng": 0, "n_labeled_6": 0, "pct_labeled_6": None, "pct_unlabeled_6": None}
    hit6 = eng["subcategories"].apply(lambda s: bool(set(s) & set(SUBCATEGORY_LABELS)))
    n_labeled = int(hit6.sum())
    pct = round(n_labeled / len(eng) * 100, 1)
    return {"n_eng": len(eng), "n_labeled_6": n_labeled,
            "pct_labeled_6": pct, "pct_unlabeled_6": round(100 - pct, 1)}


def off_convention_share(df):
    """Among commits hit by a six-tendency label, the share that falls outside
    the engineering (chore/refactor/perf) prefixes, including free-form
    messages with no prefix at all. The rules scan the full subject and ignore
    the prefix, so on projects with low conventional-commit adoption this share
    is far higher than on mathlib; that is itself evidence of a maintenance-
    culture difference, not a rule defect."""
    has_label = df["subcategories"].apply(lambda s: bool(set(s) & set(SUBCATEGORY_LABELS)))
    labeled = df[has_label]
    if not len(labeled):
        return {"n_labeled_6": 0, "n_off_convention": 0, "pct_off_convention": None}
    off = labeled[~labeled["prefix"].isin(ENGINEERING_PREFIXES)]
    return {
        "n_labeled_6": len(labeled),
        "n_off_convention": len(off),
        "pct_off_convention": round(len(off) / len(labeled) * 100, 1),
    }


def project_summary(name, df):
    """Core summary: commit count, engineering-prefix share, six-label
    coverage, and the six-tendency distribution."""
    cov = coverage_stats(df)
    eng = df[df["prefix"].isin(ENGINEERING_PREFIXES)]
    any_prefix = df["prefix"].notna().sum()
    return {
        "name": name,
        "n_commits": len(df),
        "n_any_prefix": int(any_prefix),
        "pct_any_prefix": round(any_prefix / len(df) * 100, 1) if len(df) else 0.0,
        "n_engineering": len(eng),
        "pct_engineering": round(len(eng) / len(df) * 100, 1) if len(df) else 0.0,
        "n_labeled": cov["n_labeled"],
        "pct_labeled": cov["pct_labeled"],
        "pct_unlabeled": round(100 - cov["pct_labeled"], 1) if len(eng) else None,
        "coverage_6": six_tendency_coverage(df),
        "pr_coverage_pct": round(df["pr_number"].notna().mean() * 100, 1) if len(df) else 0.0,
        "prefix_dist": prefix_distribution(df),
        "sub_stats": subcategory_stats(df),
        "off_convention": off_convention_share(df),
    }


def sample_unlabeled(df, n=20, seed=42):
    """Random sample of engineering-prefix commits not hit by any of the six
    tendency labels, for manual inspection.

    The scope matches the overview table's "six-tendency unlabeled share": a
    commit enters the pool as soon as it misses all six tendency labels, even
    if a noise label (infra/docs-style/...) matched; noise labels are returned
    alongside each row for reference."""
    eng = df[df["prefix"].isin(ENGINEERING_PREFIXES)]
    unlabeled = eng[eng["subcategories"].apply(
        lambda s: not set(s) & set(SUBCATEGORY_LABELS))]
    if not len(unlabeled):
        return []
    rng = random.Random(seed)
    idx = rng.sample(list(unlabeled.index), min(n, len(unlabeled)))
    return unlabeled.loc[idx, ["sha", "subject", "subcategories"]].to_dict("records")


def load_mathlib_baseline(commits_path="data/commits_classified.jsonl",
                          prs_path="data/prs.jsonl"):
    _, df = load_project(commits_path, prs_path)
    return filter_post_port(df)


def _tendency_pct_table(summaries):
    """Six tendencies: label hits as a percentage of *all* commits of the
    project (denominator = n_commits, not n_engineering). The rules scan every
    commit subject regardless of prefix (existing behavior of
    `subcategory_stats`), so using n_engineering as the denominator would
    produce >100% shares on projects with low prefix adoption. Multi-label
    commits can make a project's row sum exceed 100%."""
    rows = {}
    for s in summaries:
        n_total = s["n_commits"] or 1
        row = {}
        for label in SUBCATEGORY_LABELS:
            n = int(s["sub_stats"].loc[label, "n"]) if label in s["sub_stats"].index else 0
            row[label] = round(n / n_total * 100, 1)
        rows[s["name"]] = row
    return pd.DataFrame(rows).T


def render_report(summaries, mathlib_summary, unlabeled_samples):
    lines = [
        "# Blueprint projects vs. mathlib: commit-mining comparison",
        "",
        "The C1 mining pipeline (ingest -> enrich -> classify) applied to"
        " blueprint projects, compared against the mathlib post-port baseline"
        " (`reports/c1-analysis.md`). The classifier was calibrated on mathlib's"
        " commit conventions and is applied here **without any re-tuning**; the"
        " unlabeled shares below are therefore themselves a finding about"
        " maintenance-culture differences, not evidence of a rule defect.",
        "",
        "## Overview",
        "",
        "| project | commits | any conventional-commit prefix | engineering"
        " (chore/refactor/perf) | six-tendency hit rate (of engineering) |"
        " **six-tendency unlabeled (of engineering)** | any-label hit rate"
        " (incl. noise, reference) | with PR number |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for s in [mathlib_summary] + summaries:
        c6 = s["coverage_6"]
        pct_l6 = "n/a" if c6["pct_labeled_6"] is None else f"{c6['pct_labeled_6']}%"
        pct_u6 = "n/a" if c6["pct_unlabeled_6"] is None else f"{c6['pct_unlabeled_6']}%"
        lines.append(
            f"| {s['name']} | {s['n_commits']} | {s['pct_any_prefix']}% | "
            f"{s['pct_engineering']}% (n={s['n_engineering']}) | {pct_l6} "
            f"(n={c6['n_labeled_6']}) | **{pct_u6}** | {s['pct_labeled']}% "
            f"(n={s['n_labeled']}) | {s['pr_coverage_pct']}% |"
        )
    lines += [
        "",
        "Note: `any prefix` = share of commit subjects matching any"
        " conventional-commit prefix (feat/chore/refactor/fix/doc/perf/test/"
        "style/ci/build), measuring adoption of the convention itself (mathlib"
        " is close to 100%, which is what the classifier relies on).",
        "",
        "**Scope warning (the two coverage columns differ)**: the six-tendency"
        " column counts only the six tendency labels and is the like-for-like"
        " cross-project measure used throughout this report; the any-label"
        " column additionally includes the infra/port-cleanup/docs-style noise"
        " categories, whose inflation differs across projects (port-cleanup"
        " exists only in mathlib), so it must not be compared across projects"
        " and is kept only for reference against the coverage disclosure in"
        " `c1-analysis.md`.",
        "",
        "## Six-tendency label distribution (percent of all commits; rows may"
        " sum past 100% due to multi-labeling)",
        "",
        _tendency_pct_table([mathlib_summary] + summaries).round(1).to_markdown(),
        "",
        "## Six-tendency hits landing outside the engineering prefixes",
        "",
        "| project | six-tendency hits | outside chore/refactor/perf (incl. no"
        " prefix) | **share** |",
        "|---|---:|---:|---:|",
    ]
    for s in [mathlib_summary] + summaries:
        oc = s["off_convention"]
        pct = "n/a" if oc["pct_off_convention"] is None else f"{oc['pct_off_convention']}%"
        lines.append(f"| {s['name']} | {oc['n_labeled_6']} | {oc['n_off_convention']} | **{pct}** |")
    lines += [
        "",
        "Reading: mathlib is the baseline (~20% even at near-total convention"
        " adoption, because the rules ignore the prefix); a markedly higher"
        " share on a blueprint project means its maintainers perform the same"
        " engineering actions in free-form commits, i.e. the adoption of the"
        " convention itself is a more basic layer of culture difference than"
        " the tendency shares.",
        "",
        "## Per-project six-tendency diff-shape medians (reference only; many"
        " cells have very small n)",
        "",
    ]
    for s in summaries:
        lines.append(f"### {s['name']} (n_engineering={s['n_engineering']})")
        lines.append("")
        if len(s["sub_stats"]):
            lines.append(s["sub_stats"].round(2).to_markdown())
        else:
            lines.append("(no six-tendency rule hits in this project)")
        lines.append("")
    lines += [
        "## Appendix: engineering-prefix commits with no six-tendency label"
        " (up to 20 per project, seed=42)",
        "",
        "For manual inspection: does a systematic new maintenance category"
        " exist, or is it the same semantics under different wording? Noise"
        " labels, when present, are appended in brackets.",
        "",
    ]
    for name, rows in unlabeled_samples.items():
        lines.append(f"### {name}")
        lines.append("")
        if rows:
            for r in rows:
                noise = f"  [{', '.join(r['subcategories'])}]" if r.get("subcategories") else ""
                lines.append(f"- `{r['sha'][:8]}` {r['subject']}{noise}")
        else:
            lines.append("(no unlabeled engineering commits, or no engineering commits at all)")
        lines.append("")
    return "\n".join(lines)


def run_compare(data_dir="data", report_dir="reports", projects=None):
    projects = projects or DEFAULT_PROJECTS
    mathlib_summary = project_summary("mathlib (post-port baseline)",
                                      load_mathlib_baseline(
                                          Path(data_dir) / "commits_classified.jsonl",
                                          Path(data_dir) / "prs.jsonl"))
    summaries = []
    unlabeled_samples = {}
    for name in projects:
        proj_dir = Path(data_dir) / "blueprint" / name
        _, df = load_project(proj_dir / "commits_classified.jsonl", proj_dir / "prs.jsonl")
        s = project_summary(name, df)
        summaries.append(s)
        unlabeled_samples[name] = sample_unlabeled(df)
    md = render_report(summaries, mathlib_summary, unlabeled_samples)
    report_dir = Path(report_dir)
    report_dir.mkdir(parents=True, exist_ok=True)
    out = report_dir / "blueprint-projects-analysis.md"
    out.write_text(md, encoding="utf-8")
    return out


if __name__ == "__main__":
    path = run_compare()
    print(f"compare_repos: report -> {path}")
