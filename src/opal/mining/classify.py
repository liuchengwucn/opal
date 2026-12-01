"""Prefix/PR-number parsing and six-tendency keyword classification.
The rule table lives in data/subcategory_rules.json (see paper, supplementary
material, "Commit Mining Methodology")."""
import csv
import json
import random
import re
from collections import defaultdict
from pathlib import Path

from opal.mining.meta import read_jsonl, write_jsonl

PREFIX_RE = re.compile(r"^(?P<prefix>[A-Za-z]+)(?:\((?P<scope>[^)]*)\))?!?:")
PR_RE = re.compile(r"\(#(\d+)\)")
BORS_RE = re.compile(r"^\[Merged by Bors\]\s*-\s*")
KNOWN_PREFIXES = {
    "feat", "chore", "refactor", "doc", "docs", "fix", "perf",
    "test", "style", "ci", "build",
}
RULES_PATH = Path(__file__).parent / "data" / "subcategory_rules.json"
ENGINEERING_PREFIXES = {"chore", "refactor", "perf"}


def parse_prefix(subject):
    m = PREFIX_RE.match(BORS_RE.sub("", subject))
    if not m or m.group("prefix").lower() not in KNOWN_PREFIXES:
        return None, None
    return m.group("prefix").lower(), m.group("scope")


def extract_pr_number(subject):
    matches = PR_RE.findall(subject)
    return int(matches[-1]) if matches else None


def load_rules(path=RULES_PATH):
    """Return [(label, compiled_regex)]; each label's patterns are merged into
    a single alternation."""
    entries = json.loads(Path(path).read_text(encoding="utf-8"))
    return [
        (e["label"], re.compile("|".join(e["patterns"]), re.IGNORECASE))
        for e in entries
    ]


def subcategories(subject, rules):
    return [label for label, pattern in rules if pattern.search(subject)]


def classify_commit(commit, rules):
    prefix, scope = parse_prefix(commit["subject"])
    subs = subcategories(commit["subject"], rules)
    if prefix == "perf" and "perf" not in subs:
        subs.append("perf")
    return {
        **commit,
        "prefix": prefix,
        "scope": scope,
        "subcategories": subs,
        "pr_number": extract_pr_number(commit["subject"]),
    }


def run_classify(in_path, out_path):
    meta, commits = read_jsonl(in_path)
    rules = load_rules()
    classified = [classify_commit(c, rules) for c in commits]
    extra = {"mathlib_head": meta.get("mathlib_head")} if meta else None
    write_jsonl(out_path, classified, extra)
    return len(classified)


def sample_for_validation(classified, per_label=30, seed=42):
    """Stratified sample per subcategory label, used for blind annotation to
    estimate rule precision (see paper, supplementary material)."""
    rng = random.Random(seed)
    by_label = defaultdict(list)
    for c in classified:
        for label in c["subcategories"]:
            by_label[label].append(c)
    rows = []
    for label in sorted(by_label):
        items = by_label[label]
        for c in rng.sample(items, min(per_label, len(items))):
            rows.append({
                "sha": c["sha"], "subject": c["subject"],
                "rule_label": label, "human_label": "",
            })
    return rows


def write_validation_csv(rows, out_path):
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["sha", "subject", "rule_label", "human_label"])
        writer.writeheader()
        writer.writerows(rows)
