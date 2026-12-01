from opal.mining.enrich import parse_diff, enrich_commit, run_enrich
from opal.mining.meta import read_jsonl, write_jsonl

DIFF = """\
diff --git a/Mathlib/A.lean b/Mathlib/A.lean
--- a/Mathlib/A.lean
+++ b/Mathlib/A.lean
@@ -1,5 +1,4 @@
-import Mathlib.Old.Heavy
-import Mathlib.Old.Heavier
+import Mathlib.New.Light
 theorem foo : True := by
-  exact trivial
+  @[deprecated (since := "2026-07-10")] trivial
"""


def test_parse_diff_import_counts():
    out = parse_diff(DIFF)
    assert out["imports_added"] == 1
    assert out["imports_removed"] == 2


def test_parse_diff_deprecated_flag():
    assert parse_diff(DIFF)["touches_deprecated"] is True
    assert parse_diff("+x := 1\n")["touches_deprecated"] is False


def test_parse_diff_ignores_file_headers():
    # '---'/'+++' headers must not count as added/removed lines
    out = parse_diff("--- a/import Mathlib.X\n+++ b/import Mathlib.Y\n")
    assert out["imports_added"] == 0 and out["imports_removed"] == 0


def test_enrich_commit_non_mathlib_flag():
    c = {"files": [{"path": "Mathlib/A.lean"}, {"path": "scripts/x.py"}]}
    assert enrich_commit(c, DIFF)["touches_non_mathlib"] is True
    c2 = {"files": [{"path": "Mathlib/A.lean"}]}
    assert enrich_commit(c2, DIFF)["touches_non_mathlib"] is False


def test_run_enrich_only_engineering_prefixes(tmp_path, monkeypatch):
    import opal.mining.enrich as enrich_mod
    commits = [
        {"sha": "a1", "subject": "chore: remove unused (#1)", "files": []},
        {"sha": "b2", "subject": "feat: new lemma (#2)", "files": []},
    ]
    in_path = tmp_path / "commits.jsonl"
    write_jsonl(in_path, commits, {"mathlib_head": "h"})
    monkeypatch.setattr(enrich_mod.gitio, "run_git", lambda repo, *a: DIFF)
    out_path = tmp_path / "enriched.jsonl"
    n_enriched = run_enrich("fake_repo", in_path, out_path)
    assert n_enriched == 1
    _, records = read_jsonl(out_path)
    assert len(records) == 2                      # all commits are kept
    chore = next(r for r in records if r["sha"] == "a1")
    feat = next(r for r in records if r["sha"] == "b2")
    assert chore["imports_added"] == 1            # chore is enriched
    assert "imports_added" not in feat            # feat does not fetch the diff


def test_run_enrich_survives_git_failures(tmp_path, monkeypatch, capsys):
    import subprocess
    import opal.mining.enrich as enrich_mod
    commits = [
        {"sha": "bad", "subject": "chore: broken (#1)", "files": []},
        {"sha": "good", "subject": "refactor: fine (#2)", "files": []},
    ]
    in_path = tmp_path / "commits.jsonl"
    write_jsonl(in_path, commits, {"mathlib_head": "h"})

    def fake_run_git(repo, *a):
        if "bad" in a:
            raise subprocess.CalledProcessError(128, ["git"], stderr="boom")
        return DIFF

    monkeypatch.setattr(enrich_mod.gitio, "run_git", fake_run_git)
    out_path = tmp_path / "enriched.jsonl"
    n = run_enrich("fake_repo", in_path, out_path)
    assert n == 1
    _, records = read_jsonl(out_path)
    assert len(records) == 2
    bad = next(r for r in records if r["sha"] == "bad")
    assert "imports_added" not in bad           # failed ones are kept as-is
    assert "failed git show" in capsys.readouterr().out
