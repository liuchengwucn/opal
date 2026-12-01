import pytest

pytest.importorskip("pandas")
pytest.importorskip("scipy")
pytest.importorskip("matplotlib")

from opal.mining.compare_repos import (
    off_convention_share, project_summary, sample_unlabeled, six_tendency_coverage,
)
from opal.mining.analyze import build_frame


def make_commits():
    return [
        {"sha": "a", "date": "2026-06-01T00:00:00+00:00", "subject": "chore: remove x (#1)",
         "prefix": "chore", "subcategories": ["remove-dedup"], "pr_number": 1,
         "additions": 2, "deletions": 30, "files_changed": 1},
        {"sha": "b", "date": "2026-06-02T00:00:00+00:00", "subject": "feat: add y (#2)",
         "prefix": "feat", "subcategories": [], "pr_number": 2,
         "additions": 100, "deletions": 0, "files_changed": 3},
        {"sha": "c", "date": "2026-06-03T00:00:00+00:00", "subject": "chore: bump toolchain",
         "prefix": "chore", "subcategories": ["infra"], "pr_number": None,
         "additions": 1, "deletions": 1, "files_changed": 1},
        {"sha": "d", "date": "2026-06-04T00:00:00+00:00", "subject": "misc tweak",
         "prefix": None, "subcategories": [], "pr_number": None,
         "additions": 5, "deletions": 5, "files_changed": 1},
    ]


def test_project_summary_counts():
    df = build_frame(make_commits(), [])
    s = project_summary("toy", df)
    assert s["n_commits"] == 4
    assert s["n_any_prefix"] == 3          # a, b, c have a prefix; d does not
    assert s["n_engineering"] == 2         # a, c are chore
    assert s["n_labeled"] == 2             # coverage_stats scope: a (six tendencies) + c (noise class infra)
    assert s["pct_unlabeled"] == 0.0       # under the any-label scope all engineering commits are labeled
    assert s["coverage_6"]["n_labeled_6"] == 1    # six-tendency scope: only a
    assert s["coverage_6"]["pct_unlabeled_6"] == 50.0
    assert s["pr_coverage_pct"] == 50.0    # a, b have a pr_number


def test_six_tendency_coverage_excludes_noise_labels():
    df = build_frame(make_commits(), [])
    out = six_tendency_coverage(df)
    assert out["n_eng"] == 2               # a, c
    assert out["n_labeled_6"] == 1         # infra is not one of the six tendencies
    assert out["pct_labeled_6"] == 50.0
    assert out["pct_unlabeled_6"] == 50.0


def test_six_tendency_coverage_no_engineering_commits():
    commits = [
        {"sha": "z", "date": "2026-06-01T00:00:00+00:00", "subject": "feat: only feature",
         "prefix": "feat", "subcategories": [], "pr_number": None,
         "additions": 1, "deletions": 0, "files_changed": 1},
    ]
    out = six_tendency_coverage(build_frame(commits, []))
    assert out == {"n_eng": 0, "n_labeled_6": 0,
                   "pct_labeled_6": None, "pct_unlabeled_6": None}


def test_project_summary_no_engineering_commits_pct_unlabeled_none():
    commits = [
        {"sha": "z", "date": "2026-06-01T00:00:00+00:00", "subject": "feat: only feature",
         "prefix": "feat", "subcategories": [], "pr_number": None,
         "additions": 1, "deletions": 0, "files_changed": 1},
    ]
    s = project_summary("no-eng", build_frame(commits, []))
    assert s["n_engineering"] == 0
    assert s["pct_unlabeled"] is None


def test_sample_unlabeled_only_returns_six_tendency_unlabeled_engineering_commits():
    df = build_frame(make_commits(), [])
    rows = sample_unlabeled(df, n=10)
    shas = {r["sha"] for r in rows}
    assert shas == {"c"}                   # c has only the noise label infra, so it is still unlabeled under the six-tendency scope
    assert rows[0]["subcategories"] == ["infra"]   # noise labels are returned with the row for inspection


def test_off_convention_share_flags_non_engineering_prefixed_hits():
    commits = [
        {"sha": "a", "date": "2026-06-01T00:00:00+00:00", "subject": "chore: remove dead code",
         "prefix": "chore", "subcategories": ["remove-dedup"], "pr_number": None,
         "additions": 1, "deletions": 5, "files_changed": 1},
        {"sha": "b", "date": "2026-06-02T00:00:00+00:00", "subject": "Remove old helper",
         "prefix": None, "subcategories": ["remove-dedup"], "pr_number": None,
         "additions": 1, "deletions": 5, "files_changed": 1},
        {"sha": "c", "date": "2026-06-03T00:00:00+00:00", "subject": "feat: add z",
         "prefix": "feat", "subcategories": [], "pr_number": None,
         "additions": 5, "deletions": 0, "files_changed": 1},
    ]
    df = build_frame(commits, [])
    out = off_convention_share(df)
    assert out["n_labeled_6"] == 2   # a and b both hit remove-dedup
    assert out["n_off_convention"] == 1   # only b lacks an engineering prefix
    assert out["pct_off_convention"] == 50.0


def test_off_convention_share_empty_when_no_labels():
    commits = [
        {"sha": "z", "date": "2026-06-01T00:00:00+00:00", "subject": "feat: only feature",
         "prefix": "feat", "subcategories": [], "pr_number": None,
         "additions": 1, "deletions": 0, "files_changed": 1},
    ]
    out = off_convention_share(build_frame(commits, []))
    assert out == {"n_labeled_6": 0, "n_off_convention": 0, "pct_off_convention": None}


def test_sample_unlabeled_respects_n_cap():
    commits = [
        {"sha": f"s{i}", "date": "2026-06-01T00:00:00+00:00", "subject": f"chore: misc {i}",
         "prefix": "chore", "subcategories": [], "pr_number": None,
         "additions": 1, "deletions": 1, "files_changed": 1}
        for i in range(30)
    ]
    df = build_frame(commits, [])
    rows = sample_unlabeled(df, n=5, seed=1)
    assert len(rows) == 5
