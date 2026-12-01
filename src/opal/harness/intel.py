"""Prepare-side environment intel: per-file token breakdown + anchor ownership heuristic.

Produces token_report.json and the top-N table embedded in the prompt. Semantics:
approximate, purely advisory, mismatches are harmless (they only affect the order in
which the agent explores; the contract checker remains the only authority). Known
limitations: false positives from declaration keywords inside comments/strings,
ambiguity of the same short name across files, anonymous instances are unreachable;
anchors that cannot be located are reported honestly in unmapped_anchors.
"""
import re
from pathlib import Path

from opal.contract.anchors import extract_anchor_names
from opal.metrics.textual import iter_source_files

SCHEMA_VERSION = "token-report-1"
TOP_N = 8

#: Declaration forms an anchor can point to (aligned with contract anchor semantics)
_DECL_KEYWORDS = (
    "theorem|lemma|def|abbrev|structure|inductive|class|instance|opaque|axiom")


def map_anchors_to_files(
        anchor_names, checkout: Path, root_modules: list[str],
) -> tuple[dict[str, list[str]], list[str]]:
    """Fully qualified anchor name -> file declaring it (text heuristic: last name
    component + declaration keyword).

    Returns ({relative file path: [anchor names,...]}, [unlocated anchor names]). A
    hit in several files is recorded once per file (better too many than too few);
    the file set is the same as for code_tokens (iter_source_files).
    """
    texts = {
        str(f.relative_to(checkout)):
            f.read_text(encoding="utf-8-sig", errors="replace")
        for f in iter_source_files(checkout, root_modules)}
    file_to_anchors: dict[str, list[str]] = {}
    unmapped: list[str] = []
    for name in sorted(anchor_names):
        short, full = re.escape(name.rsplit(".", 1)[-1]), re.escape(name)
        pat = re.compile(rf"\b(?:{_DECL_KEYWORDS})\s+(?:{full}|{short})(?![\w'])")
        hits = [rel for rel, text in texts.items() if pat.search(text)]
        for rel in hits:
            file_to_anchors.setdefault(rel, []).append(name)
        if not hits:
            unmapped.append(name)
    return file_to_anchors, unmapped


def build_token_report(baseline: dict, checkout: Path,
                       blueprint_dir: Path | None,
                       root_modules: list[str]) -> dict:
    """breakdown.code_tokens of the baseline + anchor ownership -> token_report dict.

    Degrades when blueprint_dir is None or missing: the token table is still
    complete, all anchor fields are empty.
    """
    breakdown: dict[str, int] = (
        baseline.get("breakdown", {}).get("code_tokens") or {})
    total = sum(breakdown.values())
    file_to_anchors: dict[str, list[str]] = {}
    unmapped: list[str] = []
    if blueprint_dir is not None and blueprint_dir.is_dir():
        file_to_anchors, unmapped = map_anchors_to_files(
            extract_anchor_names(blueprint_dir), checkout, root_modules)
    return {
        "schema_version": SCHEMA_VERSION,
        "total_tokens": total,
        "files": [
            {"file": rel, "tokens": n,
             "share_pct": round(n * 100 / total, 1) if total else 0.0,
             "anchor_count": len(file_to_anchors.get(rel, [])),
             "anchored_decls": file_to_anchors.get(rel, [])}
            for rel, n in sorted(breakdown.items(),
                                 key=lambda kv: (-kv[1], kv[0]))],
        "unmapped_anchors": unmapped,
    }


def render_top_table(report: dict, top_n: int = TOP_N,
                     anchors: bool = True) -> str:
    """Top-N markdown table: the prompt's $token_report_table.
    anchors=False (naive ablation): no anchor column and no unlocated-anchor footnote."""
    if not anchors:
        lines = ["| file | tokens | share |", "|---|---|---|"]
        lines += [f"| {r['file']} | {r['tokens']} | {r['share_pct']}% |"
                  for r in report["files"][:top_n]]
        return "\n".join(lines)
    lines = ["| file | tokens | share | anchors |", "|---|---|---|---|"]
    lines += [f"| {r['file']} | {r['tokens']} | {r['share_pct']}% "
              f"| {r['anchor_count']} |" for r in report["files"][:top_n]]
    if report["unmapped_anchors"]:
        lines.append("")
        lines.append(f"{len(report['unmapped_anchors'])} more anchors could not "
                     "be located in any file (constraint locations unknown; "
                     "check yourself when relevant, full list in the complete "
                     "report).")
    return "\n".join(lines)


def strip_anchor_fields(report: dict) -> dict:
    """Naive ablation: remove the anchor concept from token_report (the field names
    themselves convey contract knowledge)."""
    return {
        "schema_version": report["schema_version"],
        "total_tokens": report["total_tokens"],
        "files": [{"file": r["file"], "tokens": r["tokens"],
                   "share_pct": r["share_pct"]} for r in report["files"]],
    }
