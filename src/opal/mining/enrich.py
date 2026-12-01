"""Fetch diffs for the chore/refactor/perf subset and parse extra fields
(import changes, deprecation mentions)."""
import subprocess

from opal.mining import gitio
from opal.mining.classify import ENGINEERING_PREFIXES, parse_prefix
from opal.mining.meta import read_jsonl, write_jsonl


def parse_diff(diff_text):
    imports_added = imports_removed = 0
    touches_deprecated = False
    for line in diff_text.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            content = line[1:].strip()
            if content.startswith("import "):
                imports_added += 1
            if "deprecated" in content.lower():
                touches_deprecated = True
        elif line.startswith("-"):
            if line[1:].strip().startswith("import "):
                imports_removed += 1
    return {
        "imports_added": imports_added,
        "imports_removed": imports_removed,
        "touches_deprecated": touches_deprecated,
    }


def enrich_commit(commit, diff_text):
    fields = parse_diff(diff_text)
    fields["touches_non_mathlib"] = any(
        not f["path"].startswith("Mathlib/") for f in commit.get("files", [])
    )
    return {**commit, **fields}


def run_enrich(repo_dir, in_path, out_path, log_every=1000):
    meta, commits = read_jsonl(in_path)
    out = []
    n_enriched = 0
    n_failed = 0
    for i, c in enumerate(commits):
        prefix, _ = parse_prefix(c["subject"])
        if prefix in ENGINEERING_PREFIXES:
            try:
                diff = gitio.run_git(repo_dir, "show", "--format=", "--no-color", c["sha"])
                out.append(enrich_commit(c, diff))
                n_enriched += 1
            except subprocess.CalledProcessError as e:
                out.append(c)
                n_failed += 1
                print(f"enrich: git show failed for {c['sha']}: {e.stderr.strip() if e.stderr else e}")
        else:
            out.append(c)
        if (i + 1) % log_every == 0:
            print(f"enrich: {i + 1}/{len(commits)} scanned, {n_enriched} enriched")
    if n_failed:
        print(f"enrich: {n_failed} commits failed git show and were kept unenriched")
    extra = {"mathlib_head": meta.get("mathlib_head")} if meta else None
    write_jsonl(out_path, out, extra)
    return n_enriched
